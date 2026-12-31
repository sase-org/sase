"""Wipe-plan execution for the agent-name wipe pipeline."""

from __future__ import annotations

import shutil
import time
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._wipe_held_work import HeldWork
    from ._wipe_dismissals import DismissedIdentity
    from ._wipe_monitors import MonitorTarget
    from ._wipe_plan import WipePlan

from sase.agent.names._common import is_process_alive
from sase.agent.names._registry import rebuild_name_registry
from sase.agent.names._wipe_attempt import (
    WipeAttempt,
    WipeBlockedError,
    WipeFailure,
    WipeTargetChangedError,
    current_wipe_attempt,
)
from sase.agent.names._wipe_payload import (
    project_dir_from_artifact,
    read_json_object,
)
from sase.agent.user_kill import request_user_kill
from sase.core.agent_artifact_index_lifecycle import (
    delete_agent_artifact_index_artifacts,
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot
from sase.core.force_reuse_stop_barrier import decide_force_reuse_stop_barrier

_FORCE_REUSE_STOP_GRACE_SECONDS = 1.0
_FORCE_REUSE_SIGKILL_CONFIRM_SECONDS = 0.25
_FORCE_REUSE_STOP_POLL_INTERVAL_SECONDS = 0.05


@dataclass(frozen=True)
class _WipeExecution:
    artifact_dirs_removed: set[Path]
    bundle_paths_removed: set[Path]
    registry_names_removed: set[str]
    dismissed_index_entries_removed: int
    notifications_dismissed: int
    killed_processes: int
    errors: tuple[str, ...]
    failures: tuple[WipeFailure, ...] = ()
    """The agents behind *errors*, unless something else went wrong."""

    registry_names_reassigned: frozenset[str] = frozenset()
    """The names that a new agent took in the meantime."""


@dataclass(frozen=True)
class _LiveArtifactTarget:
    path: Path
    name: str
    pid: int
    meta: dict[str, object]


def execute_wipe_plan(plan: WipePlan) -> _WipeExecution:
    """Stop every agent in *plan*, save its work, and remove it.

    Nothing is removed unless all of them are proven to be clear.
    """
    from ._wipe_held_work import HeldWork
    from ._wipe_monitors import (
        check_monitor_custody,
        discard_unstarted_stages,
        discover_monitors,
        lock_monitor_lanes,
        verify_monitors,
    )

    killed: list[str] = []
    with current_wipe_attempt() as attempt, ExitStack() as locks:
        try:
            monitors = discover_monitors(plan)
            check_monitor_custody(monitors, plan)
            work = HeldWork(plan, monitors, attempt)
            locks.enter_context(work.locked())
            work.check()
            observations: list[dict[str, object]] = []
            for paths in _stop_groups(plan, attempt):
                if attempt.before_stop is not None and not attempt.removal_started:
                    attempt.before_stop(paths)
                _stop_and_save(paths, plan, monitors, work, killed, observations)
            _require_verified_stops(observations)
            discard_unstarted_stages(monitors, plan)
            locks.enter_context(lock_monitor_lanes(monitors))
            verify_monitors(monitors, plan)
            work.release()
        except WipeBlockedError as exc:
            return _blocked(killed, tuple(map(str, exc.failures)), exc.failures)
        except WipeTargetChangedError as exc:
            attempt.changed = str(exc)
            return _blocked(killed, (str(exc),))
        except Exception as exc:  # noqa: BLE001 - ownership must be proven before reuse
            return _blocked(killed, (f"forced reuse cleanup failed: {exc}",))
        finally:
            attempt.stopped.extend(killed)
        attempt.removal_started = True
        return _remove_verified_batch(plan, len(killed), monitors)


def _blocked(
    killed: list[str],
    errors: tuple[str, ...],
    failures: tuple[WipeFailure, ...] = (),
) -> _WipeExecution:
    return _WipeExecution(set(), set(), set(), 0, 0, len(killed), errors, failures)


def _stop_groups(plan: WipePlan, attempt: WipeAttempt) -> list[set[Path]]:
    """Split the plan into the groups that are stopped one after the other."""
    groups: dict[int, set[Path]] = {}
    for path in plan.artifact_dirs:
        groups.setdefault(attempt.stop_ranks.get(path, -1), set()).add(path)
    return [groups[rank] for rank in sorted(groups)]


def _stop_and_save(
    paths: set[Path],
    plan: WipePlan,
    monitors: dict[Path, MonitorTarget],
    work: HeldWork,
    killed: list[str],
    observations: list[dict[str, object]],
) -> None:
    """Stop the agents in *paths* and save their work, monitors first.

    A monitor that cannot be cleared leaves the others in *paths* alone.
    """
    from ._wipe_monitors import stop_monitors

    in_group = {path: monitors[path] for path in sorted(paths & monitors.keys())}
    stopped = stop_monitors(in_group, plan)
    monitors.update(in_group)
    _add_stops(stopped, killed, observations)
    work.save(in_group.keys())
    ordinary = paths - monitors.keys()
    targets = tuple(
        target
        for path in sorted(ordinary)
        if (target := _live_artifact_target(path)) is not None
    )
    if targets:
        _add_stops(_stop_live_artifact_targets(targets), killed, observations)
    work.save(ordinary)


def _add_stops(
    stopped: Sequence[dict[str, object]],
    killed: list[str],
    observations: list[dict[str, object]],
) -> None:
    observations.extend(stopped)
    killed.extend(
        str(row["name"])
        for row in stopped
        if row.get("was_live") is True and row.get("alive_after_stop") is False
    )
    _require_verified_stops(stopped)


def _remove_verified_batch(
    plan: WipePlan, killed: int, monitors: dict[Path, MonitorTarget]
) -> _WipeExecution:
    # Only a wipe needs these, so the TUI does not load them at startup.
    from ._registry_release import NameRelease, has_new_owner, remaining_owner
    from ._wipe_dismissals import hidden_bundle_identities, sync_wiped_dismissals

    errors: list[str] = []
    for path in sorted(plan.artifact_dirs - monitors.keys()):
        _release_artifact_workspace(path)
    removed_artifacts = _remove_artifact_dirs(plan.artifact_dirs, errors)
    delete_agent_artifact_index_artifacts(removed_artifacts)
    bundle_identities = hidden_bundle_identities(plan.suffixes)
    removed_bundles = _remove_bundle_paths(plan.bundle_paths, plan.suffixes, errors)
    dismissed_removed = _remove_dismissed_index_entries(plan.suffixes, errors)
    sync_wiped_dismissals(plan, dismissed_removed, bundle_identities)
    notifications = _dismiss_related_notifications(plan, errors)

    # A rebuild carries planned reservations over from the previous registry,
    # including boot-failed launches that never claimed a name. It drops the
    # ones of the wiped owners in the same write. Remaining artifacts and new
    # launches still keep their names.
    released: set[str] = set()
    reassigned: set[str] = set()
    try:
        entries = rebuild_name_registry(
            release=NameRelease(
                names=frozenset(plan.names),
                artifact_dirs=frozenset(
                    path for path in plan.artifact_dirs if not path.exists()
                ),
                expected_owners=plan.expected_owners,
            )
        )["entries"]
        identity = AgentIdentitySnapshot.current()
        known_dirs = plan.known_dirs | plan.artifact_dirs
        for name in plan.names:
            owner = remaining_owner(name, entries, identity)
            if owner is None:
                released.add(name)
            elif has_new_owner(owner, known_dirs):
                reassigned.add(name)
    except Exception as exc:  # noqa: BLE001 - nothing is proven to be free
        errors.append(f"registry rebuild failed: {exc}")

    return _WipeExecution(
        artifact_dirs_removed=removed_artifacts,
        bundle_paths_removed=removed_bundles,
        registry_names_removed=released,
        dismissed_index_entries_removed=len(dismissed_removed or ()),
        notifications_dismissed=notifications,
        killed_processes=killed,
        errors=tuple(errors),
        registry_names_reassigned=frozenset(reassigned),
    )


def _require_verified_stops(observations: Sequence[dict[str, object]]) -> None:
    """Raise unless the core confirms that every agent has stopped."""
    if not observations:
        return
    try:
        decision = decide_force_reuse_stop_barrier(observations)
    except Exception as exc:  # noqa: BLE001 - fail closed on stale bindings
        raise RuntimeError(
            f"could not verify process stops through sase_core_rs: {exc}"
        ) from exc
    failed = {
        str(row["artifacts_dir"]): row
        for row in observations
        if row["stop_status"] == "error"
    }
    if decision.get("proceed") is True and not failed:
        return
    by_dir = {str(row["artifacts_dir"]): row for row in observations}
    unresolved = decision.get("unresolved")
    for item in unresolved if isinstance(unresolved, list) else []:
        directory = str(item.get("artifacts_dir")) if isinstance(item, dict) else ""
        if directory in by_dir:
            failed.setdefault(directory, {**by_dir[directory], **item})
    if not failed:
        raise RuntimeError("the core did not verify every process stop")
    raise WipeBlockedError(
        [
            WipeFailure(str(row["name"]), directory, _stop_failure_reason(row))
            for directory, row in sorted(failed.items())
        ]
    )


def _stop_failure_reason(row: dict[str, object]) -> str:
    """Say why one agent does not count as stopped."""
    status, detail = row.get("stop_status"), row.get("detail")
    if row.get("alive_after_stop") is True:
        reason = f"it is still live after stop attempt ({status})"
        return f"{reason}: {detail}" if detail else reason
    return str(detail or f"its stop could not be verified ({status})")


def _live_artifact_target(path: Path) -> _LiveArtifactTarget | None:
    if (path / "done.json").exists():
        return None
    meta = read_json_object(path / "agent_meta.json") or {}
    if not is_process_alive(meta, path):
        return None
    pid = meta.get("pid")
    if not isinstance(pid, int):
        return None
    raw_name = meta.get("name") or meta.get("workflow_name") or path.name
    name = raw_name if isinstance(raw_name, str) and raw_name else path.name
    return _LiveArtifactTarget(path=path, name=name, pid=pid, meta=meta)


def _stop_live_artifact_targets(
    targets: tuple[_LiveArtifactTarget, ...],
) -> tuple[dict[str, object], ...]:
    deadline = time.monotonic() + _FORCE_REUSE_STOP_GRACE_SECONDS
    initial_results: dict[Path, tuple[str, str | None]] = {}
    for target in targets:
        initial_results[target.path] = _request_target_stop(target, wait=False)

    while time.monotonic() < deadline and any(
        _target_still_alive(target) for target in targets
    ):
        time.sleep(_FORCE_REUSE_STOP_POLL_INTERVAL_SECONDS)

    observations: list[dict[str, object]] = []
    for target in targets:
        status, detail = initial_results[target.path]
        alive = _target_still_alive(target)
        if alive and status not in {"permission_denied", "identity_mismatch", "error"}:
            status, detail = _request_target_stop(target, wait=True, grace_seconds=0.0)
            alive = _wait_until_target_state(
                target,
                alive=False,
                timeout_seconds=_FORCE_REUSE_SIGKILL_CONFIRM_SECONDS,
            )
        observations.append(
            {
                "name": target.name,
                "artifacts_dir": str(target.path),
                "pid": target.pid,
                "was_live": True,
                "stop_status": status,
                "alive_after_stop": alive,
                "detail": detail,
            }
        )
    return tuple(observations)


def _request_target_stop(
    target: _LiveArtifactTarget,
    *,
    wait: bool,
    grace_seconds: float | None = None,
) -> tuple[str, str | None]:
    try:
        result = request_user_kill(
            target.pid,
            artifacts_dir=target.path,
            source="force_reuse_cleanup",
            reason=f"forced reuse cleanup for {target.name}",
            wait=wait,
            grace_seconds=(
                _FORCE_REUSE_STOP_GRACE_SECONDS
                if grace_seconds is None
                else grace_seconds
            ),
            poll_interval=_FORCE_REUSE_STOP_POLL_INTERVAL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - reported through the barrier
        return "error", str(exc)
    return result.status, result.error


def _wait_until_target_state(
    target: _LiveArtifactTarget,
    *,
    alive: bool,
    timeout_seconds: float,
) -> bool:
    deadline = time.monotonic() + max(timeout_seconds, 0.0)
    observed = _target_still_alive(target)
    while observed is not alive and time.monotonic() < deadline:
        time.sleep(_FORCE_REUSE_STOP_POLL_INTERVAL_SECONDS)
        observed = _target_still_alive(target)
    return observed


def _target_still_alive(target: _LiveArtifactTarget) -> bool:
    meta = read_json_object(target.path / "agent_meta.json") or target.meta
    return is_process_alive(meta, target.path)


def _release_artifact_workspace(path: Path) -> None:
    """Drop the running marker and placeholder claims of a turn that goes away."""
    running_json = path / "running.json"
    if running_json.exists():
        try:
            running_json.unlink()
        except OSError:
            pass
        else:
            try:
                update_agent_artifact_index_for_marker_mutation(path)
            except Exception:
                pass

    project_dir = project_dir_from_artifact(path)
    if project_dir is None or project_dir.name == "home":
        return
    from sase.ace.patch.project_spec_path import preferred_project_spec_path

    project_file = Path(preferred_project_spec_path(str(project_dir), project_dir.name))
    if not project_file.exists():
        return

    try:
        from sase.running_field import get_claimed_workspaces, release_workspace

        for claim in get_claimed_workspaces(str(project_file)):
            # Only placeholders are left. Whoever has a numbered workspace now
            # is a new occupant, because the saved ones were released before.
            if claim.artifacts_timestamp != path.name or claim.workspace_num > 0:
                continue
            release_workspace(
                str(project_file),
                claim.workspace_num,
                claim.workflow,
                claim.cl_name,
                expected_pid=claim.pid,
                artifacts_timestamp=claim.artifacts_timestamp,
            )
    except Exception:
        pass


def _remove_artifact_dirs(paths: set[Path], errors: list[str]) -> set[Path]:
    removed: set[Path] = set()
    for path in sorted(paths):
        if not path.exists():
            continue
        try:
            from sase.core.agent_clan_record import (
                capture_clan_record_from_artifacts,
            )

            capture_clan_record_from_artifacts(path)
        except Exception:  # noqa: BLE001 - capture never blocks a wipe.
            pass
        try:
            shutil.rmtree(path)
            removed.add(path)
        except FileNotFoundError:
            # A concurrent cleanup proc (or a second forced-reuse pass) may
            # have already removed this directory between the exists()
            # check above and rmtree(); that race is a success, not a
            # failure, matching the already-missing-bundle case below.
            continue
        except OSError as exc:
            errors.append(f"failed removing artifact dir {path}: {exc}")
    return removed


def _remove_bundle_paths(
    paths: set[Path], suffixes: set[str], errors: list[str]
) -> set[Path]:
    removed: set[Path] = set()
    for path in sorted(paths):
        try:
            path.unlink()
            removed.add(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"failed removing dismissed bundle {path}: {exc}")

    try:
        from sase.ace import dismissed_agents
        from sase.ace.dismissed_bundle_index import delete_bundle_summaries_for_suffixes

        delete_bundle_summaries_for_suffixes(
            dismissed_agents.dismissed_bundles_dir(), suffixes
        )
    except Exception:
        pass
    return removed


def _remove_dismissed_index_entries(
    suffixes: set[str], errors: list[str]
) -> set[DismissedIdentity] | None:
    """Return the dismissals taken out, or ``None`` if that cannot be told."""
    if not suffixes:
        return set()
    from sase.ace.dismissed_agents import (
        dismissed_agents_file_signature,
        read_dismissed_agents,
        remove_dismissed_agents,
    )

    if dismissed_agents_file_signature() is None:
        return set()
    try:
        doomed = {
            identity
            for identity in read_dismissed_agents()
            if identity[2] is not None and identity[2] in suffixes
        }
    except (OSError, ValueError):
        return None
    if not doomed:
        return set()
    try:
        # Merge-remove only the wiped identities so a concurrent TUI or runner
        # dismissal is not overwritten by a stale full-file rewrite.
        return doomed - remove_dismissed_agents(doomed)
    except OSError as exc:
        errors.append(f"failed writing dismissed index: {exc}")
        return None


def _dismiss_related_notifications(plan: WipePlan, errors: list[str]) -> int:
    try:
        from sase.notifications import load_notifications, mark_many_dismissed

        notifications = load_notifications(include_dismissed=True)
        ids: list[str] = []
        for notification in notifications:
            if notification.dismissed:
                continue
            data = notification.action_data or {}
            if (
                data.get("raw_suffix") in plan.suffixes
                or data.get("agent_name") in plan.names
                or data.get("name") in plan.names
            ):
                ids.append(notification.id)
        return mark_many_dismissed(ids)
    except Exception as exc:
        errors.append(f"failed dismissing notifications: {exc}")
        return 0
