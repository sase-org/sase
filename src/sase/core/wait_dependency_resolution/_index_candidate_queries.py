"""Candidate and status lookups for the wait-dependency artifact index."""

from __future__ import annotations

from pathlib import Path

from sase.core.agent_tribe import InvalidTribeError, parse_tribe_reference
from sase.plan_chain import planner_row_name

from ._index_blocker_queries import WaitDependencyBlockerQueries, member_is_pending
from ._index_entities import WaitEntity
from ._index_fork_queries import WaitDependencyForkQueries
from ._index_identity_queries import WaitDependencyIdentityQueries
from ._index_inflight import inflight_masks_failure
from ._index_tribe_queries import WaitDependencyTribeQueries
from ._types import (
    ArtifactCandidate,
    AgentSessionCandidate,
    WaitCandidate,
    WaitDependencyStatus,
)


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
    WaitDependencyTribeQueries,
    WaitDependencyBlockerQueries,
):
    """Named, tribe, clan, session, and hood candidate lookups."""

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
            member_is_pending(candidate) for candidate in effective_generation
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
