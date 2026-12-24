"""Terminal-blocker detection for wait_checks.

Notification rows live in :mod:`sase.scripts._chop_wait_checks_epic_follow`
and :mod:`sase.scripts._chop_wait_checks_stranded_notice`; their public names
are re-exported here.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.auto_restart.forward import recovery_in_flight
from sase.core.wait_dependency_resolution import WaitDependencyIndex
from sase.core.wait_dependency_resolution._artifact_state import artifact_dir_key
from sase.core.wait_dependency_resolution._types import ArtifactCandidate
from sase.scripts._chop_wait_checks_common import TerminalBlocker
from sase.scripts._chop_wait_checks_epic_follow import (
    epic_follow_blocked_dedup_key,
    epic_follow_land_failed_dedup_key,
    epic_follow_launching_dedup_key,
    reconcile_epic_follow_notifications,
    upsert_epic_follow_blocked_notification,
    upsert_epic_follow_land_failed_notification,
    upsert_epic_follow_launching_notification,
    waiter_display_name,
)
from sase.scripts._chop_wait_checks_stranded_notice import (
    outstanding_stranded_bead_wait_targets,
    reconcile_stranded_bead_wait_notifications,
    stranded_bead_wait_dedup_key,
    upsert_stranded_bead_wait_notification,
)


def terminal_blockers(
    dependency_index: WaitDependencyIndex,
    waiting_for: list[object],
    wait_for_artifacts: list[object],
    wait_for_hoods: list[object],
    blocked_on: tuple[str, ...],
    *,
    self_artifact_dir: Path,
) -> tuple[TerminalBlocker, ...]:
    blocked_labels = frozenset(blocked_on)
    blockers: list[TerminalBlocker] = []
    identity_names: set[str] = set()

    for dependency in wait_for_artifacts:
        if not isinstance(dependency, Mapping):
            continue
        name = dependency.get("name")
        if isinstance(name, str) and name:
            identity_names.add(name)
        label = _dependency_label(dependency)
        if label not in blocked_labels:
            continue
        candidate = _artifact_candidate_for_identity(dependency_index, dependency)
        if candidate is not None and _identity_terminal_blocker(candidate):
            if recovery_in_flight(candidate.artifact_dir):
                continue
            if dependency.get("target") != "turn" and not candidate.parent_timestamp:
                root_blockers = (
                    dependency_index.terminal_blocking_artifacts_for_session_root(
                        candidate,
                        exclude_artifact_dir=self_artifact_dir,
                    )
                )
                if root_blockers is not None:
                    for blocker in root_blockers:
                        if recovery_in_flight(blocker.artifact_dir):
                            continue
                        assert blocker.outcome is not None
                        blockers.append(
                            TerminalBlocker(
                                dependency=label,
                                artifact_dir=blocker.artifact_dir,
                                outcome=blocker.outcome,
                                blocker_name=blocker.name or None,
                            )
                        )
                    continue
            outcome = candidate.outcome
            assert outcome is not None
            blockers.append(
                TerminalBlocker(
                    dependency=label,
                    artifact_dir=candidate.artifact_dir,
                    outcome=outcome,
                    blocker_name=candidate.name or None,
                )
            )

    waiter_launch_cutoff = self_artifact_dir.name
    for hood in wait_for_hoods:
        if not isinstance(hood, str):
            continue
        label = f"hood={hood}"
        if label not in blocked_labels:
            continue
        for candidate in dependency_index.terminal_blocking_artifacts_for_hood(
            hood,
            exclude_artifact_dir=self_artifact_dir,
            launched_at_or_before=waiter_launch_cutoff,
        ):
            if recovery_in_flight(candidate.artifact_dir):
                continue
            assert candidate.outcome is not None
            blockers.append(
                TerminalBlocker(
                    dependency=label,
                    artifact_dir=candidate.artifact_dir,
                    outcome=candidate.outcome,
                    blocker_name=candidate.name or None,
                )
            )

    for name in waiting_for:
        if not isinstance(name, str) or name in identity_names:
            continue
        if name not in blocked_labels:
            continue
        for candidate in dependency_index.terminal_blocking_artifacts_for_name(
            name,
            exclude_artifact_dir=self_artifact_dir,
            newer_than=waiter_launch_cutoff if name.startswith("@") else None,
        ):
            if recovery_in_flight(candidate.artifact_dir):
                continue
            assert candidate.outcome is not None
            blockers.append(
                TerminalBlocker(
                    dependency=name,
                    artifact_dir=candidate.artifact_dir,
                    outcome=candidate.outcome,
                    blocker_name=candidate.name or None,
                )
            )

    return tuple(blockers)


def pending_upstream_dirs(
    dependency_index: WaitDependencyIndex,
    waiting_for: list[object],
    wait_for_artifacts: list[object],
    wait_for_hoods: list[object],
    blocked_on: tuple[str, ...],
    *,
    self_artifact_dir: Path,
) -> frozenset[str]:
    """Return keys of not-yet-finished members that block this waiter.

    Mirrors :func:`terminal_blockers` label for label, but returns the
    members that may still run instead of failed ones. A live waiter among
    them blocks this waiter for as long as it stays parked, which is how a
    waiter inherits its upstream waiter's root terminal blocker.
    """
    blocked_labels = frozenset(blocked_on)
    keys: set[str] = set()
    identity_names: set[str] = set()

    for dependency in wait_for_artifacts:
        if not isinstance(dependency, Mapping):
            continue
        name = dependency.get("name")
        if isinstance(name, str) and name:
            identity_names.add(name)
        if _dependency_label(dependency) not in blocked_labels:
            continue
        candidate = _artifact_candidate_for_identity(dependency_index, dependency)
        if candidate is not None and not candidate.has_done_marker:
            keys.add(artifact_dir_key(candidate.artifact_dir))

    waiter_launch_cutoff = self_artifact_dir.name
    for hood in wait_for_hoods:
        if not isinstance(hood, str) or f"hood={hood}" not in blocked_labels:
            continue
        for candidate in dependency_index.pending_blocking_members_for_hood(
            hood,
            exclude_artifact_dir=self_artifact_dir,
            launched_at_or_before=waiter_launch_cutoff,
        ):
            keys.add(artifact_dir_key(candidate.artifact_dir))

    for name in waiting_for:
        if not isinstance(name, str) or name in identity_names:
            continue
        if name not in blocked_labels:
            continue
        for candidate in dependency_index.pending_blocking_members_for_name(
            name,
            exclude_artifact_dir=self_artifact_dir,
            newer_than=waiter_launch_cutoff if name.startswith("@") else None,
        ):
            keys.add(artifact_dir_key(candidate.artifact_dir))

    keys.discard(artifact_dir_key(str(self_artifact_dir)))
    return frozenset(keys)


def _artifact_candidate_for_identity(
    dependency_index: WaitDependencyIndex,
    dependency: Mapping[str, Any],
) -> ArtifactCandidate | None:
    artifact_dir = dependency.get("artifact_dir")
    if isinstance(artifact_dir, str) and artifact_dir:
        candidate = dependency_index.artifacts_by_dir.get(artifact_dir)
        if candidate is not None:
            return candidate

    project_name = dependency.get("project_name")
    timestamp = dependency.get("timestamp")
    if isinstance(project_name, str) and isinstance(timestamp, str):
        return dependency_index.artifacts.get((project_name, timestamp))
    return None


def _identity_terminal_blocker(candidate: ArtifactCandidate) -> bool:
    return (
        candidate.has_done_marker
        and candidate.outcome is not None
        and not candidate.is_identity_success
    )


def _dependency_label(dependency: Mapping[str, Any]) -> str:
    artifact_dir = dependency.get("artifact_dir")
    if isinstance(artifact_dir, str) and artifact_dir:
        return artifact_dir
    project_name = dependency.get("project_name")
    timestamp = dependency.get("timestamp")
    if (
        isinstance(project_name, str)
        and project_name
        and isinstance(timestamp, str)
        and timestamp
    ):
        return f"{project_name}:{timestamp}"
    name = dependency.get("name")
    if isinstance(name, str) and name:
        return name
    return "<artifact dependency>"


__all__ = [
    "epic_follow_blocked_dedup_key",
    "epic_follow_land_failed_dedup_key",
    "epic_follow_launching_dedup_key",
    "outstanding_stranded_bead_wait_targets",
    "reconcile_epic_follow_notifications",
    "reconcile_stranded_bead_wait_notifications",
    "stranded_bead_wait_dedup_key",
    "pending_upstream_dirs",
    "terminal_blockers",
    "upsert_epic_follow_blocked_notification",
    "upsert_epic_follow_land_failed_notification",
    "upsert_epic_follow_launching_notification",
    "upsert_stranded_bead_wait_notification",
    "waiter_display_name",
]
