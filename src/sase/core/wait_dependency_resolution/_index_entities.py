"""Aggregate entity helpers for the wait-dependency artifact index."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.core.agent_identity_facade import agent_name_in_hood

from ._artifact_state import artifact_dir_key
from ._index_inflight import InFlightKind, inflight_monitor_dirs_for_members
from ._types import (
    ArtifactCandidate,
    SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES,
    WAIT_SUCCESS_OUTCOMES,
    WaitCandidate,
)


@dataclass(frozen=True)
class WaitEntity:
    timestamp: str
    is_resolved: bool
    is_done: bool
    members: tuple[ArtifactCandidate, ...] = ()
    inflight_monitor_dirs: frozenset[str] = frozenset()


def _newest_timestamp_by_turn_kind(
    candidates: tuple[ArtifactCandidate, ...],
) -> dict[str, str]:
    newest: dict[str, str] = {}
    for candidate in candidates:
        kind = candidate.turn_member_kind
        if kind is None:
            continue
        current = newest.get(kind)
        if current is None or candidate.timestamp > current:
            newest[kind] = candidate.timestamp
    return newest


def _is_superseded_terminal_turn_member(
    candidate: ArtifactCandidate,
    *,
    newest_timestamp_by_turn_kind: dict[str, str],
) -> bool:
    """Return whether a newer same-kind shell retry supersedes *candidate*.

    A lane is sequential and only ever has one active monitor/gate at a
    time, so a newer same-kind turn member in the same generation is by
    construction a retry that recovered from *candidate*'s terminal
    failure. Excluding it here keeps a session wait from staying blocked
    forever on a start-failed turn member the lane already recovered
    from, while a turn member that is still the newest of its kind (or
    superseded only by a different kind) keeps blocking as before.
    """
    kind = candidate.turn_member_kind
    if kind is None or not candidate.has_done_marker:
        return False
    if candidate.outcome is None or candidate.outcome in WAIT_SUCCESS_OUTCOMES:
        return False
    if candidate.turn_followup_agent is not None:
        return False
    newest_timestamp = newest_timestamp_by_turn_kind.get(kind)
    return newest_timestamp is not None and newest_timestamp > candidate.timestamp


def _is_superseded_failed_handoff_turn_member(
    candidate: ArtifactCandidate,
    *,
    candidates: tuple[ArtifactCandidate, ...],
    names_in_generation: set[str],
) -> bool:
    """Return whether a failed agent turn is superseded by its own handoff.

    A failed agent turn that handed off to a monitor or gate, and whose
    recorded follow-up is present in the generation, did not end the
    session. The follow-up lane carries the session's verdict, so the
    failed turn is dropped from the effective generation. Requiring the
    monitor or gate to be parented to this turn keeps the rule from
    matching an unrelated later handoff.
    """
    if candidate.turn_member_kind is not None:
        return False
    if not candidate.has_done_marker:
        return False
    if candidate.outcome is None or candidate.outcome in WAIT_SUCCESS_OUTCOMES:
        return False
    for other in candidates:
        if other.turn_member_kind not in {"monitor", "gate"}:
            continue
        if other.parent_timestamp != candidate.timestamp:
            continue
        if other.turn_followup_outcome not in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES:
            continue
        if (
            other.turn_followup_agent is not None
            and other.turn_followup_agent in names_in_generation
        ):
            return True
    return False


def _is_superseded_hijack_predecessor(
    candidate: ArtifactCandidate,
    *,
    names_in_generation: set[str],
) -> bool:
    """Return whether a resolved hijack predecessor is superseded.

    A hijacked member with ``recovery.state == resolved`` hands its
    session verdict to ``recovery.successor`` once that successor is
    present in the generation (or excluded as the waiter itself). Pending
    or expired hijacks stay parked: they never count as superseded. A
    missing successor or a successor cycle keeps the predecessor blocking,
    matching pipe-wait handling of absent follow-ups.
    """
    if not candidate.has_done_marker:
        return False
    outcome = candidate.outcome
    if not isinstance(outcome, str) or outcome.strip().lower() != "hijacked":
        return False
    if candidate.hijack_recovery_state != "resolved":
        return False
    successor = candidate.hijack_successor
    if not successor:
        return False
    return successor in names_in_generation


class WaitDependencyEntityQueries:
    named: dict[str, WaitCandidate]
    workflows: dict[str, list[ArtifactCandidate]]
    agent_sessions: dict[str, list[ArtifactCandidate]]
    clans: dict[str, dict[str, list[ArtifactCandidate]]]
    artifacts_by_dir: dict[str, ArtifactCandidate]
    _artifacts_by_dir_key_cache: dict[str, ArtifactCandidate] | None
    _receiver_launch_cache: dict[tuple[str, str], tuple[dict[str, Any], ...]]

    def _clan_entity(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitEntity | None:
        generations = self.clans.get(name)
        if not generations:
            return None
        generation = max(generations)
        members = tuple(
            self._aggregate_candidates(
                generations[generation],
                exclude_artifact_dir=exclude_artifact_dir,
                exclude_queued=False,
            )
        )
        if not members:
            return None
        inflight = self._inflight_monitor_dirs(
            members,
            kind="clan",
            exclude_artifact_dir=exclude_artifact_dir,
            selected_clan_generation=generation,
        )
        return WaitEntity(
            timestamp=max(member.timestamp for member in members),
            is_resolved=(
                all(member.is_resolved for member in members) and not inflight
            ),
            is_done=all(member.is_done for member in members),
            members=members,
            inflight_monitor_dirs=inflight,
        )

    def _agent_session_entity(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitEntity | None:
        extra_present_names = self._excluded_present_names(exclude_artifact_dir)
        session_agents = self._aggregate_candidates(
            self.agent_sessions.get(name),
            exclude_artifact_dir=exclude_artifact_dir,
            exclude_queued=False,
        )
        if not session_agents:
            return None

        roots = [
            candidate for candidate in session_agents if not candidate.parent_timestamp
        ]
        if roots:
            root = max(roots, key=lambda candidate: candidate.timestamp)
            generation = tuple(self._agent_session_chain(session_agents, root))
            effective_generation, handoffs_present = self._agent_session_handoff_state(
                generation,
                extra_present_names=extra_present_names,
            )
            newest_timestamp = max(
                (candidate.timestamp for candidate in generation),
                default=root.timestamp,
            )
            inflight = self._inflight_monitor_dirs(
                effective_generation,
                kind="session",
                exclude_artifact_dir=exclude_artifact_dir,
                raw_generation=generation,
            )
            return WaitEntity(
                timestamp=newest_timestamp,
                is_resolved=(
                    handoffs_present
                    and all(candidate.is_resolved for candidate in effective_generation)
                    and not inflight
                ),
                is_done=any(candidate.is_done for candidate in effective_generation),
                members=effective_generation,
                inflight_monitor_dirs=inflight,
            )

        effective_session_agents, handoffs_present = self._agent_session_handoff_state(
            tuple(session_agents),
            extra_present_names=extra_present_names,
        )
        inflight = self._inflight_monitor_dirs(
            effective_session_agents,
            kind="session",
            exclude_artifact_dir=exclude_artifact_dir,
            raw_generation=tuple(session_agents),
        )
        return WaitEntity(
            timestamp=max(candidate.timestamp for candidate in session_agents),
            is_resolved=(
                handoffs_present
                and all(candidate.is_resolved for candidate in effective_session_agents)
                and not inflight
            ),
            is_done=any(candidate.is_done for candidate in effective_session_agents),
            members=effective_session_agents,
            inflight_monitor_dirs=inflight,
        )

    def _workflow_entity(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitEntity | None:
        workflow_agents = self._aggregate_candidates(
            self.workflows.get(name),
            exclude_artifact_dir=exclude_artifact_dir,
        )
        if not workflow_agents:
            return None

        roots = [
            candidate for candidate in workflow_agents if not candidate.parent_timestamp
        ]
        if not roots:
            latest = max(workflow_agents, key=lambda candidate: candidate.timestamp)
            latest_members = (latest,)
            inflight = self._inflight_monitor_dirs(
                latest_members,
                kind="workflow",
                exclude_artifact_dir=exclude_artifact_dir,
                workflow_name=name,
            )
            return WaitEntity(
                timestamp=latest.timestamp,
                is_resolved=latest.is_resolved and not inflight,
                is_done=latest.is_done,
                members=latest_members,
                inflight_monitor_dirs=inflight,
            )

        root = max(roots, key=lambda candidate: candidate.timestamp)
        generation = (
            root,
            *[
                child
                for child in workflow_agents
                if child.parent_timestamp == root.timestamp
            ],
        )
        inflight = self._inflight_monitor_dirs(
            generation,
            kind="workflow",
            exclude_artifact_dir=exclude_artifact_dir,
            workflow_name=name,
        )
        return WaitEntity(
            timestamp=root.timestamp,
            is_resolved=(
                all(candidate.is_resolved for candidate in generation) and not inflight
            ),
            is_done=any(candidate.is_done for candidate in generation),
            members=generation,
            inflight_monitor_dirs=inflight,
        )

    def _named_entity(self, name: str) -> WaitEntity | None:
        candidate = self.named.get(name)
        if candidate is None:
            return None
        member = self.artifacts_by_dir.get(candidate.artifact_dir)
        members = (member,) if member is not None else ()
        return WaitEntity(
            timestamp=candidate.timestamp,
            is_resolved=candidate.is_resolved,
            is_done=candidate.is_done,
            members=members,
        )

    def _hood_entity(
        self,
        hood: str,
        *,
        launched_at_or_before: str | None,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitEntity | None:
        members = tuple(
            sorted(
                self._hood_candidates(
                    hood,
                    launched_at_or_before=launched_at_or_before,
                    exclude_artifact_dir=exclude_artifact_dir,
                ),
                key=lambda candidate: candidate.timestamp,
            )
        )
        if not members:
            return None
        inflight = self._inflight_monitor_dirs(
            members,
            kind="hood",
            exclude_artifact_dir=exclude_artifact_dir,
            launched_at_or_before=launched_at_or_before,
            hood=hood,
        )
        return WaitEntity(
            timestamp=max(member.timestamp for member in members),
            is_resolved=(
                all(member.is_resolved for member in members) and not inflight
            ),
            is_done=all(member.is_done for member in members),
            members=members,
            inflight_monitor_dirs=inflight,
        )

    def _hood_candidates(
        self,
        hood: str,
        *,
        launched_at_or_before: str | None,
        exclude_artifact_dir: str | Path | None = None,
    ) -> tuple[ArtifactCandidate, ...]:
        exclude_key = (
            artifact_dir_key(str(exclude_artifact_dir))
            if exclude_artifact_dir is not None
            else None
        )
        members_by_name: dict[str, ArtifactCandidate] = {}
        for candidate in self.artifacts_by_dir.values():
            if (
                launched_at_or_before is not None
                and candidate.timestamp > launched_at_or_before
            ):
                continue
            if (
                exclude_key is not None
                and artifact_dir_key(candidate.artifact_dir) == exclude_key
            ):
                continue
            if not candidate.name:
                continue
            try:
                in_hood = agent_name_in_hood(candidate.name, hood)
            except Exception:
                in_hood = False
            if in_hood:
                previous = members_by_name.get(candidate.name)
                if previous is None or candidate.timestamp > previous.timestamp:
                    members_by_name[candidate.name] = candidate
        return tuple(members_by_name.values())

    def _inflight_monitor_dirs(
        self,
        members: tuple[ArtifactCandidate, ...],
        *,
        kind: InFlightKind,
        exclude_artifact_dir: str | Path | None = None,
        launched_at_or_before: str | None = None,
        raw_generation: tuple[ArtifactCandidate, ...] | None = None,
        selected_clan_generation: str | None = None,
        hood: str | None = None,
        workflow_name: str | None = None,
    ) -> frozenset[str]:
        return inflight_monitor_dirs_for_members(
            self,
            members,
            kind=kind,
            exclude_artifact_dir=exclude_artifact_dir,
            launched_at_or_before=launched_at_or_before,
            raw_generation=raw_generation,
            selected_clan_generation=selected_clan_generation,
            hood=hood,
            workflow_name=workflow_name,
        )

    def _excluded_member_name(
        self,
        exclude_artifact_dir: str | Path | None,
    ) -> str | None:
        """Return the agent name of the artifact excluded as the waiter itself."""
        candidate = self._artifact_candidate_for_dir(exclude_artifact_dir)
        if candidate is None:
            return None
        return candidate.name or None

    def _artifact_candidate_for_dir(
        self,
        artifact_dir: str | Path | None,
    ) -> ArtifactCandidate | None:
        if artifact_dir is None:
            return None
        key = artifact_dir_key(str(artifact_dir))
        return self._artifacts_by_dir_key().get(key)

    def _artifacts_by_dir_key(self) -> dict[str, ArtifactCandidate]:
        cache = self._artifacts_by_dir_key_cache
        if cache is None:
            cache = {}
            for candidate in self.artifacts_by_dir.values():
                cache.setdefault(artifact_dir_key(candidate.artifact_dir), candidate)
            self._artifacts_by_dir_key_cache = cache
        return cache

    def _excluded_present_names(
        self,
        exclude_artifact_dir: str | Path | None,
    ) -> frozenset[str]:
        excluded_name = self._excluded_member_name(exclude_artifact_dir)
        return frozenset((excluded_name,)) if excluded_name is not None else frozenset()

    @staticmethod
    def _agent_session_chain(
        candidates: list[ArtifactCandidate],
        root: ArtifactCandidate,
    ) -> list[ArtifactCandidate]:
        """Return every descendant in the root's sequential agent-session chain."""
        generation = [root]
        timestamps = {root.timestamp}
        remaining = [candidate for candidate in candidates if candidate is not root]
        while remaining:
            attached = [
                candidate
                for candidate in remaining
                if candidate.parent_timestamp in timestamps
            ]
            if not attached:
                break
            generation.extend(attached)
            timestamps.update(candidate.timestamp for candidate in attached)
            remaining = [
                candidate for candidate in remaining if candidate not in attached
            ]
        return generation

    @staticmethod
    def _agent_session_members_after_shell_handoffs(
        candidates: tuple[ArtifactCandidate, ...],
        *,
        extra_present_names: frozenset[str] = frozenset(),
    ) -> tuple[ArtifactCandidate, ...]:
        """Return the generation after dropping superseded turn members.

        A monitor or gate whose recorded follow-up agent is already in the
        generation (or in *extra_present_names*) is not live evidence. A
        terminal same-kind turn-member retry supersedes an older failed
        monitor or gate. A failed agent turn is superseded when a monitor
        or gate parented to it launched a follow-up that is present: the
        follow-up lane carries the session's verdict, and the failed turn
        stays ``failed`` on disk. A failed turn is also superseded when its
        own readopted monitor completed successfully with no follow-up owed:
        the monitor lane carries the verdict while the turn stays ``failed``
        on disk. A hijacked predecessor with a resolved recovery successor
        is superseded the same way: the successor lane carries the verdict
        once the successor member is present.
        """
        names_in_generation = {
            candidate.name for candidate in candidates
        } | extra_present_names
        newest_timestamp_by_turn_kind = _newest_timestamp_by_turn_kind(candidates)
        try:
            from ._readopted import readopted_superseded_starters

            readopted_superseded = readopted_superseded_starters(candidates)
        except Exception:  # noqa: BLE001 - readoption proof fails closed.
            readopted_superseded = frozenset()
        return tuple(
            candidate
            for candidate in candidates
            if candidate.turn_followup_agent not in names_in_generation
            and not _is_superseded_terminal_turn_member(
                candidate,
                newest_timestamp_by_turn_kind=newest_timestamp_by_turn_kind,
            )
            and not _is_superseded_failed_handoff_turn_member(
                candidate,
                candidates=candidates,
                names_in_generation=names_in_generation,
            )
            and not _is_superseded_hijack_predecessor(
                candidate,
                names_in_generation=names_in_generation,
            )
            and artifact_dir_key(candidate.artifact_dir) not in readopted_superseded
        )

    @staticmethod
    def _agent_session_turn_handoffs_have_successors(
        candidates: tuple[ArtifactCandidate, ...],
        *,
        extra_present_names: frozenset[str] = frozenset(),
    ) -> bool:
        names_in_generation = {
            candidate.name for candidate in candidates
        } | extra_present_names
        return all(
            candidate.turn_followup_agent is None
            or candidate.turn_followup_agent in names_in_generation
            for candidate in candidates
        )

    @classmethod
    def _agent_session_handoff_state(
        cls,
        candidates: tuple[ArtifactCandidate, ...],
        *,
        extra_present_names: frozenset[str] = frozenset(),
    ) -> tuple[tuple[ArtifactCandidate, ...], bool]:
        return (
            cls._agent_session_members_after_shell_handoffs(
                candidates,
                extra_present_names=extra_present_names,
            ),
            cls._agent_session_turn_handoffs_have_successors(
                candidates,
                extra_present_names=extra_present_names,
            ),
        )

    @staticmethod
    def _aggregate_candidates(
        candidates: list[ArtifactCandidate] | None,
        *,
        exclude_artifact_dir: str | Path | None,
        exclude_queued: bool = True,
        exclude_slot_queued: bool = True,
    ) -> list[ArtifactCandidate]:
        if not candidates:
            return []
        exclude_key = (
            artifact_dir_key(str(exclude_artifact_dir))
            if exclude_artifact_dir is not None
            else None
        )
        return [
            candidate
            for candidate in candidates
            if (
                not exclude_queued
                or not candidate.is_queued
                or (not exclude_slot_queued and not candidate.is_dependency_parked)
            )
            and (
                exclude_key is None
                or artifact_dir_key(candidate.artifact_dir) != exclude_key
            )
        ]
