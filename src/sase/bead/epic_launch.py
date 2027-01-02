"""Shared host-side launch helpers for approved epic plans."""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.core.agent_tribe import canonicalize_agent_tribe_metadata
from sase.plan_chain import (
    agent_session_base,
    agent_session_parallel_value,
    agent_session_value,
)


if TYPE_CHECKING:
    from sase.core.runner_slots.queue_roles import QueueRoles
    from sase.macro.queue_directive import QueueCapacity
    from sase.procs.models import Proc
    from sase.monitor.models import MonitorRecord
    from sase.workspace_provider.lease import OperationalLease
    from sase.macro.directive_edit import PromptWaitDirective


_EPIC_LAUNCH_COMMAND = ["sase", "bead", "work"]
_EPIC_LAUNCH_TAGS = ("epic", "launch")
_EPIC_LAUNCH_SUBMIT_LOCK = "epic-launch-submit"
_EPIC_LAUNCH_TIMEOUT_SECONDS = 4 * 60 * 60
_EPIC_LAUNCH_LEASE_WORKFLOW = "epic-launch"
_logger = logging.getLogger(__name__)

type EpicLaunchOrigin = Literal["ace", "telegram", "cli", "axe", "api"]
type EpicLaunchSubmission = MonitorRecord | Proc

_GATE_SOURCE_TO_EPIC_LAUNCH_ORIGIN: dict[str, EpicLaunchOrigin] = {
    "tui": "ace",
    "telegram": "telegram",
    "auto_resolution": "axe",
}


def epic_launch_origin_from_gate_source(
    source: str | None,
) -> EpicLaunchOrigin:
    """Map a neutral gate response source to its epic-launch origin."""
    return _GATE_SOURCE_TO_EPIC_LAUNCH_ORIGIN.get(source or "", "api")


def build_epic_launch_argv(
    plan_file: str | Path,
    *,
    artifacts_dir: str | Path | None = None,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    queue_roles: QueueRoles | None = None,
    urgency: int | None = None,
    cl_name: str | None = None,
    yes_to_all: bool = True,
    expect_prompt_snapshot: bool = True,
    wait_spec: PromptWaitDirective | None = None,
) -> list[str]:
    """Build the canonical approved-epic launch command."""
    from sase.bead.work_queue_flags import epic_queue_flags

    confirmation_flag = "--yes-to-all" if yes_to_all else "--yes"
    argv = [*_EPIC_LAUNCH_COMMAND, str(plan_file), confirmation_flag]
    if artifacts_dir is not None:
        argv.extend(["--artifacts-dir", str(artifacts_dir)])
    argv.extend(epic_queue_flags(capacity, weight, queue_roles, urgency))
    if cl_name:
        argv.extend(["--cl-name", cl_name])
    if expect_prompt_snapshot:
        argv.append("--expect-prompt-snapshot")
    if wait_spec:
        from sase.wait_spec import format_wait_spec

        argv.extend(["--wait", format_wait_spec(wait_spec)])
    return argv


def _created_status_for_plan(plan_file: str | Path) -> str:
    """Return the completion status matching the authored plan-file tier."""
    from sase.sdd.plan_tiers import read_plan_tier

    return (
        "LEGEND CREATED"
        if read_plan_tier(Path(plan_file)) == "legend"
        else "EPIC CREATED"
    )


def _write_epic_launch_argv(
    artifacts_dir: str | Path | None,
    argv: list[str],
) -> None:
    """Best-effort durable recovery hint for orphaned epic-launch handoffs."""
    if artifacts_dir is None:
        return
    path = Path(artifacts_dir).expanduser() / "epic_launch_argv.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"argv": list(argv)}, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except Exception:
        return


def resolve_epic_launch_project(
    project_dir: str | Path | None,
    *,
    agent_project_file: str | Path | None = None,
) -> str:
    """Resolve an approved epic's canonical SASE project identity.

    Returns durable project identity only -- never a primary execution cwd.
    Callers acquire an operational lease for the returned project before
    doing any mutating launch work.
    """
    project_file_value = (
        str(agent_project_file).strip() if agent_project_file is not None else ""
    )
    if project_file_value:
        project_name = Path(project_file_value).expanduser().parent.name
        from sase.core.paths import is_valid_sase_project_name

        if not is_valid_sase_project_name(project_name):
            raise ValueError(
                "agent project file does not identify a valid SASE project: "
                f"{agent_project_file}"
            )
        return project_name

    if project_dir is None or not str(project_dir).strip():
        raise ValueError(
            "project_dir or agent_project_file is required to resolve epic "
            "launch project identity"
        )
    project_path = Path(project_dir).expanduser().resolve(strict=False)
    try:
        from sase.workspace_provider import get_workspace_name

        discovered_name = get_workspace_name(str(project_path))
    except Exception:
        discovered_name = None
    if not discovered_name:
        discovered_name = re.sub(r"_\d+$", "", project_path.name)

    from sase.project_aliases import resolve_project_alias_ref

    return resolve_project_alias_ref(discovered_name)


def start_epic_launch_monitor(
    plan_file: str | Path,
    *,
    project: str,
    host_action_data: dict[str, str] | None = None,
    artifacts_dir: str | Path | None = None,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    queue_roles: QueueRoles | None = None,
    urgency: int | None = None,
    cl_name: str | None = None,
    origin: EpicLaunchOrigin = "api",
    wait_spec: PromptWaitDirective | None = None,
) -> EpicLaunchSubmission:
    """Start one monitor member for an approved epic plan.

    Acquires a durable operational workspace lease for *project* and starts
    the launch in the leased checkout -- never in the user-owned primary
    checkout. If the planner's lane is no longer resolvable, fall back to
    the same leased-workspace proc path instead of an unclaimed one so the
    approved epic still launches. Any failure before the monitor or proc
    acknowledges its start releases the preclaim.

    Raises:
        MonitorError: The monitor could not be started after lane resolution.
        ProcSubmitError: The fallback task could not be recorded or started.
        RuntimeError: The operational workspace lease could not be acquired.
    """
    from sase.logs._bounded import log_file_lock
    from sase.procs import procs_dir
    from sase.workspace_provider.lease import (
        acquire_operational_lease,
        release_operational_lease,
    )

    resolved_plan = Path(plan_file).expanduser().resolve(strict=False)
    if existing := _active_epic_launch_for_plan(resolved_plan):
        return existing

    logical_argv, execution_argv = _epic_launch_command_pair(
        plan_file,
        artifacts_dir=artifacts_dir,
        capacity=capacity,
        weight=weight,
        queue_roles=queue_roles,
        urgency=urgency,
        cl_name=cl_name,
        wait_spec=wait_spec,
    )
    _write_epic_launch_argv(artifacts_dir, logical_argv)
    command = shlex.join(logical_argv)
    stop_status = _created_status_for_plan(plan_file)
    is_legend = stop_status == "LEGEND CREATED"
    label = f"{'Legend' if is_legend else 'Epic'} launch · {Path(plan_file).stem}"
    with log_file_lock(procs_dir() / _EPIC_LAUNCH_SUBMIT_LOCK):
        if existing := _active_epic_launch_for_plan(resolved_plan):
            return existing
        lane = _epic_launch_lane(host_action_data or {}, artifacts_dir=artifacts_dir)
        lease = acquire_operational_lease(
            project,
            workflow=_EPIC_LAUNCH_LEASE_WORKFLOW,
            holder=lane or "epic-launch",
            cl_name=cl_name,
        )
        transferred = False
        try:
            if lane:
                try:
                    from sase.monitor.models import MonitorLaneError
                    from sase.monitor.start import StartMonitorRequest, start_monitor

                    record = start_monitor(
                        StartMonitorRequest(
                            command=command,
                            execution_argv=execution_argv,
                            reason=(
                                f"Launch the approved {'legend' if is_legend else 'epic'} "
                                f"from {Path(plan_file).name}"
                            ),
                            timeout_seconds=_EPIC_LAUNCH_TIMEOUT_SECONDS,
                            cwd=str(lease.checkout_dir),
                            project_name=project,
                            lane=lane,
                            label=label,
                            next_action=None,
                            start_status=(
                                "LEGEND APPROVED" if is_legend else "EPIC APPROVED"
                            ),
                            stop_status=stop_status,
                            inherit_lane_workspace_claim=False,
                            transfer_claim_from_pid=lease.claim_pid,
                            queue_weight_override=0.0,
                        )
                    )
                    transferred = True
                    return record
                except MonitorLaneError:
                    _logger.warning(
                        "Falling back to leased epic launch task for %s: "
                        "planner lane %r is not resolvable",
                        resolved_plan,
                        lane,
                        exc_info=True,
                    )
            else:
                _logger.warning(
                    "Falling back to leased epic launch task for %s: planner lane "
                    "is unavailable",
                    resolved_plan,
                )
            result = _submit_epic_launch_task(
                plan_file,
                lease=lease,
                artifacts_dir=artifacts_dir,
                capacity=capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
                cl_name=cl_name,
                origin=origin,
                project=project,
                label=label,
                resolved_plan=resolved_plan,
                wait_spec=wait_spec,
            )
            transferred = True
            return result
        finally:
            if not transferred:
                release_operational_lease(lease)


def _epic_launch_lane(
    host_action_data: dict[str, str],
    *,
    artifacts_dir: str | Path | None,
) -> str | None:
    meta = _read_agent_meta_best_effort(artifacts_dir)
    exact_name = _optional_text(meta.get("name"))
    if _uses_exact_agent_lane(meta):
        return exact_name or _optional_text(host_action_data.get("agent_name"))
    raw_agent_session = _optional_text(agent_session_value(meta))
    if raw_agent_session:
        return raw_agent_session
    if exact_name:
        return agent_session_base(exact_name) or exact_name

    raw_action_name = host_action_data.get("agent_name")
    if raw_action_name:
        return agent_session_base(raw_action_name) or raw_action_name
    return None


def _uses_exact_agent_lane(meta: dict[str, Any]) -> bool:
    """Return whether clan (or legacy parallel-family) metadata pins the lane."""
    if _optional_text(meta.get("agent_clan")):
        return True
    return agent_session_parallel_value(meta) is True


def _optional_text(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _read_agent_meta_best_effort(artifacts_dir: str | Path | None) -> dict[str, Any]:
    if artifacts_dir is None:
        return {}
    meta_path = Path(artifacts_dir).expanduser() / "agent_meta.json"
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _submit_epic_launch_task(
    plan_file: str | Path,
    *,
    lease: OperationalLease,
    artifacts_dir: str | Path | None,
    capacity: QueueCapacity | None,
    weight: float | None,
    queue_roles: QueueRoles | None,
    urgency: int | None,
    cl_name: str | None,
    origin: EpicLaunchOrigin,
    project: str,
    label: str,
    resolved_plan: Path,
    wait_spec: PromptWaitDirective | None = None,
) -> Proc:
    """Submit the leased-workspace proc fallback for an approved epic plan."""
    from sase.procs.request import ProcSubmitRequest
    from sase.workspace_provider.lease import submit_via_lease

    if existing := _active_epic_launch_for_plan(resolved_plan):
        return existing
    logical_argv, execution_argv = _epic_launch_command_pair(
        plan_file,
        artifacts_dir=artifacts_dir,
        capacity=capacity,
        weight=weight,
        queue_roles=queue_roles,
        urgency=urgency,
        cl_name=cl_name,
        wait_spec=wait_spec,
    )
    return submit_via_lease(
        ProcSubmitRequest(
            argv=execution_argv,
            command=logical_argv,
            label=label,
            cwd=str(lease.checkout_dir),
            origin=origin,
            project=project,
            session_id=None,
            tags=_EPIC_LAUNCH_TAGS,
            cl_name=cl_name,
        ),
        lease,
    )


@dataclass(frozen=True, slots=True)
class _EpicLaunchProc:
    """An epic launch that runs as a background process, not as a monitor."""

    proc: Proc
    plan_file: Path
    planner_dir: str | None
    """The artifacts directory of the agent that planned the epic."""


def active_epic_launches() -> Iterator[_EpicLaunchProc]:
    """Yield every epic launch that a background process is carrying out."""
    from sase.procs import (
        ACTIVE_PROC_STATUSES,
        COMMAND_PROC_KIND,
        DETACHED_PROC_KIND,
        read_procs,
    )

    for proc in read_procs(
        status=ACTIVE_PROC_STATUSES,
        kind={COMMAND_PROC_KIND, DETACHED_PROC_KIND},
    ):
        if not set(_EPIC_LAUNCH_TAGS).issubset(proc.tags):
            continue
        logical = _logical_epic_launch_argv(proc.command or proc.argv)
        if len(logical) < 4 or logical[:3] != _EPIC_LAUNCH_COMMAND:
            continue
        options = dict(pairwise(logical))
        yield _EpicLaunchProc(
            proc=proc,
            plan_file=_resolved_plan_path(logical[3], cwd=proc.cwd),
            planner_dir=options.get("--artifacts-dir"),
        )


def _active_epic_launch_for_plan(plan_file: Path) -> Proc | None:
    """Return the newest active launch for *plan_file*, if any."""
    return next(
        (
            launch.proc
            for launch in active_epic_launches()
            if launch.plan_file == plan_file
        ),
        None,
    )


def _epic_launch_command_pair(
    plan_file: str | Path,
    *,
    artifacts_dir: str | Path | None,
    capacity: QueueCapacity | None,
    weight: float | None,
    queue_roles: QueueRoles | None,
    urgency: int | None,
    cl_name: str | None,
    wait_spec: PromptWaitDirective | None = None,
) -> tuple[list[str], list[str]]:
    from sase.dev_update.code_swap_lock import guarded_exec_argv

    logical_argv = build_epic_launch_argv(
        plan_file,
        artifacts_dir=artifacts_dir,
        capacity=capacity,
        weight=weight,
        queue_roles=queue_roles,
        urgency=urgency,
        cl_name=cl_name,
        wait_spec=wait_spec,
    )
    return logical_argv, guarded_exec_argv(logical_argv)


def _logical_epic_launch_argv(command: list[str]) -> list[str]:
    from sase.dev_update.code_swap_lock import logical_argv_from_guarded_exec

    return logical_argv_from_guarded_exec(command)


def is_epic_launch_execution(execution_argv: object) -> bool:
    """Return whether a monitor's execution argv is SASE's own epic launch.

    Only host-owned monitors record one, so an agent that monitors
    ``sase bead work`` itself does not match.
    """
    if not isinstance(execution_argv, list):
        return False
    command = _logical_epic_launch_argv([str(part) for part in execution_argv])
    return command[:3] == _EPIC_LAUNCH_COMMAND


def _resolved_plan_path(plan_file: str | Path, *, cwd: str | Path) -> Path:
    path = Path(plan_file).expanduser()
    if not path.is_absolute():
        path = Path(cwd).expanduser() / path
    return path.resolve(strict=False)


def _update_epic_launch_metadata(
    artifacts_dir: str | Path | None,
    *,
    epic_id: str,
    sdd_plan_path: str,
) -> None:
    """Best-effort back-fill of planner metadata after a host launch.

    Worker rows (a ``phase_bead_id`` or ``epic_plan_ref`` is present) keep
    their inherited ``epic_bead_id``: it names the epic they belong to, not
    one they launched. A child epic a worker launched is recorded in its
    ``created_epics`` list instead.
    """
    if artifacts_dir is None:
        return
    try:
        from sase.core.agent_meta_update import update_agent_meta_locked

        def _backfill(meta: dict[str, Any]) -> None:
            if not meta.get("phase_bead_id") and not meta.get("epic_plan_ref"):
                meta["epic_bead_id"] = epic_id
            meta["epic_started_at"] = datetime.now(UTC).isoformat()
            meta["plan_committed"] = True
            meta["sdd_plan_path"] = sdd_plan_path
            canonicalize_agent_tribe_metadata(meta)

        update_agent_meta_locked(artifacts_dir, _backfill)
    except Exception:
        return


def finish_epic_launch(
    plan_file: str,
    *,
    artifacts_dir: str | Path | None,
    cl_name: str | None,
    result: Any | None = None,
    error: Exception | None = None,
    canceled_reason: str | None = None,
    wait_spec: PromptWaitDirective | None = None,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    queue_roles: QueueRoles | None = None,
    urgency: int | None = None,
) -> None:
    """Best-effort approval metadata and notification handling.

    *canceled_reason* says that the epic was left out on purpose. The planner's
    held-back completion still goes out, silently, and nothing else is sent.
    """
    if artifacts_dir is None and not cl_name:
        return
    if result is not None and bool(getattr(result, "dry_run", False)):
        return

    epic_id = getattr(result, "epic_id", None) if result is not None else None
    archived_plan_path = (
        getattr(result, "archived_plan_path", None) if result is not None else None
    )
    launched = bool(getattr(result, "launched", False)) if result is not None else False
    success = error is None and bool(epic_id) and launched
    if success:
        try:
            _update_epic_launch_metadata(
                artifacts_dir,
                epic_id=str(epic_id),
                sdd_plan_path=str(archived_plan_path or plan_file),
            )
        except Exception:
            pass

    try:
        from sase.bead.epic_launch_handoff import (
            CompletionNotificationPayload,
            MONITOR_ARTIFACTS_ENV,
            claim_epic_completion,
            defer_epic_completion_until_monitor_settlement,
            fold_epic_launch_outcome,
            send_completion_payload,
            settlement_notification_action_data,
        )
        from sase.notifications.senders import notify_workflow_complete

        if canceled_reason:
            _finish_canceled_epic_launch(plan_file, artifacts_dir, canceled_reason)
            return
        argv = build_epic_launch_argv(
            plan_file,
            artifacts_dir=artifacts_dir,
            capacity=capacity,
            weight=weight,
            queue_roles=queue_roles,
            urgency=urgency,
            cl_name=cl_name,
            yes_to_all=False,
            wait_spec=wait_spec,
        )
        if success:
            detail = ""
            notes = [
                f"Epic {epic_id} launched from {Path(plan_file).name}",
                f"Plan: {archived_plan_path or plan_file}",
            ]
        else:
            if error is not None:
                detail = str(error)
            elif epic_id and not launched:
                detail = "epic launch was declined"
            else:
                detail = "epic id was not returned"
            notes = [
                f"Epic launch failed: {detail}",
                f"Resume with: {shlex.join(argv)}",
            ]
        deferred = claim_epic_completion(
            artifacts_dir,
            outcome={
                "success": success,
                "epic_id": str(epic_id) if epic_id is not None else None,
                "plan_file": plan_file,
                "detail": detail,
                "settled_at": datetime.now(UTC).isoformat(),
            },
        )
        monitor_artifacts_dir = os.environ.get(MONITOR_ARTIFACTS_ENV)
        if deferred is not None:
            payload = fold_epic_launch_outcome(
                deferred,
                success=success,
                epic_id=str(epic_id) if epic_id is not None else None,
                plan_file=plan_file,
                archived_plan_path=archived_plan_path,
                detail=detail,
                resume_argv=argv,
            )
            if defer_epic_completion_until_monitor_settlement(
                artifacts_dir,
                monitor_artifacts_dir,
                payload,
            ):
                return
            send_completion_payload(payload)
            return
        if monitor_artifacts_dir:
            payload = CompletionNotificationPayload(
                sender="epic-launch",
                cl_name=cl_name,
                success=success,
                notes=notes,
                action=None,
                action_data=settlement_notification_action_data(
                    artifacts_dir,
                    cl_name=cl_name,
                ),
                extra_files=[],
                silent=False,
                tags=["epic", "launch"],
            )
            if defer_epic_completion_until_monitor_settlement(
                artifacts_dir,
                monitor_artifacts_dir,
                payload,
            ):
                return
        notify_workflow_complete(
            "epic-launch",
            cl_name,
            success,
            notes,
            action_data=settlement_notification_action_data(
                artifacts_dir,
                cl_name=cl_name,
            ),
            tags=["epic", "launch"],
        )
    except Exception:
        pass


def _finish_canceled_epic_launch(
    plan_file: str, artifacts_dir: str | Path | None, reason: str
) -> None:
    from sase.bead.epic_launch_handoff import (
        MONITOR_ARTIFACTS_ENV,
        claim_epic_completion,
        defer_epic_completion_until_monitor_settlement,
        send_completion_payload,
    )

    note = f"Epic not launched: {reason}"
    monitor_artifacts_dir = os.environ.get(MONITOR_ARTIFACTS_ENV)
    if monitor_artifacts_dir:
        from sase.axe.run_agent_helpers_artifacts import update_meta_field

        # The launch monitor would otherwise end as EPIC CREATED.
        update_meta_field(monitor_artifacts_dir, "monitor_stop_status", "CANCELED")
    deferred = claim_epic_completion(
        artifacts_dir,
        outcome={
            "success": True,
            "epic_id": None,
            "plan_file": plan_file,
            "detail": note,
            "settled_at": datetime.now(UTC).isoformat(),
        },
    )
    if deferred is None:
        return
    payload = replace(
        deferred.payload, notes=[*deferred.payload.notes, note], silent=True
    )
    if not defer_epic_completion_until_monitor_settlement(
        artifacts_dir, monitor_artifacts_dir, payload
    ):
        send_completion_payload(payload)


__all__ = [
    "EpicLaunchOrigin",
    "EpicLaunchSubmission",
    "active_epic_launches",
    "build_epic_launch_argv",
    "epic_launch_origin_from_gate_source",
    "finish_epic_launch",
    "resolve_epic_launch_project",
    "start_epic_launch_monitor",
]
