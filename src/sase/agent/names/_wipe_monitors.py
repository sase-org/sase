"""Verify monitor custody and stop writers before removing a wipe batch.

Starter dirs carry a copied ``monitor_id`` marker from ``capture_monitor_handoff``,
so they are excluded from monitor custody and flow through the normal artifact path.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._wipe_payload import read_json_object

if TYPE_CHECKING:
    from sase.procs.models import Proc, ProcStoreSnapshot

    from ._wipe_plan import WipePlan

_WAIT_SECONDS = 5.0
_SOURCE = "force_reuse_cleanup"


@dataclass
class MonitorTarget:
    # Keep the monitor dependency local to the field that needs its type.
    if TYPE_CHECKING:
        from sase.monitor.models import MonitorRecord

    path: Path
    monitor_id: str
    project: str
    lane: str
    proc: Proc | None
    record: MonitorRecord | None
    meta: dict[str, Any]
    done: dict[str, Any]

    @property
    def pid(self) -> int | None:
        if self.proc is not None and self.proc.pid is not None:
            return self.proc.pid
        return self.record.pid if self.record else self.meta.get("pid")

    def alive(self) -> bool:
        if self.proc is not None and self.proc.pid is not None:
            from sase.procs.identity import supervisor_is_alive

            return supervisor_is_alive(self.proc.pid, self.proc.supervisor_id)
        from sase.monitor.identity import supervisor_is_alive as legacy_alive

        identity = (
            self.record.supervisor_identity
            if self.record
            else self.meta.get("monitor_supervisor_identity")
        )
        return legacy_alive(self.pid, identity)

    def observation(
        self, was_live: bool, error: str | None = None
    ) -> dict[str, object]:
        return {
            "name": self.meta.get("name") or self.done.get("name") or self.monitor_id,
            "artifacts_dir": str(self.path),
            "pid": self.pid,
            "was_live": was_live,
            "stop_status": "error"
            if error
            else "killed"
            if was_live
            else "already_stopped",
            "alive_after_stop": self.alive() if error else False,
            "detail": error,
        }


def _owner_paths(proc: Proc) -> set[Path]:
    from sase.procs.models import ARTIFACTS_LOG_OWNER
    from sase.procs.runtime import (
        proc_request_sidecar_path,
        read_json_object as read_request,
    )

    paths = set()
    request = read_request(proc_request_sidecar_path(proc.proc_id))
    directory = request.get("artifacts_dir")
    if isinstance(directory, str) and directory:
        paths.add(Path(directory).resolve())
    if proc.log_owner == ARTIFACTS_LOG_OWNER and proc.log_path:
        paths.add(Path(proc.log_path).resolve().parent)
    return paths


def _is_monitor_starter(meta: dict[str, Any]) -> bool:
    """Return whether *meta* positively identifies a monitor starter, not a member.

    ``monitor_id`` is written to both the monitor member and the agent that
    started it, so it cannot classify a row on its own. Only explicit
    non-member role evidence, a known non-member suffix, or the starter-only
    ``monitor_member_agent_name`` field counts as proof.
    """
    from sase.monitor_state import (
        MONITOR_AGENT_SESSION_ROLE,
        is_monitor_member_role,
    )
    from sase.plan_chain import (
        agent_session_role_for_suffix,
        agent_session_role_value,
    )

    raw_role = agent_session_role_value(meta)
    role = raw_role.strip() if isinstance(raw_role, str) else None
    raw_suffix = meta.get("role_suffix")
    suffix = raw_suffix if isinstance(raw_suffix, str) else None
    if is_monitor_member_role(role, suffix):
        return False
    if role and role != MONITOR_AGENT_SESSION_ROLE:
        return True
    if not role and suffix:
        suffix_role = agent_session_role_for_suffix(suffix)
        if (
            isinstance(suffix_role, str)
            and suffix_role
            and suffix_role != MONITOR_AGENT_SESSION_ROLE
        ):
            return True
    member_name = meta.get("monitor_member_agent_name")
    name = meta.get("name")
    if (
        isinstance(member_name, str)
        and member_name.strip()
        and isinstance(name, str)
        and name.strip()
        and member_name.strip() != name.strip()
    ):
        return True
    return False


def _target(
    path: Path, ids: set[str], snapshot: ProcStoreSnapshot | None = None
) -> MonitorTarget | None:
    from sase.monitor.settlement import project_name_from_artifacts_dir
    from sase.monitor.store import read_monitor_marker
    from sase.monitor_state import MONITOR_PROC_ORIGIN
    from sase.procs.settlement import is_named_proc_row
    from sase.procs.store import get_proc

    meta = read_json_object(path / "agent_meta.json") or {}
    done = read_json_object(path / "done.json") or {}
    claimed = bool(ids)
    if not claimed and meta and _is_monitor_starter(meta):
        return None
    ids = ids | {str(m["monitor_id"]) for m in (meta, done) if m.get("monitor_id")}
    if not ids:
        return None
    if len(ids) != 1:
        raise ValueError(f"conflicting monitor owners for {path}")
    monitor_id = next(iter(ids))
    if (meta or done) and not (meta.get("monitor_id") or done.get("monitor_id")):
        raise ValueError(f"unidentified replacement at {path}")
    if not monitor_id.strip() or any(
        m.get("proc_id") not in (None, monitor_id) for m in (meta, done)
    ):
        raise ValueError(f"conflicting monitor identity for {path}")
    project = project_name_from_artifacts_dir(str(path))
    proc = get_proc(monitor_id, snapshot=snapshot)
    if proc is not None:
        if (
            not is_named_proc_row(proc)
            or proc.origin != MONITOR_PROC_ORIGIN
            or _owner_paths(proc) != {path.resolve()}
            or (proc.project and project and proc.project != project)
        ):
            raise ValueError(f"cannot verify monitor proc {monitor_id} owns {path}")
        if (
            proc.status != "pending"
            and proc.pid is not None
            and meta.get("pid") not in (None, proc.pid)
        ):
            raise ValueError(f"monitor {monitor_id} has conflicting supervisor pids")
        if proc.supervisor_id and meta.get("monitor_supervisor_identity") not in (
            None,
            proc.supervisor_id,
        ):
            raise ValueError(f"monitor {monitor_id} supervisor identity changed")
    record = (
        read_monitor_marker(project, str(path), proc_snapshot=snapshot)
        if project
        else None
    )
    if record and (
        record.monitor_id != monitor_id or record.artifacts_dir != str(path)
    ):
        raise ValueError(f"monitor marker changed for {path}")
    name = meta.get("name") or done.get("name") or (proc.proc_name if proc else None)
    lane = (
        (record.lane if record else None)
        or meta.get("agent_session")
        or str(name or "").rpartition("--")[0]
    )
    if not project or not lane:
        raise ValueError(f"cannot verify monitor lane for {path}")
    if (
        not proc
        and meta.get("proc_id")
        and not done
        and not meta.get("monitor_settled")
    ):
        raise ValueError(f"monitor {monitor_id} has no confirmed proc owner")
    if (
        meta.get("monitor_stage_held")
        or meta.get("monitor_state") in {"staged", "held"}
        or (record and record.monitor_state == "staged")
    ):
        raise ValueError(f"monitor {monitor_id} start is staged or held")
    return MonitorTarget(path, monitor_id, project, lane, proc, record, meta, done)


def discover_monitors(plan: WipePlan) -> dict[Path, MonitorTarget]:
    """Use a single store view to find even a member that lost both markers."""
    from sase.monitor_state import MONITOR_PROC_ORIGIN
    from sase.procs.identity import supervisor_is_alive
    from sase.procs.models import ACTIVE_PROC_STATUSES
    from sase.procs.store import read_proc_snapshot

    if not plan.artifact_dirs:
        return {}
    snapshot = read_proc_snapshot()
    paths = {path.resolve(): path for path in plan.artifact_dirs}
    owners: dict[Path, set[str]] = {}
    for proc in snapshot.procs:
        if proc.origin != MONITOR_PROC_ORIGIN:
            continue
        if proc.status not in ACTIVE_PROC_STATUSES:
            if not supervisor_is_alive(proc.pid, proc.supervisor_id):
                continue
        for path in _owner_paths(proc):
            if path in paths:
                owners.setdefault(paths[path], set()).add(proc.proc_id)
    return {
        path: target
        for path in sorted(plan.artifact_dirs)
        if (target := _target(path, owners.get(path, set()), snapshot)) is not None
    }


def _fresh(target: MonitorTarget) -> MonitorTarget:
    current = _target(target.path, {target.monitor_id})
    assert current is not None
    old, new = target.proc, current.proc
    if (
        target.lane != current.lane
        or target.project != current.project
        or (old is None) != (new is None)
        or (
            old
            and new
            and (
                old.created_at != new.created_at
                or old.request_fingerprint != new.request_fingerprint
                or old.proc_name != new.proc_name
                or (old.pid is not None and old.pid != new.pid)
                or (old.supervisor_id and old.supervisor_id != new.supervisor_id)
            )
        )
        or (target.pid is not None and target.pid != current.pid)
        or (
            target.record
            and current.record
            and target.record.supervisor_identity
            and target.record.supervisor_identity != current.record.supervisor_identity
        )
        or (
            target.meta.get("monitor_id")
            and not current.meta.get("monitor_id")
            and current.meta
        )
    ):
        raise ValueError(
            f"monitor {target.monitor_id} owner changed during forced reuse"
        )
    return current


@contextmanager
def lock_monitor_lanes(targets: dict[Path, MonitorTarget]) -> Iterator[None]:
    from sase.logs._bounded import log_file_lock
    from sase.monitor.transaction import monitor_lane_lock_path

    locks = {monitor_lane_lock_path(t.project, t.lane) for t in targets.values()}
    with ExitStack() as stack:
        for path in sorted(locks):
            stack.enter_context(log_file_lock(path, timeout=_WAIT_SECONDS))
        yield


def _stop(target: MonitorTarget) -> MonitorTarget:
    from sase.monitor.models import TERMINAL_MONITOR_STATES
    from sase.monitor.store import stop_monitor
    from sase.procs.models import TERMINAL_PROC_STATUSES
    from sase.procs.submission import reconcile_named_procs, stop_named_proc

    current = _fresh(target)
    if current.proc and current.proc.status == "pending":
        # The starter holds this lock through acknowledgement and claim transfer.
        with lock_monitor_lanes({target.path: target}):
            current = _fresh(current)
            if (
                current.proc
                and current.proc.status == "pending"
                and (current.pid is not None or current.proc.supervisor_id)
            ):
                raise ValueError("monitor start still in progress")
    proc, record = current.proc, current.record
    if proc is not None:
        if proc.status in {"pending", "running"}:
            if current.alive() and (
                not proc.supervisor_id or proc.supervisor_id.startswith("pid-")
            ):
                raise ValueError(
                    "cannot signal a monitor without a supervisor identity"
                )
            if proc.status == "running" and record:
                stop_monitor(
                    record, wait_for_supervisor_exit=True, requested_by=_SOURCE
                )
            else:
                stop_named_proc(proc, requested_by=_SOURCE)
    elif record is not None and record.monitor_state == "running":
        if record.pid is None or (current.alive() and not record.supervisor_identity):
            raise ValueError("unresolved legacy monitor start")
        stop_monitor(record, wait_for_supervisor_exit=True)
    elif (
        record is None
        and current.done.get("monitor_state") not in TERMINAL_MONITOR_STATES
    ):
        raise ValueError("no verified monitor owner")

    deadline = time.monotonic() + _WAIT_SECONDS
    while current.alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if current.alive():
        raise ValueError("monitor supervisor has not exited")
    current = _fresh(current)
    if current.proc and current.proc.status == "settling":
        reconcile_named_procs(match=lambda row: row.proc_id == target.monitor_id)
        current = _fresh(current)
    if current.proc and current.proc.status not in TERMINAL_PROC_STATUSES:
        raise ValueError(f"monitor proc still {current.proc.status}")
    return current


def _has_remaining_claim(target: MonitorTarget) -> bool:
    from sase.monitor.claims import MONITOR_WORKSPACE_CLAIM_WORKFLOW
    from sase.running_field import get_claimed_workspaces
    from sase.workflows.utils import get_project_file_path

    if target.pid is None:
        return False
    found = False
    for row in get_claimed_workspaces(get_project_file_path(target.project)):
        if (
            row.workflow == MONITOR_WORKSPACE_CLAIM_WORKFLOW
            and row.pid == target.pid
            and row.artifacts_timestamp == target.path.name
        ):
            if row.pinned:
                raise ValueError("monitor workspace is protected by a retained claim")
            found = True
    return found


def _verify(target: MonitorTarget, plan: WipePlan) -> bool:
    """Verify exit and custody. Return whether a claim still needs settlement."""
    from sase.monitor.hijack_settlement import monitor_hijack_pending
    from sase.monitor.models import TERMINAL_MONITOR_STATES
    from sase.monitor_state import MONITOR_HANDOFF_FOLLOWUP_OUTCOMES
    from sase.procs.models import TERMINAL_PROC_STATUSES

    if target.alive():
        raise ValueError("monitor supervisor is still alive")
    if target.proc is not None:
        if target.proc.status not in TERMINAL_PROC_STATUSES:
            raise ValueError(f"monitor proc still {target.proc.status}")
    elif target.record:
        if (
            target.record.monitor_state not in TERMINAL_MONITOR_STATES
            or not target.record.settled
        ):
            raise ValueError("legacy monitor has not settled")
    elif target.done.get("monitor_state") not in TERMINAL_MONITOR_STATES:
        raise ValueError("legacy monitor markers disappeared")
    if monitor_hijack_pending(str(target.path), target.meta):
        raise ValueError("monitor is under hijack custody")
    outcome = target.meta.get("monitor_followup_outcome") or target.done.get(
        "monitor_followup_outcome"
    )
    if not outcome and target.proc and isinstance(target.proc.result, dict):
        outcome = target.proc.result.get("followup")
    if outcome == "hijacked":
        raise ValueError("monitor is under hijack custody")
    if outcome in MONITOR_HANDOFF_FOLLOWUP_OUTCOMES:
        successor = target.meta.get("monitor_followup_agent") or target.done.get(
            "monitor_followup_agent"
        )
        if not successor or not any(
            (read_json_object(path / filename) or {}).get("name") == successor
            for path in plan.artifact_dirs
            for filename in ("agent_meta.json", "done.json")
        ):
            raise ValueError(
                "monitor launched a successor outside the wipe plan; resolve the owner again"
            )
    return _has_remaining_claim(target)


def stop_monitors(
    targets: dict[Path, MonitorTarget],
    plan: WipePlan,
) -> list[dict[str, object]]:
    observations = []
    for path, target in targets.items():
        live = target.alive()
        try:
            current = _stop(target)
            _verify(current, plan)
            targets[path] = current
            observations.append(current.observation(live))
        except Exception as exc:  # noqa: BLE001 - fail the entire barrier
            observations.append(
                target.observation(live, str(exc) or type(exc).__name__)
            )
    return observations


def verify_monitors(targets: dict[Path, MonitorTarget], plan: WipePlan) -> None:
    """Recheck all owners under their lanes, then settle any leftover claims."""
    discovered = discover_monitors(plan)
    if discovered.keys() - targets.keys():
        raise ValueError("monitor ownership changed during forced reuse")
    remaining = []
    for path, target in targets.items():
        if path in discovered and discovered[path].monitor_id != target.monitor_id:
            raise ValueError(f"monitor at {path} changed during forced reuse")
        current = _fresh(target)
        if _verify(current, plan):
            remaining.append(current)

    # An old terminal member can still own a dirty checkout. If retention pins
    # it now, preserve the entire batch, including ordinary running markers.
    for target in remaining:
        from sase.monitor._settlement_retention import settle_missing_member_claim

        error = settle_missing_member_claim(
            str(target.path), target.meta, supervisor_pid=target.pid
        )
        if error or _has_remaining_claim(target):
            raise ValueError(error or "monitor workspace claim is unresolved")
