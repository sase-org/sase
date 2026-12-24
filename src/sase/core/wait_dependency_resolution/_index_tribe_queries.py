"""Tribe-wait queries for the wait-dependency artifact index."""

from __future__ import annotations

from pathlib import Path

from sase.core.agent_tribe import RawAgentTribeIdentity

from ._index_entities import WaitDependencyEntityQueries
from ._tribe_binding import TribeMemberRow, resolve_tribe_wait_binding
from ._types import ArtifactCandidate, TribeCandidate


class WaitDependencyTribeQueries(WaitDependencyEntityQueries):
    """Stored-tribe evidence and tribe candidate lookups."""

    tribes: dict[str, list[ArtifactCandidate]]
    effective_clan_tribes: dict[tuple[str, str], str]
    agent_tribes: dict[RawAgentTribeIdentity, str]
    global_stored_tribes: tuple[str, ...]
    _tribe_member_rows_cache: list[TribeMemberRow] | None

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
