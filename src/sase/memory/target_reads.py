"""Every read of one project's memory, by any project's agents.

Which reads belong to a project is decided in ``sase-core``. This module
names the project to look up, with every key its logs may sit under, and
turns the core's answer into the shared read models.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from sase.config import CHEZMOI_HOME, get_use_chezmoi
from sase.core.paths import is_valid_sase_project_name, sase_projects_dir
from sase.core.project_lifecycle_wire import ProjectRecordWire, effective_project_name
from sase.core.rust import require_rust_binding
from sase.main.init_memory.config import project_memory_name
from sase.memory._read_log_events import HOME_MEMORY_OWNER
from sase.memory._read_log_models import (
    MemoryReaderCount,
    MemoryReadEvent,
    MemoryReadPathSummary,
)
from sase.memory._read_log_query_facade import (
    memory_event_from_wire,
    require_memory_audit_schema,
)
from sase.project_alias_records import project_alias_map_from_records
from sase.project_aliases import registered_project_records


@dataclass(frozen=True, slots=True)
class MemoryReadTarget:
    """One project whose memory reads can be looked up.

    ``keys`` holds the current project key first, then every other name its
    reads may be filed or addressed under. ``registered`` is false for a name
    no project claims, such as a linked repo that is not a SASE project.
    """

    keys: tuple[str, ...]
    label: str
    home: bool = False
    registered: bool = True


@dataclass(frozen=True, slots=True)
class _MemoryTargetRead:
    """One read, credited to the owner of the ``targets`` it requested."""

    event: MemoryReadEvent
    reader_project: str
    owner: str
    targets: tuple[str, ...]
    foreign: bool


@dataclass(frozen=True, slots=True)
class MemoryTargetReads:
    """Reads of one project's memory, newest first, with per-file summaries.

    The ``outgoing`` pair covers the other direction: reads the project's own
    agents made of memory it does not own.
    """

    reads: tuple[_MemoryTargetRead, ...]
    summaries: tuple[MemoryReadPathSummary, ...]
    outgoing: tuple[_MemoryTargetRead, ...]
    outgoing_summaries: tuple[MemoryReadPathSummary, ...]


def memory_read_target_for_project(ref: str) -> MemoryReadTarget:
    """Return the lookup target for a project key, name, or alias.

    A leading ``+`` is accepted, and ``home`` selects home memory.
    """
    name = ref.strip().removeprefix("+")
    if name.casefold() == HOME_MEMORY_OWNER:
        return home_memory_read_target()
    records = registered_project_records()
    key = _registered_key(name, records)
    record = next((item for item in records if item.project_name == key), None)
    if record is None:
        return MemoryReadTarget(keys=(name,), label=name, registered=False)
    return MemoryReadTarget(
        keys=_project_keys(record, records), label=effective_project_name(record)
    )


def home_memory_read_target() -> MemoryReadTarget:
    """Return the lookup target for home memory.

    Agents run from the home directory, or from its chezmoi source, filed
    their reads under that directory's name.
    """
    roots = [Path.home()]
    if get_use_chezmoi():
        roots.append(Path(CHEZMOI_HOME))
    records = registered_project_records()
    names = [project_memory_name(root) for root in roots]
    return MemoryReadTarget(
        keys=tuple(
            dict.fromkeys(
                (
                    HOME_MEMORY_OWNER,
                    *(name for name in names if _registered_key(name, records) is None),
                )
            )
        ),
        label=HOME_MEMORY_OWNER,
        home=True,
    )


def query_memory_target_reads(
    target: MemoryReadTarget,
    *,
    agent_name: str | None = None,
    path: str | None = None,
    summary_only: bool = False,
) -> MemoryTargetReads:
    """Return every read of *target*'s memory by any project's agents.

    ``summary_only`` leaves the reads out, which is much faster on a long log.
    """
    require_memory_audit_schema()
    raw = require_rust_binding("memory_target_reads_query")(
        str(sase_projects_dir()),
        {
            "keys": list(target.keys),
            "home": target.home,
            "agent_name": agent_name,
            "path": path,
            "summary_only": summary_only,
        },
    )
    if not isinstance(raw, Mapping):
        raise RuntimeError(
            "sase_core_rs returned an incompatible memory target reads result: "
            "expected an object"
        )
    payload = cast(Mapping[str, Any], raw)
    return MemoryTargetReads(
        reads=_reads_from_wire(payload["rows"]),
        summaries=_summaries_from_wire(payload["summaries"]),
        outgoing=_reads_from_wire(payload["outgoing_rows"]),
        outgoing_summaries=_summaries_from_wire(payload["outgoing_summaries"]),
    )


def _registered_key(name: str, records: Sequence[ProjectRecordWire]) -> str | None:
    """Return the key of the project *name* refers to, if one is registered."""
    if any(record.project_name == name for record in records):
        return name
    fold = name.casefold()
    for ref, key in project_alias_map_from_records(records, strict=False).items():
        if ref.casefold() == fold:
            return key
    return next(
        (r.project_name for r in records if r.project_name.casefold() == fold), None
    )


def _project_keys(
    record: ProjectRecordWire, records: Sequence[ProjectRecordWire]
) -> tuple[str, ...]:
    """Return every key *record*'s reads may use, current key first.

    A renamed project keeps its old name as an alias, and its old folder used
    that name in the same provider key shape (``gh_<owner>__<name>``). A key
    that another enabled project uses now is left to that project.
    """
    provider, separator, _name = record.project_name.partition("__")
    names = (effective_project_name(record), *record.aliases)
    old_keys = [f"{provider}__{alias}" for alias in record.aliases if separator]
    taken = {
        ref
        for other in records
        if other.project_name != record.project_name and other.state == "enabled"
        for ref in (other.project_name, effective_project_name(other))
    }
    return tuple(
        dict.fromkeys(
            (
                record.project_name,
                *(
                    key
                    for key in (*names, *old_keys)
                    if is_valid_sase_project_name(key) and key not in taken
                ),
            )
        )
    )


def _reads_from_wire(raw_rows: Any) -> tuple[_MemoryTargetRead, ...]:
    return tuple(
        _MemoryTargetRead(
            event=memory_event_from_wire(raw["event"], row_number=row_number),
            reader_project=raw["log_key"],
            owner=raw["owner"],
            targets=tuple(raw["targets"]),
            foreign=raw["foreign"],
        )
        for row_number, raw in enumerate(raw_rows, start=1)
    )


def _summaries_from_wire(raw_rows: Any) -> tuple[MemoryReadPathSummary, ...]:
    return tuple(
        MemoryReadPathSummary(
            canonical_path=raw["canonical_path"],
            read_count=raw["read_count"],
            distinct_agent_count=raw["distinct_agent_count"],
            last_read_at=raw["last_read_at"],
            last_agent=raw["last_agent"],
            last_reason=raw["last_reason"],
            owner=raw["owner"],
            last_reader_project=raw["last_reader_project"],
            foreign_read_count=raw["foreign_read_count"],
            foreign_readers=tuple(
                MemoryReaderCount(reader["project"], reader["read_count"])
                for reader in raw["foreign_readers"]
            ),
        )
        for raw in raw_rows
    )


__all__ = [
    "MemoryReadTarget",
    "MemoryTargetReads",
    "home_memory_read_target",
    "memory_read_target_for_project",
    "query_memory_target_reads",
]
