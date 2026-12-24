"""Blocking-member queries for the wait-dependency artifact index."""

from __future__ import annotations

from pathlib import Path

from ._index_entities import WaitDependencyEntityQueries, WaitEntity
from ._index_hijack_queries import WaitDependencyHijackQueries
from ._index_inflight import inflight_masks_failure
from ._types import (
    ArtifactCandidate,
    SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES,
    WAIT_SUCCESS_OUTCOMES,
)


def member_is_pending(candidate: ArtifactCandidate) -> bool:
    """Return whether a session member may still run or change its outcome."""
    return not (
        candidate.has_done_marker
        or candidate.archived_completion is not None
        or candidate.is_resolved
    )


def _member_may_still_run(candidate: ArtifactCandidate) -> bool:
    """Return whether a member may still run or change its outcome.

    Covers running members (no done marker yet), queued members waiting on a
    runner slot, and members still parked behind their own dependency barrier.
    """
    return (
        member_is_pending(candidate)
        or candidate.is_queued
        or candidate.is_dependency_parked
    )


def _terminal_blocker_members(
    members: tuple[ArtifactCandidate, ...],
    inflight_monitor_dirs: frozenset[str] = frozenset(),
) -> tuple[ArtifactCandidate, ...]:
    """Return the failed done members that terminally block a wait.

    A failed member blocks terminally only when it is the entity's newest
    failed member (an older failure is superseded by the newer one), no
    running, queued, or waiting member is newer than it (the wait may
    still self-resolve through them), and it is not a monitor whose
    follow-up already launched and whose recorded follow-up agent is
    present as a newer member. A launched follow-up with no recorded
    agent, or whose follow-up never materialized, still blocks: the
    handoff lane is unproven.

    Failed agent turns superseded by their own launched monitor or gate
    handoff are already dropped from the effective generation by
    ``_agent_session_members_after_shell_handoffs``, so they never reach
    this function. If the newest follow-up then fails, that follow-up is
    the terminal blocker. An in-flight monitor in *inflight_monitor_dirs*
    is omitted from the failed set; ``inflight_masks_failure`` then skips
    a starter parented to that monitor without swallowing an unrelated
    older failure in the same entity.
    """
    failed = [
        member
        for member in members
        if member.has_done_marker
        and member.outcome is not None
        and member.outcome not in WAIT_SUCCESS_OUTCOMES
        and member.artifact_dir not in inflight_monitor_dirs
    ]
    if not failed:
        return ()
    newest_failed_timestamp = max(member.timestamp for member in failed)
    blockers: list[ArtifactCandidate] = []
    for member in failed:
        if member.timestamp != newest_failed_timestamp:
            continue
        if inflight_masks_failure(member, members, inflight_monitor_dirs):
            continue
        if any(
            other.timestamp > member.timestamp and _member_may_still_run(other)
            for other in members
        ):
            continue
        if (
            member.turn_member_kind == "monitor"
            and member.turn_followup_outcome in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES
            and member.turn_followup_agent is not None
            and any(
                other.timestamp > member.timestamp
                and other.name == member.turn_followup_agent
                for other in members
            )
        ):
            continue
        blockers.append(member)
    return tuple(blockers)


class WaitDependencyBlockerQueries(
    WaitDependencyHijackQueries,
    WaitDependencyEntityQueries,
):
    """Terminal and still-pending members that keep a wait unresolved."""

    def terminal_blocking_artifacts_for_session_root(
        self,
        root: ArtifactCandidate,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> tuple[ArtifactCandidate, ...] | None:
        """Return blockers for a pinned failed session root, or ``None``.

        ``None`` keeps the original pinned-root path. An empty tuple
        suppresses the alert while a monitor follow-up is still booting.
        A nonempty tuple is the indexed successor's terminal blockers.
        """
        if root.parent_timestamp:
            return None
        agent_session_name = root.agent_session_name or root.name
        if not agent_session_name:
            return None
        session_agents = self._aggregate_candidates(
            self.agent_sessions.get(agent_session_name),
            exclude_artifact_dir=exclude_artifact_dir,
            exclude_slot_queued=False,
        )
        if not session_agents:
            return None
        generation = tuple(self._agent_session_chain(session_agents, root))
        if not generation:
            return None
        launched_monitors = [
            member
            for member in generation
            if member.turn_member_kind == "monitor"
            and member.turn_followup_outcome in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES
            and member.turn_followup_agent
        ]
        extra_present_names = self._excluded_present_names(exclude_artifact_dir)
        effective_generation, handoffs_present = self._agent_session_handoff_state(
            generation,
            extra_present_names=extra_present_names,
        )
        inflight = self._inflight_monitor_dirs(
            effective_generation,
            kind="session",
            exclude_artifact_dir=exclude_artifact_dir,
            raw_generation=generation,
        )
        if not launched_monitors:
            # A readopted monitor with no follow-up owed still supersedes
            # its failed starter via the shared handoff state above. When
            # that proof drops the starter, suppress the stale pinned-root
            # alert instead of keeping the original failed-root path.
            if len(effective_generation) != len(generation):
                if inflight:
                    return ()
                return _terminal_blocker_members(effective_generation, inflight)
            return None
        if inflight:
            return ()
        names = {member.name for member in generation if member.name}
        has_successor = any(
            member.turn_followup_agent in names for member in launched_monitors
        )
        if not has_successor and not handoffs_present:
            return None
        return _terminal_blocker_members(effective_generation, inflight)

    def terminal_blocking_artifacts_for_name(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
        newer_than: str | None = None,
    ) -> tuple[ArtifactCandidate, ...]:
        entity = self._unresolved_entity_for_name(
            name, exclude_artifact_dir=exclude_artifact_dir, newer_than=newer_than
        )
        if entity is None:
            return ()
        return _terminal_blocker_members(entity.members, entity.inflight_monitor_dirs)

    def pending_blocking_members_for_name(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
        newer_than: str | None = None,
    ) -> tuple[ArtifactCandidate, ...]:
        """Return the members that may still run in the entity blocking *name*.

        Selects the same unresolved entity as
        :meth:`terminal_blocking_artifacts_for_name`, so a waiter parked in
        that entity is exactly a member the name wait still needs. Members
        of superseded generations never appear here.
        """
        entity = self._unresolved_entity_for_name(
            name, exclude_artifact_dir=exclude_artifact_dir, newer_than=newer_than
        )
        if entity is None:
            return ()
        return tuple(
            member for member in entity.members if _member_may_still_run(member)
        )

    def _unresolved_entity_for_name(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None,
        newer_than: str | None,
    ) -> WaitEntity | None:
        if name.startswith("@"):
            return None

        # Pending and expired hijacks stay parked: they are neither resolved
        # nor failed, even when no successor name was recorded.
        if self._hijack_parked_for_name(name):
            return None
        followed = self._follow_hijack_successor(name)
        if followed is None:
            return None
        name = followed

        entities = [
            entity
            for entity in (
                self._clan_entity(name, exclude_artifact_dir=exclude_artifact_dir),
                self._agent_session_entity(
                    name, exclude_artifact_dir=exclude_artifact_dir
                ),
                self._workflow_entity(name, exclude_artifact_dir=exclude_artifact_dir),
                self._named_entity(name),
            )
            if entity is not None
        ]
        if not entities:
            return None
        latest = max(entities, key=lambda entity: entity.timestamp)
        if newer_than is not None and latest.timestamp <= newer_than:
            return None
        if latest.is_resolved and latest.is_done:
            return None
        return latest

    def terminal_blocking_artifacts_for_hood(
        self,
        hood: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
        launched_at_or_before: str | None = None,
    ) -> tuple[ArtifactCandidate, ...]:
        entity = self._hood_entity(
            hood,
            launched_at_or_before=launched_at_or_before,
            exclude_artifact_dir=exclude_artifact_dir,
        )
        if entity is None or (entity.is_resolved and entity.is_done):
            return ()
        return _terminal_blocker_members(entity.members, entity.inflight_monitor_dirs)

    def pending_blocking_members_for_hood(
        self,
        hood: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
        launched_at_or_before: str | None = None,
    ) -> tuple[ArtifactCandidate, ...]:
        """Return the hood members that may still run while the hood blocks."""
        entity = self._hood_entity(
            hood,
            launched_at_or_before=launched_at_or_before,
            exclude_artifact_dir=exclude_artifact_dir,
        )
        if entity is None or (entity.is_resolved and entity.is_done):
            return ()
        return tuple(
            member for member in entity.members if _member_may_still_run(member)
        )
