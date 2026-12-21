"""Wait-dependency artifact index."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase.core.agent_artifact_paths import iter_agent_artifact_dirs
from sase.core.agent_clan_tribe import ClanTribeMemberWire, resolve_clan_tribe
from sase.core.dismissed_agent_completion import (
    ArchivedAgentCompletion,
    load_archived_agent_completions,
)
from sase.core.agent_tribe import (
    InvalidTribeError,
    RawAgentTribeIdentity,
    canonicalize_agent_tribe_metadata,
    load_raw_agent_tribes,
    validate_tribe_name,
)

from ._artifact_state import (
    artifact_failed_for_identity,
    artifact_is_resolved,
    artifact_succeeded_for_identity,
    done_outcome_from_data,
    finished_at_from_done,
    monitor_raw_facts_from_markers,
    turn_followup_handoff_agent,
    turn_followup_outcome,
    turn_member_kind_for_meta,
    waiting_marker_crossed_dependency_barrier,
)
from ._hijack_follow import hijack_successor_for_done
from ._index_queries import WaitDependencyIndexQueries
from ._json_io import read_json_dict
from ._submitted_plans import (
    plan_path_marker,
    submitted_plan_artifact,
    submitted_plan_meta_preconditions_hold,
)
from ._scope import artifact_row_identity
from ._tribe_binding import TribeMemberRow
from ._types import (
    WAIT_SUCCESS_OUTCOMES,
    ArtifactCandidate,
    WaitCandidate,
)

_NO_RECORDED_TRIBE: object = object()
"""Sentinel for "the clan record carries no tribe for this generation"."""


@dataclass
class WaitDependencyIndex(WaitDependencyIndexQueries):
    named: dict[str, WaitCandidate]
    workflows: dict[str, list[ArtifactCandidate]]
    agent_sessions: dict[str, list[ArtifactCandidate]]
    clans: dict[str, dict[str, list[ArtifactCandidate]]]
    tribes: dict[str, list[ArtifactCandidate]]
    effective_clan_tribes: dict[tuple[str, str], str]
    agent_tribes: dict[RawAgentTribeIdentity, str]
    global_stored_tribes: tuple[str, ...]
    artifacts: dict[tuple[str, str], ArtifactCandidate]
    artifacts_by_dir: dict[str, ArtifactCandidate]
    _artifacts_by_dir_key_cache: dict[str, ArtifactCandidate] | None = field(
        init=False,
        repr=False,
        compare=False,
        default=None,
    )
    _tribe_member_rows_cache: list[TribeMemberRow] | None = field(
        init=False,
        repr=False,
        compare=False,
        default=None,
    )
    _clan_record_cache: dict[str, dict[str, Any] | None] = field(
        init=False,
        repr=False,
        compare=False,
        default_factory=dict,
    )
    _receiver_launch_cache: dict[tuple[str, str], tuple[dict[str, Any], ...]] = field(
        init=False,
        repr=False,
        compare=False,
        default_factory=dict,
    )

    @classmethod
    def empty(
        cls,
        *,
        agent_tribes_path: Path | str | None = None,
        legacy_agent_tags_path: Path | str | None = None,
        global_stored_tribes: tuple[str, ...] = (),
    ) -> WaitDependencyIndex:
        return cls(
            named={},
            workflows={},
            agent_sessions={},
            clans={},
            tribes={},
            effective_clan_tribes={},
            agent_tribes=load_raw_agent_tribes(
                agent_tribes_path,
                legacy_path=legacy_agent_tags_path,
            ),
            global_stored_tribes=global_stored_tribes,
            artifacts={},
            artifacts_by_dir={},
        )

    @classmethod
    def build(
        cls,
        project_name: str,
        *,
        projects_root: Path | str | None = None,
        agent_tribes_path: Path | str | None = None,
        legacy_agent_tags_path: Path | str | None = None,
        global_stored_tribes: tuple[str, ...] = (),
    ) -> WaitDependencyIndex:
        index = cls.empty(
            agent_tribes_path=agent_tribes_path,
            legacy_agent_tags_path=legacy_agent_tags_path,
            global_stored_tribes=global_stored_tribes,
        )
        artifacts = []
        for artifact_dir in iter_agent_artifact_dirs(
            project_name,
            "ace-run",
            projects_root=projects_root,
        ):
            meta = read_json_dict(artifact_dir / "agent_meta.json")
            if meta is not None:
                artifacts.append((artifact_dir, meta, project_name))
        index.add_many(artifacts)
        return index

    def add_many(
        self,
        artifacts: Iterable[tuple[Path, dict[str, Any], str]],
    ) -> None:
        """Add artifact rows using one dismissed-archive fallback query.

        Batch work is linear: per-row query-cache invalidation and per-row
        effective-clan-tribe refreshes are deferred until after all rows are
        filed, and each touched ``(clan, generation)`` is refreshed once.
        ``_add_prepared`` never reads ``effective_clan_tribes`` mid-batch,
        so the deferred refresh yields the same final state as sequential
        ``add()`` calls.
        """

        prepared: list[
            tuple[Path, dict[str, Any], str, dict[str, Any] | None, bool]
        ] = []
        for artifact_dir, meta, project_name in artifacts:
            done_path = artifact_dir / "done.json"
            done_data = read_json_dict(done_path)
            # Carry the prepare-step existence check into ``_add_prepared``
            # so a batch of N rows costs N ``done.json`` stats instead of 2N.
            # ``done_data is not None`` implies the file existed at read time.
            done_exists = True if done_data is not None else done_path.exists()
            prepared.append((artifact_dir, meta, project_name, done_data, done_exists))
        archived = load_archived_agent_completions(
            (artifact_dir, meta, project_name)
            for artifact_dir, meta, project_name, done_data, done_exists in prepared
            if done_data is None and not done_exists
        )
        touched_generations: set[tuple[str, str]] = set()
        for artifact_dir, meta, project_name, done_data, done_exists in prepared:
            self._add_prepared(
                artifact_dir,
                meta,
                project_name=project_name,
                done_data=done_data,
                archived_completion=archived.get(str(artifact_dir)),
                done_exists=done_exists,
                invalidate_caches=False,
                touched_clan_generations=touched_generations,
            )
        for clan_name, generation in touched_generations:
            self._refresh_effective_clan_tribe(clan_name, generation)
        if prepared:
            self._invalidate_query_caches()

    def add(
        self,
        artifact_dir: Path,
        meta: dict[str, Any],
        *,
        project_name: str = "",
    ) -> None:
        """Add one artifact, using a one-row archive fallback batch."""

        done_path = artifact_dir / "done.json"
        done_data = read_json_dict(done_path)
        done_exists = True if done_data is not None else done_path.exists()
        archived = (
            load_archived_agent_completions(((artifact_dir, meta, project_name),))
            if done_data is None and not done_exists
            else {}
        )
        self._add_prepared(
            artifact_dir,
            meta,
            project_name=project_name,
            done_data=done_data,
            archived_completion=archived.get(str(artifact_dir)),
            done_exists=done_exists,
        )

    def add_scan_record(
        self,
        artifact_dir: Path,
        meta: dict[str, Any],
        *,
        project_name: str = "",
        done_data: dict[str, Any] | None = None,
    ) -> None:
        """Index one snapshot record without reading marker files from disk."""

        self._add_prepared(
            artifact_dir,
            meta,
            project_name=project_name,
            done_data=done_data,
            archived_completion=None,
        )

    def _add_prepared(
        self,
        artifact_dir: Path,
        meta: dict[str, Any],
        *,
        project_name: str,
        done_data: dict[str, Any] | None,
        archived_completion: ArchivedAgentCompletion | None,
        done_exists: bool | None = None,
        invalidate_caches: bool = True,
        touched_clan_generations: set[tuple[str, str]] | None = None,
    ) -> None:
        if invalidate_caches:
            self._invalidate_query_caches()
        done_path = artifact_dir / "done.json"
        if done_data is not None:
            outcome = done_outcome_from_data(done_data)
            is_resolved = artifact_is_resolved(artifact_dir, meta, outcome)
            is_done = outcome in WAIT_SUCCESS_OUTCOMES
            is_identity_success = artifact_succeeded_for_identity(done_data)
            is_failed = artifact_failed_for_identity(done_data)
            archived_completion = None
            has_done_marker = True
        elif archived_completion is not None:
            outcome = archived_completion.outcome
            is_resolved = archived_completion.is_resolved
            is_done = archived_completion.is_done
            is_identity_success = archived_completion.is_identity_success
            is_failed = archived_completion.is_failed
            has_done_marker = False
        else:
            outcome = None
            is_resolved = artifact_is_resolved(artifact_dir, meta, outcome)
            is_done = False
            is_identity_success = False
            is_failed = False
            has_done_marker = False
        if done_exists is None:
            done_exists = done_path.exists()
        is_queued = (
            (artifact_dir / "waiting.json").exists()
            and not done_exists
            and archived_completion is None
        )
        is_dependency_parked = (
            is_queued
            and not waiting_marker_crossed_dependency_barrier(artifact_dir, meta)
        )
        timestamp = artifact_dir.name

        identity = artifact_row_identity(meta)
        hijack_named_successor, hijack_named_state = hijack_successor_for_done(
            done_data
        )
        name = identity.name
        if name is not None:
            self._record_named_candidate(
                name,
                WaitCandidate(
                    timestamp=timestamp,
                    is_resolved=is_resolved,
                    is_done=is_done,
                    is_failed=is_failed,
                    name=name,
                    project_name=project_name,
                    artifact_dir=str(artifact_dir),
                    outcome=outcome,
                    has_done_marker=has_done_marker,
                    hijack_successor=hijack_named_successor,
                    hijack_recovery_state=hijack_named_state,
                ),
            )

        # A submitted-and-waiting planner row has no successful done.json, so it
        # never feeds the workflow/agent-session aggregate below. Index it as a
        # resolved named candidate under its canonical ``<base>--plan`` row name
        # so a ``%wait`` on that planner row unblocks while the plan is in
        # review, without making the whole plan chain look complete.
        # Skip the ``plan_path.json`` read unless the meta-only preconditions
        # hold: otherwise the classifier returns ``None`` for any marker.
        if submitted_plan_meta_preconditions_hold(meta, outcome):
            plan_artifact = submitted_plan_artifact(
                meta=meta,
                plan_path_marker=plan_path_marker(artifact_dir),
                outcome=outcome,
            )
        else:
            plan_artifact = None
        if plan_artifact is not None:
            assert identity.planner_row_name is not None
            assert identity.planner_row_name == plan_artifact.planner_row_name
            self._record_named_candidate(
                identity.planner_row_name,
                WaitCandidate(
                    timestamp=timestamp,
                    is_resolved=True,
                    is_done=True,
                    name=identity.planner_row_name,
                    project_name=project_name,
                    artifact_dir=str(artifact_dir),
                ),
                prefer_on_tie=True,
            )

        workflow_name = identity.workflow_name
        agent_session_name = identity.agent_session_name
        parent_timestamp = (
            meta.get("parent_timestamp")
            if isinstance(meta.get("parent_timestamp"), str)
            else None
        )
        clan_name = identity.clan_name
        generation: str | None = None
        if clan_name is not None:
            generation_value = meta.get("agent_clan_generation")
            generation = (
                generation_value
                if isinstance(generation_value, str) and generation_value
                else parent_timestamp or timestamp
            )
        clan_tribe = self._valid_tribe(meta.get("clan_tribe"))
        recorded_epic_ids, legacy_epic_bead_id, is_epic_worker = (
            _epic_follow_facts_from_meta(meta)
        )
        hijack_successor, hijack_recovery_state = hijack_successor_for_done(done_data)
        monitor_facts = monitor_raw_facts_from_markers(meta, done_data)
        artifact = ArtifactCandidate(
            name=name if name is not None else str(meta.get("workflow_name") or ""),
            timestamp=timestamp,
            project_name=project_name,
            artifact_dir=str(artifact_dir),
            parent_timestamp=parent_timestamp,
            agent_session_name=agent_session_name,
            is_resolved=is_resolved,
            is_done=is_done,
            is_identity_success=is_identity_success,
            is_failed=is_failed,
            is_queued=is_queued,
            is_dependency_parked=is_dependency_parked,
            clan_name=clan_name,
            clan_generation=generation,
            clan_tribe=clan_tribe,
            archived_completion=archived_completion,
            outcome=outcome,
            has_done_marker=has_done_marker,
            turn_followup_agent=turn_followup_handoff_agent(
                meta,
                done_data,
                artifacts_dir=artifact_dir,
            ),
            turn_followup_outcome=turn_followup_outcome(meta, done_data),
            turn_member_kind=turn_member_kind_for_meta(meta),
            recorded_epic_ids=recorded_epic_ids,
            legacy_epic_bead_id=legacy_epic_bead_id,
            is_epic_worker=is_epic_worker,
            hijack_successor=hijack_successor,
            hijack_recovery_state=hijack_recovery_state,
            remote=_candidate_is_remote(meta, done_data),
            finished_at=finished_at_from_done(done_data),
            monitor_id=monitor_facts.get("monitor_id"),
            monitor_state=monitor_facts.get("monitor_state"),
            monitor_settled=monitor_facts.get("monitor_settled"),
            monitor_exit_code=monitor_facts.get("monitor_exit_code"),
            monitor_next_action=monitor_facts.get("monitor_next_action"),
            monitor_completion_ref=monitor_facts.get("monitor_completion_ref"),
            monitor_followup_error=monitor_facts.get("monitor_followup_error"),
        )
        if project_name:
            self.artifacts[(project_name, timestamp)] = artifact
        self.artifacts_by_dir[str(artifact_dir)] = artifact

        if isinstance(workflow_name, str):
            self.workflows.setdefault(workflow_name, []).append(artifact)
            if agent_session_name is not None:
                self.agent_sessions.setdefault(agent_session_name, []).append(artifact)

        if clan_name is not None and generation is not None:
            self.clans.setdefault(clan_name, {}).setdefault(generation, []).append(
                artifact
            )
            if touched_clan_generations is not None:
                touched_clan_generations.add((clan_name, generation))
            else:
                self._refresh_effective_clan_tribe(clan_name, generation)

        canonical_meta = canonicalize_agent_tribe_metadata(dict(meta))
        direct_tribes = {
            tribe
            for tribe in (
                self._valid_tribe(canonical_meta.get("tribe")),
                self._posthoc_tribe(meta, timestamp),
            )
            if tribe is not None
        }
        for tribe in direct_tribes:
            self.tribes.setdefault(tribe, []).append(artifact)

    def _invalidate_query_caches(self) -> None:
        self._artifacts_by_dir_key_cache = None
        self._tribe_member_rows_cache = None
        self._receiver_launch_cache.clear()

    @staticmethod
    def _valid_tribe(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        try:
            return validate_tribe_name(value)
        except InvalidTribeError:
            return None

    def _posthoc_tribe(self, meta: Mapping[str, Any], timestamp: str) -> str | None:
        cl_name = meta.get("cl_name")
        if not isinstance(cl_name, str) or not cl_name:
            return None
        for agent_type in ("workflow", "run"):
            tribe = self.agent_tribes.get((agent_type, cl_name, timestamp))
            if tribe is not None:
                return tribe
        return None

    def _clan_record(self, clan_name: str) -> dict[str, Any] | None:
        """Return one clan's durable record, loading it at most once."""
        if clan_name in self._clan_record_cache:
            return self._clan_record_cache[clan_name]
        record: dict[str, Any] | None = None
        try:
            from sase.core.agent_clan_record import load_clan_record

            loaded = load_clan_record(clan_name)
            record = loaded if isinstance(loaded, dict) else None
        except Exception:  # noqa: BLE001 - record overlay is best-effort.
            record = None
        self._clan_record_cache[clan_name] = record
        return record

    def _recorded_clan_tribe(
        self,
        clan_name: str,
        generation: str,
    ) -> str | None | object:
        """Return the record's tribe for *(clan, generation)*.

        Returns the ``_NO_RECORDED_TRIBE`` sentinel when the record has no
        tribe for this generation, the tribe string when recorded, and
        ``None`` for an explicit edited-unset tombstone.
        """
        record = self._clan_record(clan_name)
        if record is None:
            return _NO_RECORDED_TRIBE
        generations = record.get("generations")
        if not isinstance(generations, dict):
            return _NO_RECORDED_TRIBE
        generation_record = generations.get(generation)
        if not isinstance(generation_record, dict):
            return _NO_RECORDED_TRIBE
        tribe_record = generation_record.get("tribe")
        if not isinstance(tribe_record, dict):
            return _NO_RECORDED_TRIBE
        if "value" not in tribe_record:
            return _NO_RECORDED_TRIBE
        value = tribe_record.get("value")
        if value is None:
            if tribe_record.get("source") == "edited":
                return None
            return _NO_RECORDED_TRIBE
        if not isinstance(value, str) or not value:
            return _NO_RECORDED_TRIBE
        valid = self._valid_tribe(value)
        return valid if valid is not None else _NO_RECORDED_TRIBE

    def _refresh_effective_clan_tribe(
        self,
        clan_name: str,
        generation: str,
    ) -> None:
        members = self.clans[clan_name][generation]
        key = (clan_name, generation)
        recorded = self._recorded_clan_tribe(clan_name, generation)
        if recorded is not _NO_RECORDED_TRIBE:
            if recorded is None:
                self.effective_clan_tribes.pop(key, None)
            else:
                self.effective_clan_tribes[key] = recorded  # type: ignore[assignment]
            return
        resolution = resolve_clan_tribe(
            clan_name,
            generation,
            [
                ClanTribeMemberWire(
                    agent_clan=clan_name,
                    agent_clan_generation=generation,
                    launch_timestamp=member.timestamp,
                    identity=member.artifact_dir,
                    clan_tribe=member.clan_tribe,
                )
                for member in members
            ],
        )
        if resolution.tribe is None:
            self.effective_clan_tribes.pop(key, None)
        else:
            self.effective_clan_tribes[key] = resolution.tribe

    def _record_named_candidate(
        self,
        name: str,
        candidate: WaitCandidate,
        *,
        prefer_on_tie: bool = False,
    ) -> None:
        """Keep the newest named candidate, preferring *candidate* on ties.

        ``prefer_on_tie`` lets a submitted-planner row override the ordinary
        same-artifact candidate it shares a timestamp with.
        """
        latest = self.named.get(name)
        if (
            latest is None
            or candidate.timestamp > latest.timestamp
            or (prefer_on_tie and candidate.timestamp == latest.timestamp)
        ):
            self.named[name] = candidate


def _candidate_is_remote(
    meta: Mapping[str, Any],
    done_data: Mapping[str, Any] | None,
) -> bool:
    for data in (meta, done_data):
        if not isinstance(data, Mapping):
            continue
        if data.get("source_machine") or data.get("imported_source_owner"):
            return True
    return False


def _epic_follow_facts_from_meta(
    meta: Mapping[str, Any],
) -> tuple[tuple[str, ...], str | None, bool]:
    """Return hot-path epic-follow facts carried on every index candidate.

    ``recorded_epic_ids`` is the authoritative ``created_epics`` bead list.
    ``legacy_epic_bead_id`` is the pre-feature back-fill. ``is_epic_worker``
    marks phase/land rows whose inherited ``epic_bead_id`` must never count
    as an epic the run launched.
    """
    recorded: list[str] = []
    raw_created = meta.get("created_epics")
    if isinstance(raw_created, list):
        for item in raw_created:
            bead_id: str | None = None
            if isinstance(item, str):
                bead_id = item.strip() or None
            elif isinstance(item, dict):
                raw_bead = item.get("bead_id")
                if isinstance(raw_bead, str) and raw_bead.strip():
                    bead_id = raw_bead.strip()
            if bead_id and bead_id not in recorded:
                recorded.append(bead_id)
    raw_legacy = meta.get("epic_bead_id")
    legacy = (
        raw_legacy.strip()
        if isinstance(raw_legacy, str) and raw_legacy.strip()
        else None
    )
    raw_phase = meta.get("phase_bead_id")
    raw_plan_ref = meta.get("epic_plan_ref")
    is_worker = bool(
        (isinstance(raw_phase, str) and raw_phase.strip())
        or (isinstance(raw_plan_ref, str) and raw_plan_ref.strip())
    )
    return tuple(recorded), legacy, is_worker


def build_wait_dependency_index(
    project_name: str,
    *,
    projects_root: Path | str | None = None,
    agent_tribes_path: Path | str | None = None,
    legacy_agent_tags_path: Path | str | None = None,
    global_stored_tribes: tuple[str, ...] = (),
) -> WaitDependencyIndex:
    return WaitDependencyIndex.build(
        project_name,
        projects_root=projects_root,
        agent_tribes_path=agent_tribes_path,
        legacy_agent_tags_path=legacy_agent_tags_path,
        global_stored_tribes=global_stored_tribes,
    )
