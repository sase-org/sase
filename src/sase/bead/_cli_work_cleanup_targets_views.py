"""Owner lookups that bead-work cleanup classifies against."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_wire import AgentArtifactRecordWire


class OwnerRecordLookup(Protocol):
    """Minimal owner view needed to classify one targeted artifact."""

    @property
    def identity(self) -> AgentIdentitySnapshot: ...

    def records_for_agent_name(
        self, name: str
    ) -> tuple[AgentArtifactRecordWire, ...]: ...


@dataclass(frozen=True)
class AgentOwnerView:
    """Indexed agent artifacts used to classify registered owners."""

    records_by_artifact_dir: dict[str, AgentArtifactRecordWire]
    records_by_name_key: dict[str, tuple[AgentArtifactRecordWire, ...]]
    agent_session_members_by_key: dict[str, tuple[AgentArtifactRecordWire, ...]]
    clan_members_by_key: dict[str, tuple[AgentArtifactRecordWire, ...]]
    identity: AgentIdentitySnapshot

    def records_for_agent_name(self, name: str) -> tuple[AgentArtifactRecordWire, ...]:
        from sase.core.agent_identity_facade import current_owner_agent_name_key

        key = current_owner_agent_name_key(name, self.identity)
        return self.records_by_name_key.get(key, ())


def load_agent_owner_view() -> AgentOwnerView:
    """Scan agent artifacts and index them by owner container."""
    from sase.agent.launch_timing import active_launch_timing_recorder
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_facade import scan_agent_artifacts
    from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
    from sase.core.paths import sase_projects_dir

    identity = AgentIdentitySnapshot.current()
    snapshot = scan_agent_artifacts(
        sase_projects_dir(),
        AgentArtifactScanOptionsWire(
            include_prompt_step_markers=False,
            only_workflow_dirs=("ace-run",),
        ),
    )
    timer = active_launch_timing_recorder()
    if timer is not None:
        timer.mark(
            "owner_discovery_counts",
            full_scans=1,
            parsed_source_files=len(snapshot.records),
        )
    return _index_records(snapshot.records, identity)


def refresh_agent_owner_view(view: AgentOwnerView) -> AgentOwnerView:
    """Return *view* as it is now, without reading the agents of the past again.

    A turn whose process is gone never runs again, because the turn that continues
    it has its own directory. Everything else is read again, and so is what is new.
    """
    from sase.core.agent_artifact_paths import iter_agent_artifact_dirs
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_facade import scan_agent_artifact_dirs
    from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
    from sase.core.paths import sase_projects_dir

    known = {
        record.artifact_dir: record for record in view.records_by_artifact_dir.values()
    }
    past: list[AgentArtifactRecordWire] = []
    unsettled: list[str] = []
    for project in sorted(sase_projects_dir().iterdir()):
        if not project.is_dir():
            continue
        for path in map(str, iter_agent_artifact_dirs(project.name)):
            record = known.get(path)
            if record is not None and _is_over(record):
                past.append(record)
            else:
                unsettled.append(path)
    snapshot = scan_agent_artifact_dirs(
        sase_projects_dir(),
        unsettled,
        AgentArtifactScanOptionsWire(include_prompt_step_markers=False),
    )
    return _index_records((*past, *snapshot.records), AgentIdentitySnapshot.current())


def _is_over(record: AgentArtifactRecordWire) -> bool:
    if record.has_done_marker:
        return True
    from sase.agent.process_tree import process_is_running

    pid = None if record.agent_meta is None else record.agent_meta.pid
    return pid is not None and not process_is_running(pid)


def _index_records(
    records: Iterable[AgentArtifactRecordWire], identity: AgentIdentitySnapshot
) -> AgentOwnerView:
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    records_by_artifact_dir: dict[str, AgentArtifactRecordWire] = {}
    records_by_name: dict[str, list[AgentArtifactRecordWire]] = {}
    agent_session_members: dict[str, list[AgentArtifactRecordWire]] = {}
    clan_members: dict[str, list[AgentArtifactRecordWire]] = {}
    for record in records:
        records_by_artifact_dir[normalized_path_key(record.artifact_dir)] = record
        record_name = record_agent_name(record)
        if record_name:
            name_key = current_owner_agent_name_key(record_name, identity)
            records_by_name.setdefault(name_key, []).append(record)
        meta = record.agent_meta
        if meta is None:
            continue
        agent_session_name = meta.agent_session or (
            meta.workflow_name if meta.agent_session_role else None
        )
        if agent_session_name:
            key = current_owner_agent_name_key(agent_session_name, identity)
            agent_session_members.setdefault(key, []).append(record)
        if meta.agent_clan:
            key = current_owner_agent_name_key(meta.agent_clan, identity)
            clan_members.setdefault(key, []).append(record)

    return AgentOwnerView(
        records_by_artifact_dir=records_by_artifact_dir,
        records_by_name_key={
            key: tuple(value) for key, value in records_by_name.items()
        },
        agent_session_members_by_key={
            key: tuple(value) for key, value in agent_session_members.items()
        },
        clan_members_by_key={key: tuple(value) for key, value in clan_members.items()},
        identity=identity,
    )


def lookup_registry_entry_without_rebuild(
    name: str,
    *,
    identity: AgentIdentitySnapshot,
    entries: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    """Resolve one registry entry without rebuilding the index."""
    loaded = entries
    if loaded is None:
        from sase.agent.names._registry_store import read_registry, registry_path

        data = read_registry(registry_path())
        if data is None:
            return None
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, dict):
            return None
        loaded = raw_entries
    from sase.core.agent_identity_facade import (
        current_owner_agent_name_lookup_candidates,
    )

    for candidate in current_owner_agent_name_lookup_candidates(name, identity):
        entry = loaded.get(candidate)
        if isinstance(entry, dict):
            return dict(entry)
    return None


@dataclass(frozen=True)
class TargetedOwnerLookup:
    """Resolve assignee records by scanning at most one artifact directory."""

    identity: AgentIdentitySnapshot

    def records_for_agent_name(self, name: str) -> tuple[AgentArtifactRecordWire, ...]:
        owner = lookup_registry_entry_without_rebuild(name, identity=self.identity)
        if owner is None or owner.get("container_kind"):
            return ()
        artifacts_dir = owner.get("artifacts_dir")
        if not isinstance(artifacts_dir, str) or not artifacts_dir:
            return ()
        from sase.core.agent_scan_facade import scan_agent_artifact_dirs
        from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
        from sase.core.paths import sase_projects_dir

        snapshot = scan_agent_artifact_dirs(
            sase_projects_dir(),
            [artifacts_dir],
            AgentArtifactScanOptionsWire(include_prompt_step_markers=False),
        )
        return tuple(snapshot.records)


def normalized_path_key(value: object) -> str:
    return str(Path(str(value)).expanduser().resolve(strict=False))


def record_agent_name(record: AgentArtifactRecordWire) -> str | None:
    meta = getattr(record, "agent_meta", None)
    value = getattr(meta, "name", None)
    return value if isinstance(value, str) and value else None
