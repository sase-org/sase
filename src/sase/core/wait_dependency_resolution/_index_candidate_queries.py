"""Candidate and status lookups for the wait-dependency artifact index."""

from __future__ import annotations

from pathlib import Path

from sase.core.agent_tribe import (
    InvalidTribeError,
    RawAgentTribeIdentity,
    parse_tribe_reference,
)
from sase.plan_chain import planner_row_name

from ._hijack_follow import (
    follow_hijack_successor_chain,
    hijack_follow_is_parked,
)
from ._index_entities import WaitDependencyEntityQueries, WaitEntity
from ._index_fork_queries import WaitDependencyForkQueries
from ._index_identity_queries import WaitDependencyIdentityQueries
from ._index_inflight import inflight_masks_failure
from ._tribe_binding import TribeMemberRow, resolve_tribe_wait_binding
from ._types import (
    ArtifactCandidate,
    AgentSessionCandidate,
    SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES,
    TribeCandidate,
    WAIT_SUCCESS_OUTCOMES,
    WaitCandidate,
    WaitDependencyStatus,
)


def _member_is_pending(candidate: ArtifactCandidate) -> bool:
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
        _member_is_pending(candidate)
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


def _entity_is_failed(entity: WaitEntity) -> bool:
    inflight = entity.inflight_monitor_dirs
    return any(
        member.is_failed
        and not inflight_masks_failure(member, entity.members, inflight)
        for member in entity.members
    )


class WaitDependencyCandidateQueries(
    WaitDependencyForkQueries,
    WaitDependencyIdentityQueries,
    WaitDependencyEntityQueries,
):
    """Named, tribe, clan, session, and hood candidate lookups."""

    clans: dict[str, dict[str, list[ArtifactCandidate]]]
    tribes: dict[str, list[ArtifactCandidate]]
    effective_clan_tribes: dict[tuple[str, str], str]
    agent_tribes: dict[RawAgentTribeIdentity, str]
    global_stored_tribes: tuple[str, ...]
    named: dict[str, WaitCandidate]
    artifacts_by_dir: dict[str, ArtifactCandidate]
    _tribe_member_rows_cache: list[TribeMemberRow] | None
    _receiver_launch_cache: dict[tuple[str, str], tuple[dict[str, object], ...]]

    def stored_tribe_names(self) -> tuple[str, ...]:
        """Return the one stored-tribe evidence set wait, fork, and completion share.

        Combines this index's own scanned artifact evidence — direct
        per-agent assignments and each clan generation's *precedence-resolved*
        effective tribe (never a raw, possibly-superseded per-member
        ``clan_tribe`` value) — with the cross-project assignment store
        already loaded alongside it, so a caller holding only a single
        project's artifacts still recognizes an independent identity
        assigned in another project, without an extra artifact scan.
        """
        return tuple(
            {
                *self.tribes,
                *self.effective_clan_tribes.values(),
                *self.agent_tribes.values(),
                *self.global_stored_tribes,
            }
        )

    def tribe_candidate(
        self,
        tribe: str,
        *,
        newer_than: str | None,
        exclude_artifact_dir: str | Path | None = None,
    ) -> TribeCandidate | None:
        """Return the earliest complete entity launched after *newer_than*.

        A tribe-assigned clan member enrolls its whole generation. Clan entities use
        the generation's earliest member launch as their timestamp and resolve
        only once the same member aggregate used by clan waits is successful.
        """
        if newer_than is None:
            return None

        rows = self._tribe_member_rows()
        exclude_candidate = self._artifact_candidate_for_dir(exclude_artifact_dir)
        exclude_identity = (
            exclude_candidate.artifact_dir if exclude_candidate is not None else None
        )
        binding = resolve_tribe_wait_binding(
            tribe,
            rows,
            newer_than=newer_than,
            exclude_identity=exclude_identity,
        )
        if (
            binding.state != "bound"
            or binding.kind is None
            or binding.name is None
            or binding.timestamp is None
        ):
            return None

        if binding.kind == "agent":
            members: tuple[ArtifactCandidate, ...]
            standalone = (
                self.artifacts_by_dir.get(binding.identity)
                if binding.identity is not None
                else None
            )
            members = (standalone,) if standalone is not None else ()
        else:
            assert binding.generation is not None
            members = tuple(
                sorted(
                    self.clans.get(binding.name, {}).get(binding.generation, []),
                    key=lambda member: member.timestamp,
                )
            )
        if not members:
            return None
        return TribeCandidate(
            tribe=tribe,
            kind=binding.kind,
            name=binding.name,
            generation=binding.generation,
            timestamp=binding.timestamp,
            members=members,
        )

    def _tribe_member_rows(self) -> list[TribeMemberRow]:
        cache = self._tribe_member_rows_cache
        if cache is not None:
            return cache

        direct_tribes_by_artifact: dict[str, set[str]] = {}
        for direct_tribe, artifacts in self.tribes.items():
            for artifact in artifacts:
                direct_tribes_by_artifact.setdefault(artifact.artifact_dir, set()).add(
                    direct_tribe
                )

        rows: list[TribeMemberRow] = []
        for artifact in self.artifacts_by_dir.values():
            direct_tribes = direct_tribes_by_artifact.get(artifact.artifact_dir)
            for member_tribe in direct_tribes or (None,):
                rows.append(
                    TribeMemberRow(
                        tribe=member_tribe,
                        launch_timestamp=artifact.timestamp,
                        identity=artifact.artifact_dir,
                        name=artifact.name,
                        clan_name=artifact.clan_name,
                        clan_generation=artifact.clan_generation,
                        effective_clan_tribe=self.effective_clan_tribes.get(
                            (artifact.clan_name, artifact.clan_generation)
                        )
                        if artifact.clan_name is not None
                        and artifact.clan_generation is not None
                        else None,
                        is_complete=artifact.is_resolved and artifact.is_done,
                        is_terminal=(
                            artifact.is_done
                            or artifact.is_failed
                            or artifact.is_identity_success
                        ),
                    )
                )
        self._tribe_member_rows_cache = rows
        return rows

    def clan_candidate(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> AgentSessionCandidate | None:
        """Return aggregate completion for the newest rootless clan generation."""
        entity = self._clan_entity(name, exclude_artifact_dir=exclude_artifact_dir)
        if entity is None:
            return None
        return AgentSessionCandidate(
            timestamp=entity.timestamp,
            is_resolved=entity.is_resolved,
            is_done=entity.is_done,
            is_identity_success=all(
                member.is_identity_success for member in entity.members
            ),
            is_failed=_entity_is_failed(entity),
        )

    def agent_session_candidate(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> AgentSessionCandidate | None:
        entity = self._agent_session_entity(
            name, exclude_artifact_dir=exclude_artifact_dir
        )
        if entity is None:
            return None
        return AgentSessionCandidate(
            timestamp=entity.timestamp,
            is_resolved=entity.is_resolved,
            is_done=entity.is_done,
            is_identity_success=any(
                candidate.is_identity_success for candidate in entity.members
            ),
            is_failed=_entity_is_failed(entity),
        )

    def agent_session_candidate_for_root(
        self,
        root: ArtifactCandidate,
        *,
        exclude_artifact_dir: str | Path | None = None,
        exclude_slot_queued: bool = False,
    ) -> AgentSessionCandidate | None:
        """Return the root-session aggregate that fork and identity waits use.

        Slot-queued members are live: they already crossed their own
        dependency barrier and are only waiting for runner capacity, so they
        stay in the aggregate by default. Dependency-parked members stay
        excluded to avoid wait cycles. A session reports failed only once it
        has settled: every declared turn follow-up is present and no
        effective member may still run or change its outcome.
        """
        if root.parent_timestamp:
            return None
        agent_session_name = root.agent_session_name or root.name
        if not agent_session_name:
            return None
        session_agents = self._aggregate_candidates(
            self.agent_sessions.get(agent_session_name),
            exclude_artifact_dir=exclude_artifact_dir,
            exclude_slot_queued=exclude_slot_queued,
        )
        if not session_agents:
            return None
        generation = self._agent_session_chain(session_agents, root)
        if not generation:
            return None
        effective_generation, handoffs_present = self._agent_session_handoff_state(
            tuple(generation),
            extra_present_names=self._excluded_present_names(exclude_artifact_dir),
        )
        newest_timestamp = max(candidate.timestamp for candidate in generation)
        settled = handoffs_present and not any(
            _member_is_pending(candidate) for candidate in effective_generation
        )
        return AgentSessionCandidate(
            timestamp=newest_timestamp,
            is_resolved=(
                handoffs_present
                and all(candidate.is_resolved for candidate in effective_generation)
            ),
            is_done=any(candidate.is_done for candidate in effective_generation),
            is_identity_success=any(
                candidate.is_identity_success for candidate in effective_generation
            ),
            is_failed=settled
            and any(candidate.is_failed for candidate in effective_generation),
            is_settled=settled,
        )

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

    def workflow_candidate(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitCandidate | None:
        # Workflow-name aggregates intentionally retain the queued exclusion:
        # including sequential workflow steps here can deadlock their promotion.
        entity = self._workflow_entity(name, exclude_artifact_dir=exclude_artifact_dir)
        if entity is None:
            return None

        return WaitCandidate(
            timestamp=entity.timestamp,
            is_resolved=entity.is_resolved,
            is_done=entity.is_done,
        )

    def _planner_row_candidate(self, name: str) -> WaitCandidate | None:
        """Return a submitted-planner-row candidate for a legacy-spelled wait.

        A ``%wait`` on a legacy planner-row spelling (``base.plan``) resolves to
        the canonical ``base--plan`` named candidate. Canonical names already
        hit ``self.named`` directly, so they are skipped here.
        """
        alias = planner_row_name(name, include_legacy_dash=True)
        if alias is None or alias == name:
            return None
        return self.named.get(alias)

    def is_resolved(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
        newer_than: str | None = None,
    ) -> bool:
        if name.startswith("@"):
            try:
                tribe = parse_tribe_reference(
                    name,
                    stored_tribes=self.stored_tribe_names(),
                )
            except InvalidTribeError:
                return False
            assert tribe is not None
            return (
                self.tribe_candidate(
                    tribe,
                    newer_than=newer_than,
                    exclude_artifact_dir=exclude_artifact_dir,
                )
                is not None
            )

        resolved_name = self._follow_hijack_successor(name)
        if resolved_name is None:
            return False
        candidates = [
            candidate
            for candidate in (
                self.clan_candidate(
                    resolved_name, exclude_artifact_dir=exclude_artifact_dir
                ),
                self.agent_session_candidate(
                    resolved_name, exclude_artifact_dir=exclude_artifact_dir
                ),
                self.workflow_candidate(
                    resolved_name,
                    exclude_artifact_dir=exclude_artifact_dir,
                ),
                self.named.get(resolved_name),
                self._planner_row_candidate(resolved_name),
            )
            if candidate is not None
        ]
        if not candidates:
            return False

        latest = max(candidates, key=lambda candidate: candidate.timestamp)
        return (
            (newer_than is None or latest.timestamp > newer_than)
            and latest.is_resolved
            and latest.is_done
        )

    def _follow_hijack_successor(self, name: str) -> str | None:
        """Follow a resolved hijack successor chain for a name wait.

        Returns the final wait target, or ``None`` when the chain parks
        (pending/expired hijack), misses (no successor member), or cycles,
        matching pipe-wait handling of absent follow-ups.
        """
        final, parked, reason = follow_hijack_successor_chain(
            name, self._resolved_hijack_successor_for_name
        )
        if parked:
            return None
        if reason == "missing":
            return None
        return final

    def _hijack_parked_for_name(self, name: str) -> bool:
        """Return whether *name* is a parked hijack predecessor.

        Pending and expired hijacks stay parked whether or not a successor
        name was recorded. Only a ``resolved`` recovery follows its
        successor.
        """
        named = self.named.get(name)
        if named is not None:
            if named.hijack_successor or named.hijack_recovery_state is not None:
                if hijack_follow_is_parked(named.hijack_recovery_state):
                    return True
                if named.hijack_recovery_state in {"pending", "expired"}:
                    return True
                return False
        newest: ArtifactCandidate | None = None
        for candidate in self.artifacts_by_dir.values():
            if candidate.name != name:
                continue
            if candidate.hijack_successor is None and (
                candidate.hijack_recovery_state is None
            ):
                continue
            if newest is None or candidate.timestamp > newest.timestamp:
                newest = candidate
        if newest is None:
            return False
        if hijack_follow_is_parked(newest.hijack_recovery_state):
            return True
        return newest.hijack_recovery_state in {"pending", "expired"}

    def _resolved_hijack_successor_for_name(self, name: str) -> str | None:
        """Return the resolved recovery successor for *name*, if followed."""
        named = self.named.get(name)
        if named is not None:
            if named.hijack_recovery_state == "resolved" and named.hijack_successor:
                return named.hijack_successor
            if named.hijack_successor and hijack_follow_is_parked(
                named.hijack_recovery_state
            ):
                return None
            return None
        newest: ArtifactCandidate | None = None
        for candidate in self.artifacts_by_dir.values():
            if candidate.name != name:
                continue
            if newest is None or candidate.timestamp > newest.timestamp:
                newest = candidate
        if newest is None:
            return None
        if newest.hijack_recovery_state == "resolved":
            if newest.hijack_successor:
                return newest.hijack_successor
            return None
        if newest.hijack_successor and hijack_follow_is_parked(
            newest.hijack_recovery_state
        ):
            return None
        return None

    def hood_status(
        self,
        hood: str,
        *,
        launched_at_or_before: str | None,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitDependencyStatus:
        entity = self._hood_entity(
            hood,
            launched_at_or_before=launched_at_or_before,
            exclude_artifact_dir=exclude_artifact_dir,
        )
        if entity is None:
            return WaitDependencyStatus(
                "resolved",
                diagnostics=(f"%wait(hood={hood}) matched no current hood members",),
            )
        if entity.is_resolved and entity.is_done:
            return WaitDependencyStatus("resolved")
        return WaitDependencyStatus("waiting", (f"hood={hood}",))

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
