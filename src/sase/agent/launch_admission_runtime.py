"""Wait resolution and unit dispatch for launch admission."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_launch_facade import agent_unit_dispatch_prompt
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    LaunchPlanWire,
    LaunchUnitWire,
    ProcUnitWire,
    WaitTargetWire,
    agent_launch_wire_to_json_dict,
)

if TYPE_CHECKING:
    from sase.agent.launch_producer_settlement import AgentSettlement
    from sase.procs.models import Proc

DispatchResultWithExtra = tuple[
    bool, str | None, str | None, list[AgentLaunchResult], dict[str, Any]
]


class ConditionEvaluator(Protocol):
    def __call__(
        self,
        unit: LaunchUnitWire,
        waited_outcomes: list[dict[str, Any]],
        context: Mapping[str, Any],
    ) -> tuple[str, str | None]:
        """Return ``eligible`` / ``skipped`` / ``condition_error`` plus message."""


class UnitDispatcher(Protocol):
    def __call__(
        self,
        unit: LaunchUnitWire,
        fingerprint: str,
    ) -> (
        tuple[bool, str | None, str | None, list[AgentLaunchResult]]
        | DispatchResultWithExtra
    ):
        """Return ok, identity, message, spawned results, and optional extra."""


class WaitResolver(Protocol):
    def __call__(
        self,
        plan: LaunchPlanWire,
        states: dict[str, dict[str, Any]],
        *,
        now: float,
        waiting_since: Mapping[str, float],
    ) -> list[dict[str, Any]]:
        """Return wait facts for external targets and launched producers."""


def resolve_wait_facts(
    plan: LaunchPlanWire,
    states: dict[str, dict[str, Any]],
    *,
    now: float,
    waiting_since: Mapping[str, float],
) -> list[dict[str, Any]]:
    """Resolve every wait that needs more than the journal, taking no resources.

    A wait on another unit of *plan* needs a fact only while its producer is
    launched on this machine: the journal says it started, and only the agent
    or proc record says it settled. The Rust planner owns every other phase.
    """

    facts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for unit in plan.units:
        started = float(waiting_since.get(unit.logical_id, now))
        still_waiting = (states.get(unit.logical_id) or {}).get("phase") == "waiting"
        for wait in unit.waits:
            key = f"{wait.kind}:{wait.logical_id or wait.name or wait.identifier or wait.bead_id or wait.value}"
            if key in seen or (wait.kind == "logical" and not still_waiting):
                continue
            seen.add(key)
            if wait.kind == "logical":
                fact = _resolve_launched_producer(wait, plan, states)
            else:
                fact = _resolve_one_wait(wait, plan, now=now, started=started)
            if fact is not None:
                facts.append(fact)
    return facts


def evaluate_launch_condition(
    unit: LaunchUnitWire,
    waited_outcomes: list[dict[str, Any]],
    context: Mapping[str, Any],
) -> tuple[str, str | None]:
    """Sandbox ``unit.condition`` and return a durable admission verdict."""

    from sase.agent.launch_condition_runtime import (
        evaluate_launch_condition as evaluate_sandboxed,
    )

    return evaluate_sandboxed(unit, waited_outcomes, context)


def dispatch_agent_unit(
    unit: LaunchUnitWire,
    fingerprint: str,
    *,
    selected_project: str | None = None,
    source_cwd: str | None = None,
    request_id: str | None = None,
    launch_submitted_at: str | None = None,
    prompt_authored_by_agent: bool = False,
    admission_dir: Path | None = None,
) -> DispatchResultWithExtra:
    """Dispatch one eligible agent through the established launch path."""

    if not isinstance(unit.payload, AgentUnitWire):
        return False, None, "not_an_agent_unit", [], {}
    prompt = agent_unit_dispatch_prompt(unit.payload)
    from sase.agent.launch_admission_beads import unit_launch_bead_env
    from sase.agent.launch_admission_clans import unit_clan_tribe_env
    from sase.agent.launch_provenance import PROMPT_AUTHORSHIP_ENV
    from sase.agent.launch_unit import launch_unit_env

    extra_env = {
        **launch_unit_env(request_id, unit.logical_id, fingerprint),
        **unit_launch_bead_env(admission_dir, unit),
        **unit_clan_tribe_env(admission_dir, unit),
    }

    extra_env[PROMPT_AUTHORSHIP_ENV] = "agent" if prompt_authored_by_agent else "human"
    if launch_submitted_at is not None:
        from sase.env_contracts import SASE_LAUNCH_SUBMITTED_AT_ENV

        extra_env[SASE_LAUNCH_SUBMITTED_AT_ENV] = launch_submitted_at
    else:
        from sase.agent.launch_submission import LEGACY_NO_SUBMISSION_STAMP
        from sase.env_contracts import SASE_LAUNCH_SUBMITTED_AT_ENV

        extra_env[SASE_LAUNCH_SUBMITTED_AT_ENV] = LEGACY_NO_SUBMISSION_STAMP
    from sase.agent.launch_hold import (
        LAUNCH_HOLD_RELEASE_REASON,
        launch_hold_dispatch_env,
        release_hold_best_effort,
    )

    hold_env = launch_hold_dispatch_env(unit, request_id)
    if unit.payload.dispatch_target:
        hold_key = hold_env.get("SASE_LAUNCH_HOLD_KEY")
        if hold_key:
            release_hold_best_effort(
                hold_key,
                reason=LAUNCH_HOLD_RELEASE_REASON,
                display=unit.logical_id,
            )
        return _dispatch_remote_agent_unit(
            unit,
            prompt,
            fingerprint,
            selected_project=selected_project,
            source_cwd=source_cwd,
        )
    extra_env.update(hold_env)
    from sase.agent import launcher as launcher_mod

    results = launcher_mod.launch_agents_from_cwd(
        prompt, extra_env=extra_env, origin="generated"
    )
    if not results:
        return False, None, "agent_dispatch_produced_no_results", [], {}
    identity = results[0].agent_name or f"pid:{results[0].pid}"
    extra = {
        "workspace_reference": unit.payload.workspace_reference,
        "dispatch_target": None,
    }
    return True, identity, None, list(results), extra


def make_approved_agent_dispatcher(
    data: Mapping[str, Any],
    *,
    admission_dir: Path | None = None,
) -> UnitDispatcher:
    """Bind approved-request context into the default agent dispatcher."""

    selected = data.get("selected_project")
    selected_project = str(selected) if isinstance(selected, str) else None
    request_id = str(data.get("request_id") or "") or None
    launch_submitted_at = data.get("launch_submitted_at")
    if not isinstance(launch_submitted_at, str):
        from sase.agent.launch_submission import LEGACY_NO_SUBMISSION_STAMP

        launch_submitted_at = LEGACY_NO_SUBMISSION_STAMP
    requester = data.get("requester")
    prompt_authored_by_agent = isinstance(requester, Mapping) and bool(
        requester.get("SASE_AGENT")
    )
    dispatch = data.get("dispatch")
    source_cwd = None
    if isinstance(dispatch, Mapping) and dispatch.get("cwd"):
        source_cwd = str(dispatch["cwd"])

    def _dispatch(
        unit: LaunchUnitWire,
        fingerprint: str,
    ) -> DispatchResultWithExtra:
        return dispatch_agent_unit(
            unit,
            fingerprint,
            selected_project=selected_project,
            source_cwd=source_cwd,
            request_id=request_id,
            launch_submitted_at=launch_submitted_at,
            prompt_authored_by_agent=prompt_authored_by_agent,
            admission_dir=admission_dir,
        )

    return _dispatch


def _dispatch_remote_agent_unit(
    unit: LaunchUnitWire,
    prompt: str,
    fingerprint: str,
    *,
    selected_project: str | None,
    source_cwd: str | None,
) -> DispatchResultWithExtra:
    if not isinstance(unit.payload, AgentUnitWire):
        return False, None, "not_an_agent_unit", [], {}
    agent = unit.payload
    extra: dict[str, Any] = {
        "dispatch_target": agent.dispatch_target,
        "workspace_reference": agent.workspace_reference,
    }
    payload = _remote_dispatch_payload(
        agent,
        fingerprint,
        selected_project=selected_project,
    )
    if payload.get("error"):
        extra["receipt_state"] = "unsent"
        return False, None, str(payload["error"]), [], extra

    from sase.dispatch.launch import (
        RemoteDispatchLaunchError,
        maybe_dispatch_launch,
    )

    from sase.agent.launch_configured import configured_ref, prompt_projects

    # The target may have allocated a different directory key.
    configured = (
        next(prompt_projects([agent.workspace_reference]), None)
        if agent.workspace_reference
        else configured_ref(None, payload["project"])
    )
    if configured:
        if agent.workspace_reference:
            prompt = prompt.replace(agent.workspace_reference, f"+{configured.name}", 1)
        else:
            prompt = f"+{configured.name} {prompt}"
    work_dir = _remote_dispatch_workdir(agent, source_cwd)
    original_cwd = Path.cwd()
    try:
        if work_dir is not None:
            os.chdir(work_dir)
        result = maybe_dispatch_launch(prompt, payload=payload)
    except RemoteDispatchLaunchError as exc:
        message = str(exc)
        extra["receipt_state"] = (
            "acceptance_uncertain" if "uncertain" in message else "failed"
        )
        extra["uncertain"] = "uncertain" in message
        extra["operation_key"] = {
            "schema_version": 1,
            "operation_id": fingerprint,
        }
        if extra["uncertain"]:
            return (
                True,
                agent.identity or fingerprint,
                message,
                [],
                extra,
            )
        return False, None, message, [], extra
    finally:
        os.chdir(original_cwd)

    if result is None:
        extra["receipt_state"] = "unsent"
        return (
            False,
            None,
            "remote dispatch produced no result",
            [],
            extra,
        )
    dispatch_payload = result.payload.get("dispatch")
    operation_key: dict[str, Any] | None = None
    locator: dict[str, Any] | None = None
    receipt_state = None
    if isinstance(dispatch_payload, Mapping):
        extra["dispatch_target"] = (
            dispatch_payload.get("target") or agent.dispatch_target
        )
        raw_key = dispatch_payload.get("operation_key")
        if isinstance(raw_key, Mapping):
            operation_key = dict(raw_key)
        raw_receipt = dispatch_payload.get("receipt")
        if isinstance(raw_receipt, Mapping):
            raw_locator = raw_receipt.get("logical_locator")
            if isinstance(raw_locator, Mapping):
                locator = dict(raw_locator)
        receipt_state = dispatch_payload.get("source_status") or dispatch_payload.get(
            "state"
        )
    extra["operation_key"] = operation_key
    extra["locator"] = locator
    extra["receipt_state"] = receipt_state
    extra["uncertain"] = receipt_state == "acceptance_uncertain"
    identity = None
    if locator is not None:
        agent_id = locator.get("agent_id")
        if isinstance(agent_id, str) and agent_id:
            identity = agent_id
    if identity is None and operation_key is not None:
        operation_id = operation_key.get("operation_id")
        if isinstance(operation_id, str) and operation_id:
            identity = operation_id
    if identity is None:
        identity = agent.identity or fingerprint
    return True, identity, result.message, [], extra


def _remote_dispatch_payload(
    agent: AgentUnitWire,
    fingerprint: str,
    *,
    selected_project: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "request_id": fingerprint,
        "follow": True,
    }
    project = resolve_agent_unit_project(agent, selected_project)
    if isinstance(project, str) and project.strip() and project != "home":
        payload["project"] = project
    else:
        payload["error"] = (
            "remote dispatch has no project target; refusing local or home fallback"
        )
        return payload
    if agent.identity_explicit and agent.identity:
        payload["name"] = agent.identity
    return payload


def resolve_agent_unit_project(
    agent: AgentUnitWire,
    selected_project: str | None,
) -> str | None:
    if agent.workspace_reference:
        from sase.agent.launch_cwd_common import resolve_known_project_vcs_launch_ref

        known = resolve_known_project_vcs_launch_ref(agent.workspace_reference)
        if known is not None:
            return known.ref
        return None
    if selected_project and selected_project.strip() and selected_project != "home":
        return selected_project
    return None


def resolve_proc_unit_project(
    proc: ProcUnitWire,
    selected_project: str | None,
) -> str | None:
    """Return the project a ``%proc`` unit runs in."""
    project = proc.selected_project or selected_project
    if project:
        from sase.agent.launch_configured import configured_ref, prompt_projects

        configured = (
            next(prompt_projects([project]), None)
            if project.startswith("#")
            else configured_ref(None, project)
        )
        if configured:
            return configured.project_key
    if project and "/" in project:
        # The planner copies an ``owner/repo`` ref as typed.
        from sase.agent.launch_cwd_common import resolve_known_project_vcs_launch_ref

        known = resolve_known_project_vcs_launch_ref(f"#gh:{project}")
        if known is not None:
            return known.ref
    return project


def resolve_unit_project(
    unit: LaunchUnitWire,
    selected_project: str | None,
) -> str | None:
    """Return the project *unit* is admitted in, or ``None`` outside projects.

    One plan can hold units for several projects, so a unit's own workspace
    ref wins over the plan-wide *selected_project*.
    """
    payload = unit.payload
    if isinstance(payload, ProcUnitWire):
        return resolve_proc_unit_project(payload, selected_project)
    if isinstance(payload, AgentUnitWire) and payload.workspace_reference:
        from sase.macro._parsing import DEFAULT_VCS_WORKFLOW_PREFIX

        if payload.workspace_reference == DEFAULT_VCS_WORKFLOW_PREFIX:
            return None
        return resolve_agent_unit_project(payload, None) or selected_project
    return selected_project


def _remote_dispatch_workdir(
    agent: AgentUnitWire,
    source_cwd: str | None,
) -> Path | None:
    if agent.workspace_reference:
        from sase.agent.launch_cwd_common import resolve_known_project_vcs_launch_ref

        known = resolve_known_project_vcs_launch_ref(agent.workspace_reference)
        if known is not None and Path(known.workspace_dir).is_dir():
            return Path(known.workspace_dir)
    if source_cwd:
        path = Path(source_cwd)
        if path.is_dir():
            return path
    return None


def dispatch_proc_unit(
    unit: LaunchUnitWire,
    fingerprint: str,
    context: Mapping[str, Any] | None = None,
) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
    """Dispatch one eligible stand-alone `%proc` through the native supervisor."""

    if not isinstance(unit.payload, ProcUnitWire):
        return False, None, "not_a_proc_unit", []
    from sase.agent.launch_proc_runtime import dispatch_proc_unit as hooked

    return hooked(unit, fingerprint, context)


def call_proc_dispatcher(
    dispatcher: UnitDispatcher,
    unit: LaunchUnitWire,
    fingerprint: str,
    context: Mapping[str, Any],
) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
    if dispatcher is dispatch_proc_unit:
        return dispatch_proc_unit(unit, fingerprint, context)
    ok, identity, message, spawned, *_extra = dispatcher(unit, fingerprint)
    return ok, identity, message, spawned


def stop_proc_identity(identity: str) -> None:
    try:
        from sase.procs.models import TERMINAL_PROC_STATUSES
        from sase.procs.submission import stop_named_proc
        from sase.procs.store import get_proc

        proc = get_proc(identity)
        if proc is None or proc.status in TERMINAL_PROC_STATUSES:
            return
        stop_named_proc(proc, requested_by="launch-admission")
    except Exception:
        return


def _resolve_launched_producer(
    wait: WaitTargetWire,
    plan: LaunchPlanWire,
    states: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Resolve a same-plan wait from its launched producer's own record."""

    producer = next(
        (unit for unit in plan.units if unit.logical_id == wait.logical_id), None
    )
    state = states.get(wait.logical_id or "") or {}
    if producer is None or state.get("phase") != "launched":
        return None
    target = agent_launch_wire_to_json_dict(wait)
    if isinstance(producer.payload, ProcUnitWire):
        return _resolve_launched_proc(str(state.get("identity") or ""), target)
    if producer.payload.dispatch_target:
        # No local record says when an agent on another machine settles, so the
        # planner resolves these at launch.
        return None
    from sase.agent.launch_producer_settlement import launched_agent_settlement

    return _agent_wait_fact(launched_agent_settlement(state), target)


def _resolve_one_wait(
    wait: WaitTargetWire,
    plan: LaunchPlanWire,
    *,
    now: float,
    started: float,
) -> dict[str, Any] | None:
    target = agent_launch_wire_to_json_dict(wait)
    if wait.kind == "time":
        return _resolve_time_wait(wait, target, now=now, started=started)
    if wait.kind == "agent" and wait.name:
        return _resolve_agent_wait(wait.name, target)
    if wait.kind == "proc" and wait.identifier:
        return _resolve_proc_wait(wait.identifier, target)
    if wait.kind == "bead" and wait.bead_id:
        return _resolve_bead_wait(wait.bead_id, plan.selected_project, target)
    return None


def _resolve_time_wait(
    wait: WaitTargetWire,
    target: dict[str, Any],
    *,
    now: float,
    started: float,
) -> dict[str, Any]:
    from sase.macro._directive_time import parse_absolute_time, parse_duration

    value = str(wait.value or "")
    duration = parse_duration(value)
    if duration is not None:
        resolved = now >= started + duration
        return {
            "target": target,
            "resolved": resolved,
            "outcome": "launched" if resolved else None,
        }
    try:
        iso = parse_absolute_time(value)
    except Exception:
        iso = None
    if iso:
        from datetime import datetime

        try:
            resolved = now >= datetime.fromisoformat(iso).timestamp()
        except ValueError:
            resolved = False
        return {
            "target": target,
            "resolved": resolved,
            "outcome": "launched" if resolved else None,
        }
    return {"target": target, "resolved": False}


def _resolve_agent_wait(name: str, target: dict[str, Any]) -> dict[str, Any]:
    from sase.agent.launch_producer_settlement import named_agent_settlement

    return _agent_wait_fact(named_agent_settlement(name), target)


def _agent_wait_fact(
    settlement: AgentSettlement | None, target: dict[str, Any]
) -> dict[str, Any]:
    if settlement is None:
        return {"target": target, "resolved": False}
    return {
        "target": target,
        "resolved": True,
        "outcome": "launched" if settlement.succeeded else "launch_error",
        "identity": settlement.identity,
        "message": settlement.outcome,
    }


def _resolve_proc_wait(identifier: str, target: dict[str, Any]) -> dict[str, Any]:
    from sase.procs.store import get_proc, read_procs

    proc = get_proc(identifier)
    if proc is None:
        matches = read_procs(shell_name=identifier)
        proc = matches[0] if matches else None
    return _proc_wait_fact(proc, target)


def _resolve_launched_proc(proc_id: str, target: dict[str, Any]) -> dict[str, Any]:
    """Resolve a wait on a proc this plan launched, known by its exact id."""

    from sase.procs.store import get_proc

    proc = get_proc(proc_id)
    if proc is not None:
        return _proc_wait_fact(proc, target)
    # The row was reserved before the launch was journaled, and retention drops
    # only terminal rows, so this proc finished and took its status with it.
    return {
        "target": target,
        "resolved": True,
        "outcome": "launch_error",
        "identity": proc_id,
        "message": "proc finished, but its record is no longer retained",
    }


def _proc_wait_fact(proc: Proc | None, target: dict[str, Any]) -> dict[str, Any]:
    from sase.procs.models import TERMINAL_PROC_STATUSES

    if proc is None or proc.status not in TERMINAL_PROC_STATUSES:
        return {"target": target, "resolved": False}
    return {
        "target": target,
        "resolved": True,
        "outcome": "launched" if proc.status == "success" else "launch_error",
        "identity": proc.proc_id,
        "message": proc.status,
    }


def _resolve_bead_wait(
    bead_id: str,
    selected_project: str | None,
    target: dict[str, Any],
) -> dict[str, Any]:
    if not selected_project:
        return {"target": target, "resolved": False}
    from sase.bead.store_locator import bead_statuses_for_project

    statuses = bead_statuses_for_project(selected_project, [bead_id])
    status = None if statuses is None else statuses.get(bead_id)
    if status is None or status != "closed":
        return {"target": target, "resolved": False}
    return {
        "target": target,
        "resolved": True,
        "outcome": "launched",
        "identity": bead_id,
        "message": status,
    }
