"""Wipe-plan execution for the agent-name wipe pipeline."""

from __future__ import annotations

import shutil
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._wipe_monitors import MonitorTarget

from sase.agent.names._common import is_process_alive
from sase.agent.names._registry import delete_registered_name, rebuild_name_registry
from sase.agent.names._wipe_payload import read_json_object
from sase.agent.names._wipe_plan import WipePlan
from sase.agent.user_kill import request_user_kill
from sase.core.agent_artifact_index_lifecycle import (
    delete_agent_artifact_index_artifacts,
    sync_dismissed_agent_artifact_index,
    update_agent_artifact_index_for_marker_mutation,
)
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


@dataclass(frozen=True)
class _LiveArtifactTarget:
    path: Path
    name: str
    pid: int
    meta: dict[str, object]


def execute_wipe_plan(plan: WipePlan) -> _WipeExecution:
    from ._wipe_monitors import (
        discard_unstarted_stages,
        discover_monitors,
        lock_monitor_lanes,
        verify_monitors,
    )

    killed = 0
    with ExitStack() as locks:
        try:
            monitors = discover_monitors(plan)
            killed, errors = _terminate_live_artifacts(plan, monitors)
            if errors:
                return _blocked(killed, errors)
            discard_unstarted_stages(monitors, plan)
            locks.enter_context(lock_monitor_lanes(monitors))
            verify_monitors(monitors, plan)
        except Exception as exc:  # noqa: BLE001 - ownership must be proven before reuse
            return _blocked(killed, (f"forced reuse cleanup failed: {exc}",))
        return _remove_verified_batch(plan, killed, monitors)


def _blocked(killed: int, errors: tuple[str, ...]) -> _WipeExecution:
    return _WipeExecution(set(), set(), set(), 0, 0, killed, errors)


def _remove_verified_batch(
    plan: WipePlan, killed: int, monitors: dict[Path, MonitorTarget]
) -> _WipeExecution:
    errors: list[str] = []
    for path in sorted(plan.artifact_dirs - monitors.keys()):
        _release_artifact_workspace(path)
    removed_artifacts = _remove_artifact_dirs(plan.artifact_dirs, errors)
    delete_agent_artifact_index_artifacts(removed_artifacts)
    removed_bundles = _remove_bundle_paths(plan.bundle_paths, plan.suffixes, errors)
    dismissed_removed = _remove_dismissed_index_entries(plan.suffixes, errors)
    if plan.bundle_paths or dismissed_removed:
        try:
            sync_dismissed_agent_artifact_index(force=True)
        except Exception:
            pass
    notifications = _dismiss_related_notifications(plan, errors)

    # Rebuild copies leftover planned reservations from the previous
    # registry, including boot-failed launches that never claimed a name.
    # Drop those reservations before rebuild so wipe actually frees the
    # owner; remaining artifacts can still re-derive the name.
    for name in sorted(plan.names):
        try:
            delete_registered_name(name)
        except Exception as exc:  # noqa: BLE001 - best-effort per name
            errors.append(f"registry reservation release failed for {name}: {exc}")

    registry_names_removed = set(plan.names)
    try:
        registry = rebuild_name_registry()
        entries = registry.get("entries")
        if isinstance(entries, dict):
            remaining = set(entries)
            registry_names_removed = {
                name for name in plan.names if name not in remaining
            }
    except Exception as exc:  # pragma: no cover - defensive best effort
        errors.append(f"registry rebuild failed: {exc}")

    return _WipeExecution(
        artifact_dirs_removed=removed_artifacts,
        bundle_paths_removed=removed_bundles,
        registry_names_removed=registry_names_removed,
        dismissed_index_entries_removed=dismissed_removed,
        notifications_dismissed=notifications,
        killed_processes=killed,
        errors=tuple(errors),
    )


def _terminate_live_artifacts(
    plan: WipePlan, monitors: dict[Path, MonitorTarget]
) -> tuple[int, tuple[str, ...]]:
    from ._wipe_monitors import stop_monitors

    observations = stop_monitors(monitors, plan)
    if not any(row["stop_status"] == "error" for row in observations):
        targets = tuple(
            target
            for path in sorted(plan.artifact_dirs)
            if path not in monitors
            if (target := _live_artifact_target(path)) is not None
        )
        if targets:
            observations.extend(_stop_live_artifact_targets(targets))
    if not observations:
        return 0, ()
    killed = sum(
        1
        for observation in observations
        if observation.get("was_live") is True
        and observation.get("alive_after_stop") is False
    )
    try:
        decision = decide_force_reuse_stop_barrier(observations)
    except Exception as exc:  # noqa: BLE001 - fail closed on stale bindings
        return killed, (
            "forced reuse cleanup could not verify process stops through "
            f"sase_core_rs: {exc}",
        )
    if decision.get("proceed") is True and not any(
        row["stop_status"] == "error" for row in observations
    ):
        return killed, ()
    raw_errors = decision.get("errors")
    if isinstance(raw_errors, list):
        errors = tuple(str(error) for error in raw_errors if str(error))
    else:
        errors = ()
    if errors:
        return killed, errors
    return killed, ("forced reuse cleanup did not verify every process stop",)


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

    project_dir = _project_dir_from_artifact(path)
    if project_dir is None or project_dir.name == "home":
        return
    from sase.ace.patch.project_spec_path import preferred_project_spec_path

    project_file = Path(preferred_project_spec_path(str(project_dir), project_dir.name))
    if not project_file.exists():
        return

    try:
        from sase.monitor.claims import MONITOR_WORKSPACE_CLAIM_WORKFLOW
        from sase.running_field import get_claimed_workspaces, release_workspace

        for claim in get_claimed_workspaces(str(project_file)):
            if claim.artifacts_timestamp != path.name:
                continue
            if claim.workflow == MONITOR_WORKSPACE_CLAIM_WORKFLOW:
                # Only the monitor barrier can dispose of these claims.
                continue
            release_workspace(
                str(project_file),
                claim.workspace_num,
                claim.workflow,
                claim.cl_name,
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


def _remove_dismissed_index_entries(suffixes: set[str], errors: list[str]) -> int:
    if not suffixes:
        return 0
    from sase.ace.dismissed_agents import (
        dismissed_agents_file_signature,
        load_dismissed_agents,
        remove_dismissed_agents,
    )

    if dismissed_agents_file_signature() is None:
        return 0
    doomed = {
        identity
        for identity in load_dismissed_agents()
        if identity[2] is not None and identity[2] in suffixes
    }
    if not doomed:
        return 0
    try:
        # Merge-remove only the wiped identities so a concurrent TUI or runner
        # dismissal is not overwritten by a stale full-file rewrite.
        remove_dismissed_agents(doomed)
    except OSError as exc:
        errors.append(f"failed writing dismissed index: {exc}")
    return len(doomed)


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


def _project_dir_from_artifact(path: Path) -> Path | None:
    parts = path.parts
    try:
        idx = parts.index("projects")
    except ValueError:
        return None
    if idx + 1 >= len(parts):
        return None
    return Path(*parts[: idx + 2])
