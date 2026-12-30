"""Verify monitor custody and stop writers before removing a wipe batch.

Starter dirs carry a copied ``monitor_id`` marker from ``capture_monitor_handoff``,
so they are excluded from monitor custody and flow through the normal artifact path.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Set
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._wipe_attempt import WipeBlockedError, WipeFailure, blaming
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
    unstarted_stage: bool = False
    starter_dir: Path | None = None

    @property
    def name(self) -> str:
        return str(self.meta.get("name") or self.done.get("name") or self.monitor_id)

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
            "name": self.name,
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


def _stage_starter_dir(path: Path, meta: dict[str, Any]) -> Path | None:
    from sase.monitor._start_stage_shared import claim_context
    from sase.monitor.staged_owner import launch_payload_path

    raw = meta.get("monitor_starter_artifacts_dir")
    if isinstance(raw, str) and raw.strip():
        return Path(raw).resolve()
    payload = read_json_object(launch_payload_path(str(path))) or {}
    starter = payload.get("starter")
    raw = starter.get("artifacts_dir") if isinstance(starter, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        # Cleanup can also find a starter in the frozen claim context.
        raw = claim_context(payload).get("starter_artifacts_dir")
    return Path(raw).resolve() if isinstance(raw, str) and raw.strip() else None


def _stage_agents(target: MonitorTarget) -> str:
    member = target.meta.get("name") or target.path
    starter = target.meta.get("monitor_starter_agent")
    if not starter and target.starter_dir:
        meta = (
            read_json_object(target.starter_dir / "agent_meta.json")
            or read_json_object(target.starter_dir / "done.json")
            or {}
        )
        starter = meta.get("name") or target.starter_dir
    return f"member {member}, starter {starter or 'unknown'}"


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
    target = MonitorTarget(path, monitor_id, project, lane, proc, record, meta, done)
    context = ""
    if meta.get("monitor_state") == "staged":
        target.starter_dir = _stage_starter_dir(path, meta)
        if (
            proc is None
            and not done
            and not (path / "done.json").exists()
            and not meta.get("monitor_settled")
            and (record is None or record.monitor_state == "staged")
            and meta.get("pid") is None
        ):
            target.unstarted_stage = True
            return target
        context = f" ({_stage_agents(target)})"
    if (
        not proc
        and meta.get("proc_id")
        and not done
        and not meta.get("monitor_settled")
    ):
        raise ValueError(f"monitor {monitor_id} has no confirmed proc owner{context}")
    if (
        meta.get("monitor_stage_held")
        or meta.get("monitor_state") in {"staged", "held"}
        or (record and record.monitor_state == "staged")
    ):
        raise ValueError(f"monitor {monitor_id} start is staged or held{context}")
    return target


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
    targets: dict[Path, MonitorTarget] = {}
    failures: list[WipeFailure] = []
    for path in sorted(plan.artifact_dirs):
        try:
            with blaming(_turn_name(path), path):
                target = _target(path, owners.get(path, set()), snapshot)
                # Refuse an out-of-scope starter before stopping any writer.
                if target is not None and target.unstarted_stage:
                    _check_starter_scope(target, paths.keys())
        except WipeBlockedError as exc:
            failures.extend(exc.failures)
            continue
        if target is not None:
            targets[path] = target
    if failures:
        raise WipeBlockedError(failures)
    return targets


def _turn_name(path: Path) -> str:
    for filename in ("agent_meta.json", "done.json"):
        name = (read_json_object(path / filename) or {}).get("name")
        if isinstance(name, str) and name:
            return name
    return path.name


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


def check_monitor_custody(targets: dict[Path, MonitorTarget], plan: WipePlan) -> None:
    """Refuse monitors that somebody else took over, before anybody is stopped."""
    failures: list[WipeFailure] = []
    for target in targets.values():
        try:
            with blaming(target.name, target.path):
                _check_custody(target, plan)
        except WipeBlockedError as exc:
            failures.extend(exc.failures)
    if failures:
        raise WipeBlockedError(failures)


def _verify(target: MonitorTarget, plan: WipePlan) -> None:
    """Verify exit and custody."""
    from sase.monitor.models import TERMINAL_MONITOR_STATES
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
    _check_custody(target, plan)


def _check_custody(target: MonitorTarget, plan: WipePlan) -> None:
    """Refuse a hijacked monitor, and one whose follow-up agent would stay."""
    from sase.monitor.hijack_settlement import monitor_hijack_pending
    from sase.monitor_state import MONITOR_HANDOFF_FOLLOWUP_OUTCOMES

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


def stop_monitors(
    targets: dict[Path, MonitorTarget],
    plan: WipePlan,
) -> list[dict[str, object]]:
    observations = []
    for path, target in targets.items():
        live = target.alive()
        try:
            if target.unstarted_stage:
                if live:
                    raise ValueError(
                        f"staged monitor is alive ({_stage_agents(target)})"
                    )
                observations.append(target.observation(False))
                continue
            current = _stop(target)
            _verify(current, plan)
            targets[path] = current
            observations.append(current.observation(live))
        except Exception as exc:  # noqa: BLE001 - fail the entire barrier
            observations.append(
                target.observation(live, str(exc) or type(exc).__name__)
            )
    return observations


def _check_starter_scope(target: MonitorTarget, paths: Set[Path]) -> Path | None:
    starter = target.starter_dir
    if starter is None or not starter.exists():
        return None
    if starter not in paths:
        raise ValueError(
            f"monitor {target.monitor_id} starter is outside the wipe plan "
            f"({_stage_agents(target)})"
        )
    return starter


def _check_stage_owner(target: MonitorTarget, starter: Path | None) -> None:
    """Revalidate the member and the starter's handoff under the adoption and lane locks."""
    from sase.agent.staged_handoff import StagedHandoffError, read_staged_handoff
    from sase.procs.store import get_proc

    from ._common import is_process_alive

    changed = (
        f"monitor {target.monitor_id} owner changed during forced reuse "
        f"({_stage_agents(target)})"
    )
    if starter is not None and not (starter / "done.json").exists():
        meta = read_json_object(starter / "agent_meta.json") or {}
        if is_process_alive(meta, starter):
            raise ValueError(
                f"monitor starter is still alive ({_stage_agents(target)})"
            )
    if get_proc(target.monitor_id) is not None:
        raise ValueError(changed)
    try:
        current = _fresh(target)
        handoff = read_staged_handoff(str(starter)) if starter else None
    except (ValueError, StagedHandoffError) as exc:
        raise ValueError(changed) from exc
    staged_id = target.meta.get("monitor_staged_id")
    if (
        not current.unstarted_stage
        or current.starter_dir != target.starter_dir
        or current.meta.get("monitor_staged_id") != staged_id
        or (starter is None and target.starter_dir and target.starter_dir.exists())
    ):
        raise ValueError(changed)
    if handoff is not None and (
        handoff["kind"] != "monitor"
        or handoff["payload"].get("monitor_id") != target.monitor_id
        or handoff["staged_id"] != staged_id
    ):
        raise ValueError(changed)


def discard_unstarted_stages(
    targets: dict[Path, MonitorTarget], plan: WipePlan
) -> None:
    """Discard only after stopping the starters and before locking the batch lanes."""
    stages = [target for target in targets.values() if target.unstarted_stage]
    if not stages:
        return
    paths = {path.resolve() for path in plan.artifact_dirs}
    for target in stages:
        with blaming(target.name, target.path):
            targets[target.path] = _discard_stage(target, paths)


def _discard_stage(target: MonitorTarget, paths: Set[Path]) -> MonitorTarget:
    from sase.agent.staged_handoff import acquire_adoption_lock
    from sase.monitor.start_stage_cleanup import cleanup_staged_monitor

    starter = _check_starter_scope(target, paths)
    # Adoption always locks the handoff before the monitor lane.
    lock = (
        acquire_adoption_lock(starter, blocking=False) if starter else nullcontext(True)
    )
    with lock as acquired:
        if not acquired:
            raise ValueError(
                f"staged adoption of monitor {target.monitor_id} is in progress "
                f"({_stage_agents(target)})"
            )
        with lock_monitor_lanes({target.path: target}):
            _check_stage_owner(target, starter)
            cleanup_staged_monitor(
                str(target.path),
                held=False,
                starter_artifacts_dir=str(target.starter_dir)
                if target.starter_dir
                else None,
                handoff_lock_held=True,
            )
            current = _fresh(target)
            if (
                current.meta.get("monitor_state") != "failed"
                or not current.meta.get("monitor_settled")
                or current.done.get("monitor_state") != "failed"
            ):
                raise ValueError(
                    f"staged monitor did not settle ({_stage_agents(target)})"
                )
            return current


def verify_monitors(targets: dict[Path, MonitorTarget], plan: WipePlan) -> None:
    """Recheck all owners under their lanes."""
    discovered = discover_monitors(plan)
    changed = "monitor ownership changed during forced reuse"
    failures = [
        WipeFailure(discovered[path].name, str(path), changed)
        for path in sorted(discovered.keys() - targets.keys())
    ]
    for path, target in targets.items():
        try:
            with blaming(target.name, path):
                found = discovered.get(path)
                if found is not None and found.monitor_id != target.monitor_id:
                    raise ValueError(f"monitor at {path} changed during forced reuse")
                _verify(_fresh(target), plan)
        except WipeBlockedError as exc:
            failures.extend(exc.failures)
    if failures:
        raise WipeBlockedError(failures)
