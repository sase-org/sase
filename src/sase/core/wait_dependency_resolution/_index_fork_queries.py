"""Fork-source queries for the wait-dependency artifact index."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from sase.agent.fork_waits import fork_source_follows_promotion

from ._index_entities import WaitEntity
from ._index_inflight import inflight_monitor_dirs_for_members
from ._types import ArtifactCandidate, AgentSessionCandidate, WaitDependencyStatus


class _ForkQueryIndex(Protocol):
    clans: dict[str, dict[str, list[ArtifactCandidate]]]
    _receiver_launch_cache: dict[tuple[str, str], tuple[dict[str, Any], ...]]

    def _aggregate_candidates(
        self,
        candidates: list[ArtifactCandidate] | None,
        *,
        exclude_artifact_dir: str | Path | None,
        exclude_queued: bool = True,
        exclude_slot_queued: bool = True,
    ) -> list[ArtifactCandidate]: ...

    def _clan_entity(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitEntity | None: ...

    def _agent_session_entity(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitEntity | None: ...

    def _identity_candidate(
        self,
        dependency: Mapping[str, Any],
    ) -> ArtifactCandidate | None: ...

    def _artifact_candidate_for_dir(
        self,
        artifact_dir: str | Path | None,
    ) -> ArtifactCandidate | None: ...

    def _excluded_present_names(
        self,
        exclude_artifact_dir: str | Path | None,
    ) -> frozenset[str]: ...

    def agent_session_candidate_for_root(
        self,
        root: ArtifactCandidate,
        *,
        exclude_artifact_dir: str | Path | None = None,
        exclude_slot_queued: bool = False,
    ) -> AgentSessionCandidate | None: ...

    def is_resolved(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
        newer_than: str | None = None,
    ) -> bool: ...

    def terminal_blocking_artifacts_for_name(
        self,
        name: str,
        *,
        exclude_artifact_dir: str | Path | None = None,
        newer_than: str | None = None,
    ) -> tuple[ArtifactCandidate, ...]: ...


class WaitDependencyForkQueries:
    clans: dict[str, dict[str, list[ArtifactCandidate]]]

    def fork_source_status(
        self,
        dependency: Mapping[str, Any],
        *,
        exclude_artifact_dir: str | Path | None = None,
    ) -> WaitDependencyStatus:
        """Resolve the terminal-aware dependency implied by one ``#fork`` source."""
        index = cast(_ForkQueryIndex, self)
        kind = _mapping_string(dependency, "kind")
        name = _mapping_string(dependency, "name")
        if kind == "agent":
            candidate = index._identity_candidate(dependency)
            if candidate is not None:
                if fork_source_follows_promotion(dependency, candidate):
                    session = index.agent_session_candidate_for_root(
                        candidate,
                        exclude_artifact_dir=exclude_artifact_dir,
                    )
                    if session is not None:
                        return _fork_status(
                            (session.is_resolved and session.is_done)
                            or session.is_failed
                        )
                    return _fork_status(_candidate_terminal_for_fork(candidate))
                return _fork_status(_candidate_terminal_for_fork(candidate))
            if dependency.get("target") == "turn":
                # A pinned turn never falls back to a newer namesake or the
                # whole session when its artifact is absent from this index.
                return _fork_status(False)
            return self._fork_name_fallback_status(
                name,
                exclude_artifact_dir=exclude_artifact_dir,
            )
        # legacy agent-family spelling: stored fork sources carry "family".
        if kind in ("session", "family"):
            candidate = index._identity_candidate(dependency)
            if candidate is not None:
                session = index.agent_session_candidate_for_root(
                    candidate,
                    exclude_artifact_dir=exclude_artifact_dir,
                )
                if session is not None:
                    return _fork_status(
                        (session.is_resolved and session.is_done) or session.is_failed
                    )
                # Session of one: a session seed over a never-promoted agent
                # evaluates its pinned candidate alone and never falls back to
                # name lookup, which could pick up a later namesake.
                return _fork_status(_candidate_terminal_for_fork(candidate))
            return self._fork_agent_session_name_status(
                name,
                exclude_artifact_dir=exclude_artifact_dir,
            )
        if kind == "clan":
            return self._fork_clan_status(
                name,
                _mapping_string(dependency, "generation"),
                exclude_artifact_dir=exclude_artifact_dir,
            )
        if kind == "proc":
            return _fork_status(_proc_source_is_terminal(dependency))
        return self._fork_name_fallback_status(
            name,
            exclude_artifact_dir=exclude_artifact_dir,
        )

    def _fork_agent_session_name_status(
        self,
        name: str | None,
        *,
        exclude_artifact_dir: str | Path | None,
    ) -> WaitDependencyStatus:
        index = cast(_ForkQueryIndex, self)
        if not name:
            return WaitDependencyStatus("waiting")
        entity = index._agent_session_entity(
            name, exclude_artifact_dir=exclude_artifact_dir
        )
        if entity is None:
            return self._fork_name_fallback_status(
                name,
                exclude_artifact_dir=exclude_artifact_dir,
            )
        return _fork_status(_entity_terminal_for_fork(entity))

    def _fork_clan_status(
        self,
        name: str | None,
        generation: str | None,
        *,
        exclude_artifact_dir: str | Path | None,
    ) -> WaitDependencyStatus:
        index = cast(_ForkQueryIndex, self)
        if not name:
            return WaitDependencyStatus("waiting")
        if generation:
            members = tuple(
                index._aggregate_candidates(
                    self.clans.get(name, {}).get(generation),
                    exclude_artifact_dir=exclude_artifact_dir,
                    exclude_queued=False,
                )
            )
            if not members:
                return WaitDependencyStatus("waiting")
            inflight = inflight_monitor_dirs_for_members(
                index,
                members,
                kind="clan",
                exclude_artifact_dir=exclude_artifact_dir,
                selected_clan_generation=generation,
            )
            if inflight:
                return WaitDependencyStatus("waiting")
            return _fork_status(
                all(_candidate_terminal_for_fork(member) for member in members)
            )
        entity = index._clan_entity(name, exclude_artifact_dir=exclude_artifact_dir)
        if entity is None:
            return WaitDependencyStatus("waiting")
        return _fork_status(_entity_terminal_for_fork(entity))

    def _fork_name_fallback_status(
        self,
        name: str | None,
        *,
        exclude_artifact_dir: str | Path | None,
    ) -> WaitDependencyStatus:
        index = cast(_ForkQueryIndex, self)
        if not name:
            return WaitDependencyStatus("waiting")
        if index.is_resolved(name, exclude_artifact_dir=exclude_artifact_dir):
            return WaitDependencyStatus("resolved")
        if index.terminal_blocking_artifacts_for_name(
            name,
            exclude_artifact_dir=exclude_artifact_dir,
        ):
            return WaitDependencyStatus("resolved")
        return WaitDependencyStatus("waiting")


def _mapping_string(data: Mapping[str, Any], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) and value else None


def _fork_status(resolved: bool) -> WaitDependencyStatus:
    return WaitDependencyStatus("resolved" if resolved else "waiting")


def _candidate_terminal_for_fork(candidate: ArtifactCandidate) -> bool:
    return candidate.is_done or candidate.is_failed


def _entity_terminal_for_fork(entity: WaitEntity) -> bool:
    if entity.inflight_monitor_dirs:
        return False
    return bool(entity.members) and all(
        _candidate_terminal_for_fork(member) for member in entity.members
    )


def _proc_source_is_terminal(dependency: Mapping[str, Any]) -> bool:
    proc_id = _mapping_string(dependency, "proc_id")
    if proc_id is None:
        return False
    try:
        from sase.procs.models import TERMINAL_PROC_STATUSES
        from sase.procs.store import get_proc

        proc = get_proc(proc_id)
    except Exception:
        return False
    return bool(proc is not None and proc.status in TERMINAL_PROC_STATUSES)
