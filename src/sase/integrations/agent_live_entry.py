"""Exact artifact-directory lookups of live ``AgentListEntry`` rows.

``sase agent show`` and provider-drain launch observation share this helper so
both surfaces read the same list-view projection. Identity still comes from
``find_named_agent``; this module only hydrates the matching artifact
directory. Exact reads use the Rust ``scan_agent_artifact_dirs`` binding.
Queue rank needs the contextualized ``agent_list_entries()`` snapshot because
a one-row scan cannot order the global runner-slot queue.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

from sase.agent._running_listing_done import done_info_from_record
from sase.agent._running_listing_running import running_info_from_running_record
from sase.core.agent_clan_context import ClanContextKey, clan_context_by_key
from sase.core.agent_scan_facade import scan_agent_artifact_dirs
from sase.core.agent_scan_wire import (
    AgentArtifactRecordWire,
    AgentArtifactScanOptionsWire,
    AgentArtifactScanWire,
    AgentClanContextWire,
)
from sase.core.paths import sase_projects_dir
from sase.core.time import get_timezone
from sase.integrations._agent_list_entry_builder import build_agent_list_entry
from sase.integrations._agent_list_entry_models import AgentListEntry

_EXACT_SCAN_OPTIONS = AgentArtifactScanOptionsWire(
    include_prompt_step_markers=False,
)

UNAVAILABLE_STATUS = "UNAVAILABLE"


def normalize_artifact_dir(path: str | Path) -> str:
    """Return a stable absolute artifact-directory string."""
    return str(Path(path).expanduser().resolve(strict=False))


def live_list_entries_for_dirs(
    artifact_dirs: Iterable[str | Path],
    *,
    contextualize: bool | None = None,
) -> dict[str, AgentListEntry]:
    """Return list entries keyed by normalized artifact directory.

    Missing, unreadable, or unmatched directories are omitted. When
    *contextualize* is true, or is ``None`` and a row requested a runner
    slot, overlay queue rank from one ``agent_list_entries()`` snapshot.
    """
    requested = [normalize_artifact_dir(path) for path in artifact_dirs]
    if not requested:
        return {}
    snapshot = _scan_dirs(requested)
    now = datetime.now(get_timezone())
    clan_contexts = clan_context_by_key(snapshot.clan_context)
    records = _records_by_dir(snapshot.records)
    entries: dict[str, AgentListEntry] = {}
    for directory in requested:
        record = records.get(directory)
        if record is None:
            continue
        entry = _entry_from_record(record, now=now, clan_contexts=clan_contexts)
        if entry is not None:
            entries[directory] = entry
    if not entries:
        return entries
    needs_context = contextualize is True or (
        contextualize is None
        and any(_needs_slot_context(entry) for entry in entries.values())
    )
    if needs_context:
        entries = _overlay_slot_context(entries)
    return entries


def live_list_entry_for_dir(
    artifacts_dir: str | Path,
    *,
    contextualize: bool | None = None,
) -> AgentListEntry | None:
    """Return the list-view entry for one artifact directory, if it exists."""
    directory = normalize_artifact_dir(artifacts_dir)
    found = live_list_entries_for_dirs([directory], contextualize=contextualize)
    return found.get(directory)


def _scan_dirs(artifact_dirs: list[str]) -> AgentArtifactScanWire:
    return scan_agent_artifact_dirs(
        sase_projects_dir(),
        artifact_dirs,
        _EXACT_SCAN_OPTIONS,
    )


def _records_by_dir(
    records: Sequence[AgentArtifactRecordWire],
) -> dict[str, AgentArtifactRecordWire]:
    by_dir: dict[str, AgentArtifactRecordWire] = {}
    for record in records:
        by_dir[normalize_artifact_dir(record.artifact_dir)] = record
    return by_dir


def _entry_from_record(
    record: AgentArtifactRecordWire,
    *,
    now: datetime,
    clan_contexts: Mapping[ClanContextKey, AgentClanContextWire],
) -> AgentListEntry | None:
    info = running_info_from_running_record(
        record,
        now=now,
        workspace_cache={},
        clan_contexts=clan_contexts,
        holder_dirs=None,
    )
    if info is None:
        info = done_info_from_record(record, clan_contexts=clan_contexts)
    if info is None:
        return None
    return build_agent_list_entry(info, record=record, now=now)


def _needs_slot_context(entry: AgentListEntry) -> bool:
    return bool(entry.wait.slot_requested_at)


def _overlay_slot_context(
    entries: dict[str, AgentListEntry],
) -> dict[str, AgentListEntry]:
    from sase.integrations.agent_list_entries import agent_list_entries

    live = {
        normalize_artifact_dir(entry.artifacts_dir): entry
        for entry in agent_list_entries()
        if entry.artifacts_dir
    }
    overlaid = dict(entries)
    for directory, entry in entries.items():
        contextualized = live.get(directory)
        if contextualized is not None:
            overlaid[directory] = contextualized
    return overlaid
