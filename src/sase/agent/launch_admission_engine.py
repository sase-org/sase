"""In-process launch-admission driver over the Rust journal planner."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.agent.launch_admission_runtime import (
    ConditionEvaluator,
    UnitDispatcher,
    WaitResolver,
    call_proc_dispatcher,
    dispatch_agent_unit,
    dispatch_proc_unit,
    resolve_unit_project,
    resolve_wait_facts,
)
from sase.agent.bead_cancel import BeadCanceledError
from sase.agent.bead_takeover import BeadTakeoverRefusedError
from sase.agent.launch_admission_beads import record_unit_launch_beads
from sase.agent.launch_admission_clans import record_declared_clan_tribes
from sase.agent.launch_admission_engine_cancel import AdmissionCancelMixin
from sase.agent.launch_admission_engine_helpers import (
    all_terminal,
    unit_by_logical_id,
    unpack_agent_dispatch,
)
from sase.agent.launch_admission_engine_holds import (
    proc_hold_blocks,
    proc_unit_blocked_by_hold,
)
from sase.agent.launch_hold import (
    LaunchHoldError,
    ensure_unit_hold_armed,
    reanchor_dispatched_agent_hold,
    release_unit_hold_if_terminal,
)
from sase.agent.launch_producer_settlement import launched_agent_evidence
from sase.agent.launch_admission_request_data import (
    request_project_file,
    request_safe_inputs,
    request_source_cwd,
    typed_plan_from_request,
)
from sase.agent.proc_capacity_admission import (
    ProcCapacityAdmission,
    evaluate_proc_capacity_admission,
    iso_from_unix,
    proc_requires_capacity_admission,
)
from sase.agent.launch_admission_store import (
    MAX_IDLE_POLL_SECONDS,
    POLL_SECONDS,
    RECEIPT_FILENAME,
    UNITS_DIRNAME,
    append_journal,
    next_journal_seq,
    read_unit_states,
    write_unit_receipt,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_launch_facade import (
    admission_unit_results,
    next_admission_actions,
    summarize_admission,
)
from sase.core.agent_launch_wire import (
    LAUNCH_ADMISSION_JOURNAL_SCHEMA_VERSION,
    LaunchAdmissionSummaryWire,
    LaunchPlanWire,
    LaunchUnitResultWire,
    LaunchUnitWire,
    agent_launch_wire_to_json_dict,
)
from sase.core.atomic_json import write_json_marker_atomic
from sase.core.runner_slots import runner_slot_admission_lock


def _reap_spawned_runner_pids(pids: Iterable[int]) -> None:
    """Reap exited runner children without touching unrelated PIDs.

    Only PIDs the coordinator itself spawned are passed in; each is reaped
    with ``waitpid(pid, WNOHANG)`` so an exited runner never stays a zombie
    under the coordinator. ``waitpid(-1)`` is never used: CPython turns a
    status stolen by another reaper into ``returncode == 0``, which could mask
    a failing ``%if`` or proc subprocess as success. ``is_process_running``
    already reports zombies as not running (it checks for ``Z`` in
    ``/proc/<pid>/status``), so reaping also keeps ``pid:``-identity
    settlement from waiting on a zombie.

    All wait errors are ignored: a PID that is still running, already
    reaped, or never a child of this process simply has nothing to collect.
    """

    for pid in pids:
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            continue
        if pid_int <= 0:
            continue
        try:
            os.waitpid(pid_int, os.WNOHANG)
        except (ChildProcessError, OSError):
            continue


@dataclass(frozen=True)
class AdmissionProgress:
    complete: bool
    paused: bool
    summary: LaunchAdmissionSummaryWire
    unit_results: tuple[LaunchUnitResultWire, ...]
    results: list[AgentLaunchResult]
    receipt: dict[str, Any]


@dataclass
class AdmissionEngine(AdmissionCancelMixin):
    """In-process admission driver with injectable wait/dispatch hooks."""

    plan: LaunchPlanWire
    admission_dir: Path
    request_id: str
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    cancelled: Callable[[], bool] = lambda: False
    pause_requested: Callable[[], bool] = lambda: False
    wait_resolver: WaitResolver | None = None
    condition_evaluator: ConditionEvaluator | None = None
    agent_dispatcher: UnitDispatcher | None = None
    proc_dispatcher: UnitDispatcher | None = None
    poll_seconds: float = POLL_SECONDS
    project_file: str | None = None
    source_cwd: str | None = None
    safe_inputs: dict[str, Any] = field(default_factory=dict)
    bead_stores: Mapping[str, Path] = field(default_factory=dict)
    results: list[AgentLaunchResult] = field(default_factory=list)
    _waiting_since: dict[str, float] = field(default_factory=dict)
    _proc_capacity_requested_at: dict[str, str] = field(default_factory=dict)
    _proc_capacity_eligible_since: dict[str, str] = field(default_factory=dict)
    _next_seq: int = 1
    _canceled_beads_read_at: float | None = None

    def run(self, *, until_blocked: bool = False) -> AdmissionProgress:
        """Drive the journal until complete, cancelled, or blocked on waits."""

        self.admission_dir.mkdir(parents=True, exist_ok=True)
        record_unit_launch_beads(self.admission_dir, self.plan)
        record_declared_clan_tribes(self.admission_dir, self.plan)
        self._next_seq = next_journal_seq(self.admission_dir)
        idle_seconds = self.poll_seconds
        while True:
            if self.cancelled():
                return self._progress(complete=self._cancel_open_units())
            states = self._states()
            # Before waits, holds and capacity: a unit blocked on one of them
            # must not stay queued for a canceled bead.
            if self._cancel_units_of_canceled_beads(states):
                states = self._states()
            if all_terminal(self.plan, states):
                return self._progress(complete=True)
            if self.pause_requested():
                return self._progress(complete=False, paused=True)
            actions = next_admission_actions(
                self.plan,
                states,
                self._wait_facts(states),
                self._hold_blocks(states),
            )
            if not actions:
                progress = self._progress(complete=all_terminal(self.plan, states))
                if progress.complete or until_blocked:
                    return progress
                # A wait can last as long as the work it waits for, so an idle
                # coordinator backs off instead of polling the stores flat out.
                self._reap_spawned_runners()
                self.sleep(idle_seconds)
                idle_seconds = max(
                    self.poll_seconds, min(idle_seconds * 2, MAX_IDLE_POLL_SECONDS)
                )
                continue
            idle_seconds = self.poll_seconds
            for action in actions:
                if self.cancelled():
                    return self._progress(complete=self._cancel_open_units())
                if self.pause_requested():
                    return self._progress(complete=False, paused=True)
                outcome = self._apply_action(action)
                if outcome == "blocked":
                    if until_blocked:
                        return self._progress(complete=False)
                    self._reap_spawned_runners()
                    self.sleep(self.poll_seconds)
                    break
                if outcome == "replan":
                    break

    def _states(self) -> dict[str, dict[str, Any]]:
        return read_unit_states(self.admission_dir)

    def _wait_facts(self, states: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        resolver = self.wait_resolver or resolve_wait_facts
        return resolver(
            self.plan,
            states,
            now=self.clock(),
            waiting_since=self._waiting_since,
        )

    def _hold_blocks(self, states: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        return proc_hold_blocks(
            self.plan,
            states,
            request_id=self.request_id,
            now_seconds=self.clock(),
        )

    def _apply_action(self, action: Mapping[str, Any]) -> str | None:
        kind = str(action.get("kind") or "")
        logical_id = str(action.get("logical_id") or "")
        if kind == "reserve":
            self._journal(logical_id, "reserved")
            return None
        if kind == "wait":
            self._waiting_since.setdefault(logical_id, self.clock())
            self._journal(logical_id, "waiting")
            return None
        if kind == "check":
            waited = list(action.get("waited_outcomes") or [])
            try:
                ensure_unit_hold_armed(
                    self.admission_dir, self.plan, self.request_id, logical_id
                )
            except LaunchHoldError as exc:
                self._journal(
                    logical_id, "launch_error", waited_outcomes=waited, message=str(exc)
                )
                return "replan"
            return self._apply_check(action)
        if kind == "eligible":
            waited = list(action.get("waited_outcomes") or [])
            try:
                ensure_unit_hold_armed(
                    self.admission_dir, self.plan, self.request_id, logical_id
                )
            except LaunchHoldError as exc:
                self._journal(
                    logical_id, "launch_error", waited_outcomes=waited, message=str(exc)
                )
                return None
            self._journal(
                logical_id,
                "eligible",
                waited_outcomes=waited,
            )
            return None
        if kind == "dispatch":
            fingerprint = str(action.get("fingerprint") or "")
            unit = unit_by_logical_id(self.plan, logical_id)
            canceled = self._canceled_units([unit]).get(logical_id)
            if canceled is not None:
                self._journal(
                    logical_id,
                    "cancelled",
                    fingerprint=fingerprint,
                    message=canceled.reason,
                    extra=self._interrupted_dispatch(unit),
                )
                return "replan"
            if str(action.get("unit_kind") or "") == "proc":
                commit = self._commit_proc_pre_run(unit, fingerprint)
                if commit == "blocked":
                    return "blocked"
                if commit == "failed":
                    return None
                proc_dispatcher = self.proc_dispatcher or dispatch_proc_unit
                ok, identity, message, spawned = call_proc_dispatcher(
                    proc_dispatcher,
                    unit,
                    fingerprint,
                    self._proc_context(unit, action),
                )
                extra: dict[str, Any] = {}
            else:
                self._journal(logical_id, "dispatching", fingerprint=fingerprint)
                try:
                    ok, identity, message, spawned, extra = unpack_agent_dispatch(
                        self._dispatch_agent(unit, fingerprint)
                    )
                except BeadCanceledError as exc:
                    # The refusal comes before the spawn, so nothing runs.
                    ok, identity, message, spawned = False, None, str(exc), []
                    extra = {"cancelled_before_dispatch": True}
                except BeadTakeoverRefusedError as exc:
                    ok, identity, message, spawned = False, None, str(exc), []
                    extra = {}
            self.results.extend(spawned)
            self._reap_spawned_runners()
            if not ok and extra.get("dependency_failed_before_dispatch") is True:
                self._journal(
                    logical_id,
                    "skipped",
                    fingerprint=fingerprint,
                    message=message or "dependency_failed",
                    extra=extra,
                )
                return "replan"
            if not ok and extra.get("cancelled_before_dispatch") is True:
                self._journal(
                    logical_id,
                    "cancelled",
                    fingerprint=fingerprint,
                    message=message or "cancelled before dispatch",
                    extra=extra,
                )
                return "replan"
            if ok:
                reanchor_dispatched_agent_hold(
                    self.admission_dir,
                    unit,
                    self.request_id,
                    list(spawned),
                )
                write_unit_receipt(
                    self.admission_dir,
                    logical_id=logical_id,
                    fingerprint=fingerprint,
                    identity=identity or logical_id,
                    unit=unit,
                    extra=extra,
                    producer=launched_agent_evidence(spawned),
                )
                self._journal(
                    logical_id,
                    "launched",
                    fingerprint=fingerprint,
                    identity=identity or logical_id,
                    message=message,
                    extra=extra,
                )
                return None
            self._journal(
                logical_id,
                "launch_error",
                fingerprint=fingerprint,
                message=message or "launch_error",
                extra=extra,
            )
            return None
        if kind == "fail_check":
            recovered = self._recover_condition(logical_id)
            if recovered is not None:
                verdict, message = recovered
                phase = {
                    "eligible": "eligible",
                    "skipped": "skipped",
                    "condition_error": "condition_error",
                }.get(verdict, "condition_error")
                self._journal(logical_id, phase, message=message or verdict)
                return "replan"
            self._journal(
                logical_id,
                "condition_error",
                message=str(action.get("message") or "check_interrupted"),
            )
            return "replan"
        if kind == "fail_dispatch":
            self._journal(
                logical_id,
                "launch_error",
                message=str(action.get("message") or "dispatch_interrupted"),
            )
            return None
        if kind == "record_launched":
            identity = str(action.get("identity") or logical_id)
            self._journal(logical_id, "launched", identity=identity)
        return None

    def _dispatch_agent(self, unit: LaunchUnitWire, fingerprint: str) -> Any:
        if self.agent_dispatcher is not None:
            return self.agent_dispatcher(unit, fingerprint)
        return dispatch_agent_unit(
            unit,
            fingerprint,
            selected_project=self.plan.selected_project,
            source_cwd=self.source_cwd,
            request_id=self.request_id,
            admission_dir=self.admission_dir,
        )

    def _interrupted_dispatch(self, unit: LaunchUnitWire) -> dict[str, Any]:
        """Say that *unit* may already run elsewhere, if its dispatch broke off.

        Only a dispatch to another machine is asked for a second time.
        """
        state = self._states().get(unit.logical_id) or {}
        if state.get("phase") != "dispatching":
            return {}
        target = getattr(unit.payload, "dispatch_target", None)
        return {"uncertain": True, "dispatch_target": target}

    def _commit_proc_pre_run(self, unit: LaunchUnitWire, fingerprint: str) -> str:
        """Recheck holds and commit the proc's pre-run dispatch transition.

        Returns ``committed`` after journaling ``dispatching`` under
        ``runner_slots.lock``, ``blocked`` when a hold or capacity gate
        still applies, or ``failed`` after journaling a launch error.
        Process spawn stays outside the lock. Once ``dispatching`` is
        journaled the proc is immune to later arms.
        """
        logical_id = unit.logical_id
        invalid_capacity: ProcCapacityAdmission | None = None
        blocked_capacity: ProcCapacityAdmission | None = None
        with runner_slot_admission_lock():
            if proc_unit_blocked_by_hold(
                self.plan,
                unit,
                self._states().get(logical_id) or {},
                request_id=self.request_id,
                now_seconds=self.clock(),
                notify=False,
            ):
                return "blocked"
            capacity = self._proc_capacity_admission(unit, acquire_lock=False)
            if capacity is not None and capacity.invalid:
                invalid_capacity = capacity
            elif capacity is not None and not capacity.admitted:
                blocked_capacity = capacity
            else:
                self._journal(logical_id, "dispatching", fingerprint=fingerprint)
                return "committed"
        if invalid_capacity is not None:
            self._journal(
                logical_id,
                "launch_error",
                fingerprint=fingerprint,
                message=invalid_capacity.message or "proc capacity admission failed",
            )
            return "failed"
        prior_state = self._states().get(logical_id) or {}
        prior_waited = prior_state.get("waited_outcomes") or []
        self._journal(
            logical_id,
            "eligible",
            waited_outcomes=list(prior_waited),
            message=(
                blocked_capacity.message
                if blocked_capacity is not None and blocked_capacity.message
                else "proc blocked by runner capacity"
            ),
        )
        return "blocked"

    def _proc_capacity_admission(
        self, unit: LaunchUnitWire, *, acquire_lock: bool = True
    ) -> ProcCapacityAdmission | None:
        if not proc_requires_capacity_admission(unit):
            return None
        now_seconds = self.clock()
        requested_at = self._proc_capacity_requested_at.setdefault(
            unit.logical_id, iso_from_unix(now_seconds)
        )
        now_dt = datetime.fromtimestamp(now_seconds, UTC)
        now = now_dt.isoformat()
        decision = evaluate_proc_capacity_admission(
            unit,
            admission_dir=self.admission_dir,
            request_id=self.request_id,
            selected_project=resolve_unit_project(unit, self.plan.selected_project),
            requested_at=requested_at,
            eligible_since=self._proc_capacity_eligible_since.get(unit.logical_id),
            now=now_dt,
            acquire_lock=acquire_lock,
        )
        if any(
            blocker.get("code") == "deference-window" for blocker in decision.blockers
        ):
            self._proc_capacity_eligible_since.setdefault(unit.logical_id, now)
        elif unit.logical_id in self._proc_capacity_eligible_since:
            self._proc_capacity_eligible_since.pop(unit.logical_id, None)
        return decision

    def _proc_context(
        self, unit: LaunchUnitWire, action: Mapping[str, Any]
    ) -> dict[str, Any]:
        return {
            "logical_unit": unit.logical_id,
            "request_id": self.request_id,
            "selected_project": resolve_unit_project(unit, self.plan.selected_project),
            "source_cwd": self.source_cwd,
            "admission_dir": str(self.admission_dir),
            "work_dir": str(self.admission_dir / UNITS_DIRNAME / unit.logical_id),
            "cancelled": self.cancelled,
            "waited_outcomes": list(action.get("waited_outcomes") or []),
            "condition_result": (self._states().get(unit.logical_id) or {}).get(
                "message"
            ),
            "python_executable": sys.executable,
        }

    def _journal(
        self,
        logical_id: str,
        phase: str,
        *,
        fingerprint: str | None = None,
        identity: str | None = None,
        waited_outcomes: list[dict[str, Any]] | None = None,
        message: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        if phase in {"skipped", "condition_error", "launch_error", "cancelled"}:
            unit = unit_by_logical_id(self.plan, logical_id)
            release_unit_hold_if_terminal(unit, self.request_id)
        entry: dict[str, Any] = {
            "schema_version": LAUNCH_ADMISSION_JOURNAL_SCHEMA_VERSION,
            "seq": self._next_seq,
            "logical_id": logical_id,
            "phase": phase,
            "recorded_at_unix": self.clock(),
        }
        self._next_seq += 1
        if fingerprint:
            entry["fingerprint"] = fingerprint
        if identity:
            entry["identity"] = identity
        if waited_outcomes is not None:
            entry["waited_outcomes"] = waited_outcomes
        if message:
            entry["message"] = message
        if extra:
            for key in (
                "dispatch_target",
                "workspace_reference",
                "operation_key",
                "locator",
                "receipt_state",
                "uncertain",
            ):
                value = extra.get(key)
                if value is not None:
                    entry[key] = value
        append_journal(self.admission_dir, entry)

    def _reap_spawned_runners(self) -> None:
        """Reap exited children among this coordinator's runner PIDs."""
        try:
            _reap_spawned_runner_pids(
                result.pid for result in self.results if result.pid
            )
        except Exception:  # noqa: BLE001 - reaping must never break admission
            return

    def _progress(self, *, complete: bool, paused: bool = False) -> AdmissionProgress:
        states = self._states()
        summary = summarize_admission(self.plan, states)
        receipt = {
            "schema_version": LAUNCH_ADMISSION_JOURNAL_SCHEMA_VERSION,
            "request_id": self.request_id,
            "plan_digest": self.plan.content_digest,
            "plan_schema_version": self.plan.schema_version,
            "complete": complete,
            "summary": agent_launch_wire_to_json_dict(summary),
            "units": [
                agent_launch_wire_to_json_dict(result)
                for result in admission_unit_results(self.plan, states)
            ],
        }
        write_json_marker_atomic(self.admission_dir / RECEIPT_FILENAME, receipt)
        return AdmissionProgress(
            complete=complete,
            paused=paused,
            summary=summary,
            unit_results=tuple(admission_unit_results(self.plan, states)),
            results=list(self.results),
            receipt=receipt,
        )


__all__ = [
    "AdmissionEngine",
    "AdmissionProgress",
    "request_project_file",
    "request_safe_inputs",
    "request_source_cwd",
    "typed_plan_from_request",
]
