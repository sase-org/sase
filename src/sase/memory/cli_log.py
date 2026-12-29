"""Rich and JSON rendering for ``sase memory log`` summaries."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
from typing import Any

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from sase.core.time import format_local
from sase.memory.legacy_glossary_read_log import (
    GlossaryReadEvent,
    filter_glossary_read_events,
    read_glossary_read_events,
)
from sase.main.init_memory.config import project_memory_name
from sase.memory.read_log import (
    MemoryReadEvent,
    MemoryReadPathSummary,
    memory_read_event_row,
    memory_read_event_targets,
    summarize_memory_reads_by_agent,
)
from sase.memory.target_reads import (
    MemoryReadTarget,
    MemoryTargetReads,
    memory_read_target_for_project,
    query_memory_target_reads,
)
from sase.project_accents import project_accent
from sase.project_display_names import project_display_name_for

_REASON_PREVIEW_WIDTH = 72
_ID_ERROR_MATCH_LIMIT = 5


class _MemoryLogLookupError(ValueError):
    """Raised when a requested memory read event cannot be selected."""


def handle_memory_log_command(
    args: argparse.Namespace, *, console: Console | None = None
) -> None:
    """Render or serialize the reads of one project's memory."""
    path_filter = _normalized_filter(getattr(args, "path", None))
    agent_filter = _normalized_filter(getattr(args, "agent", None))
    read_id = getattr(args, "id", None)
    try:
        target = _log_target(getattr(args, "project", None))
        reads = query_memory_target_reads(
            target, agent_name=agent_filter, path=path_filter
        )
        event = (
            _select_memory_read_event(_all_events(reads), read_id)
            if _normalized_filter(read_id) is not None
            else None
        )
    except (_MemoryLogLookupError, OSError) as exc:
        print(f"sase memory log: {exc}", file=sys.stderr)
        sys.exit(1)

    if event is not None:
        if getattr(args, "json", False):
            _print_json(memory_read_event_row(event))
            return
        _render_memory_log_event(
            event,
            console=console,
            project_name=target.label,
            path_filter=path_filter,
            agent_filter=agent_filter,
        )
        return

    glossary_events = (
        filter_glossary_read_events(
            read_glossary_read_events(project=target.keys[0]),
            agent_name=agent_filter,
        )
        if _include_glossary(args)
        else None
    )
    if getattr(args, "json", False):
        payload = _build_memory_log_summary_payload(
            reads,
            project_name=target.label,
            path_filter=path_filter,
            agent_filter=agent_filter,
        )
        if glossary_events is not None:
            payload.update(_build_memory_log_glossary_payload(glossary_events))
        _print_json(payload)
        return

    (console or Console()).print(
        _build_memory_log_summary_dashboard(
            reads,
            project_name=target.label,
            path_filter=path_filter,
            agent_filter=agent_filter,
            glossary_events=glossary_events,
        )
    )


def _log_target(project_ref: str | None) -> MemoryReadTarget:
    """Return whose memory to report on, by default the current project's."""
    if _normalized_filter(project_ref) is None:
        name = project_memory_name(Path.cwd())
        return replace(memory_read_target_for_project(name), label=name)

    assert project_ref is not None
    target = memory_read_target_for_project(project_ref)
    if target.registered or _has_any_read(target):
        return target
    raise _MemoryLogLookupError(
        f"unknown project: {target.label} (no such project, and no recorded "
        "read of its memory)"
    )


def _has_any_read(target: MemoryReadTarget) -> bool:
    found = query_memory_target_reads(target, summary_only=True)
    return bool(found.summaries or found.outgoing_summaries)


def _all_events(reads: MemoryTargetReads) -> tuple[MemoryReadEvent, ...]:
    """Return every matching event once, whichever table it is counted in."""
    by_id = {read.event.id: read.event for read in (*reads.reads, *reads.outgoing)}
    return tuple(by_id.values())


def _print_json(payload: dict[str, Any]) -> None:
    json.dump(payload, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def _build_memory_log_summary_payload(
    reads: MemoryTargetReads,
    *,
    project_name: str,
    path_filter: str | None = None,
    agent_filter: str | None = None,
) -> dict[str, Any]:
    """Build a deterministic JSON payload for the summary view."""
    return {
        "filters": {"agent": agent_filter, "path": path_filter},
        "other_projects": [asdict(summary) for summary in reads.outgoing_summaries],
        "project": project_name,
        "summary": [asdict(summary) for summary in reads.summaries],
        "total_agents": _agent_count(reads),
        "total_foreign_reads": _foreign_count(reads),
        "total_memory_paths": len(reads.summaries),
        "total_other_project_reads": len(reads.outgoing),
        "total_reads": len(reads.reads),
    }


def _build_memory_log_glossary_payload(
    events: Iterable[GlossaryReadEvent],
) -> dict[str, Any]:
    """Build deterministic legacy glossary-read audit data for inclusive views."""
    event_tuple = tuple(sorted(events, key=lambda event: (event.timestamp, event.id)))
    return {
        "glossary_events": [asdict(event) for event in event_tuple],
        "glossary_summary": {
            "total_events": len(event_tuple),
            "total_terms": len({term for event in event_tuple for term in event.terms}),
        },
    }


def _glossary_events_panel(events: tuple[GlossaryReadEvent, ...]) -> Panel:
    if not events:
        return Panel(
            Text(
                "No legacy glossary read events match the current filters.", style="dim"
            ),
            title="Glossary Read Events (0)",
            border_style="magenta",
        )

    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column("Timestamp", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Terms")
    table.add_column("Reason")

    ordered = sorted(
        events, key=lambda event: (event.timestamp, event.id), reverse=True
    )
    for event in ordered:
        table.add_row(
            format_local(event.timestamp),
            event.agent_name,
            ", ".join(event.terms),
            _reason_preview(event.reason),
        )

    return Panel(
        table,
        title=f"Glossary Read Events ({len(events)})",
        border_style="magenta",
    )


def _build_memory_log_summary_dashboard(
    reads: MemoryTargetReads,
    *,
    project_name: str,
    path_filter: str | None = None,
    agent_filter: str | None = None,
    glossary_events: tuple[GlossaryReadEvent, ...] | None = None,
) -> Group:
    """Build the static Rich dashboard for the memory-read summary."""
    foreign_count = _foreign_count(reads)
    read_label = str(len(reads.reads))
    if foreign_count:
        read_label += f" ({foreign_count} from other projects)"
    panels: list[Panel] = [
        _summary_panel(
            project_name=project_name,
            path_filter=path_filter,
            agent_filter=agent_filter,
            read_label=read_label,
            path_count=len(reads.summaries),
            agent_count=_agent_count(reads),
        ),
        _paths_panel(
            reads.summaries,
            filtered=path_filter is not None or agent_filter is not None,
        ),
    ]
    if reads.outgoing_summaries:
        panels.append(_other_projects_panel(reads.outgoing_summaries))
    if agent_filter is not None:
        panels.append(_agents_panel(tuple(read.event for read in reads.reads)))
    if path_filter is not None or agent_filter is not None:
        panels.append(_events_panel(reads))
    if glossary_events is not None:
        panels.append(_glossary_events_panel(glossary_events))
    return Group(*panels)


def _agent_count(reads: MemoryTargetReads) -> int:
    return len({read.event.agent_name for read in reads.reads})


def _foreign_count(reads: MemoryTargetReads) -> int:
    return sum(read.foreign for read in reads.reads)


def _project_chip(project_key: str) -> Text:
    """Return the ``+name`` chip of one project in its accent colour."""
    accent = project_accent(project_key)
    return Text.assemble(
        ("+", f"dim {accent}"),
        (project_display_name_for(project_key), f"bold {accent}"),
    )


def _summary_panel(
    *,
    project_name: str,
    path_filter: str | None,
    agent_filter: str | None,
    read_label: str,
    path_count: int,
    agent_count: int,
) -> Panel:
    summary = Table.grid(padding=(0, 2))
    summary.add_column(style="bold")
    summary.add_column()
    summary.add_row("Project", project_name)
    summary.add_row("Filters", _filter_label(path_filter, agent_filter))
    summary.add_row("Read events", read_label)
    summary.add_row("Memory paths", str(path_count))
    summary.add_row("Agents", str(agent_count))
    return Panel(summary, title="SASE Memory Read Log", border_style="cyan")


def _paths_panel(
    summaries: tuple[MemoryReadPathSummary, ...], *, filtered: bool
) -> Panel:
    if not summaries:
        message = (
            "No memory read events match the current filters."
            if filtered
            else "No memory read events found."
        )
        return Panel(
            Text(message, style="dim"),
            title="Memory Paths (0)",
            border_style="cyan",
        )

    show_readers = any(summary.foreign_read_count for summary in summaries)
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column("Memory path")
    table.add_column("Reads", justify="right", no_wrap=True)
    if show_readers:
        table.add_column("From other projects")
    table.add_column("Agents", justify="right", no_wrap=True)
    table.add_column("Last read", no_wrap=True)
    table.add_column("Last agent", no_wrap=True)
    table.add_column("Last reason")

    for summary in summaries:
        last_agent = Text(summary.last_agent)
        if summary.last_read_is_foreign:
            last_agent = Text.assemble(
                _project_chip(summary.last_reader_project), " ", last_agent
            )
        table.add_row(
            summary.canonical_path,
            str(summary.read_count),
            *((_foreign_readers_label(summary),) if show_readers else ()),
            str(summary.distinct_agent_count),
            format_local(summary.last_read_at),
            last_agent,
            _reason_preview(summary.last_reason),
        )

    return Panel(
        table,
        title=f"Memory Paths ({len(summaries)})",
        border_style="cyan",
    )


def _foreign_readers_label(summary: MemoryReadPathSummary) -> Text:
    return Text(", ").join(
        Text.assemble(_project_chip(reader.project), f" {reader.read_count}")
        for reader in summary.foreign_readers
    )


def _other_projects_panel(summaries: tuple[MemoryReadPathSummary, ...]) -> Panel:
    """Build the table of other memory this project's own agents read."""
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column("Project", no_wrap=True)
    table.add_column("Memory path")
    table.add_column("Reads", justify="right", no_wrap=True)
    table.add_column("Agents", justify="right", no_wrap=True)
    table.add_column("Last read", no_wrap=True)
    table.add_column("Last agent", no_wrap=True)
    table.add_column("Last reason")
    for summary in summaries:
        table.add_row(
            _project_chip(summary.owner),
            summary.canonical_path,
            str(summary.read_count),
            str(summary.distinct_agent_count),
            format_local(summary.last_read_at),
            summary.last_agent,
            _reason_preview(summary.last_reason),
        )
    return Panel(
        table,
        title=f"Reads of other projects ({len(summaries)})",
        border_style="cyan",
    )


def _agents_panel(events: tuple[MemoryReadEvent, ...]) -> Panel:
    summaries = summarize_memory_reads_by_agent(events)
    if not summaries:
        return Panel(
            Text("No agents match the current filters.", style="dim"),
            title="Agents (0)",
            border_style="cyan",
        )

    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column("Agent")
    table.add_column("Reads", justify="right", no_wrap=True)
    table.add_column("Paths", justify="right", no_wrap=True)
    table.add_column("Last read", no_wrap=True)
    table.add_column("Last path")
    table.add_column("Last reason")

    for summary in summaries:
        table.add_row(
            summary.agent_name,
            str(summary.read_count),
            str(summary.distinct_path_count),
            format_local(summary.last_read_at),
            summary.last_path,
            _reason_preview(summary.last_reason),
        )

    return Panel(
        table,
        title=f"Agents ({len(summaries)})",
        border_style="cyan",
    )


def _events_panel(reads: MemoryTargetReads) -> Panel:
    by_id = {read.event.id: read for read in (*reads.outgoing, *reads.reads)}
    if not by_id:
        return Panel(
            Text(
                "No individual memory read events match the current filters.",
                style="dim",
            ),
            title="Memory Read Events (0)",
            border_style="cyan",
        )

    outgoing_ids = {read.event.id for read in reads.outgoing} - {
        read.event.id for read in reads.reads
    }
    show_reader = any(read.foreign for read in by_id.values())
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column("ID", no_wrap=True)
    table.add_column("Timestamp", no_wrap=True)
    if show_reader:
        table.add_column("Read from", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Memory path")
    table.add_column("Reason")

    ordered = sorted(
        by_id.values(),
        key=lambda read: (read.event.timestamp, read.event.id),
        reverse=True,
    )
    for read in ordered:
        event = read.event
        path = Text(event.canonical_path)
        if event.id in outgoing_ids:
            path = Text.assemble(_project_chip(read.owner), " ", path)
        reader = _project_chip(read.reader_project) if read.foreign else ""
        table.add_row(
            event.id,
            format_local(event.timestamp),
            *((reader,) if show_reader else ()),
            event.agent_name,
            path,
            _reason_preview(event.reason),
        )

    return Panel(
        table,
        title=f"Memory Read Events ({len(ordered)})",
        border_style="cyan",
    )


def _render_memory_log_event(
    event: MemoryReadEvent,
    *,
    console: Console | None = None,
    project_name: str,
    path_filter: str | None = None,
    agent_filter: str | None = None,
) -> None:
    """Print the Rich detail view for one memory-read event."""
    target = console or Console()
    target.print(
        _build_memory_log_event_dashboard(
            event,
            project_name=project_name,
            path_filter=path_filter,
            agent_filter=agent_filter,
        )
    )


def _build_memory_log_event_dashboard(
    event: MemoryReadEvent,
    *,
    project_name: str,
    path_filter: str | None = None,
    agent_filter: str | None = None,
) -> Group:
    return Group(
        _summary_panel(
            project_name=project_name,
            path_filter=path_filter,
            agent_filter=agent_filter,
            read_label="1",
            path_count=_event_path_count(event, path_filter),
            agent_count=1,
        ),
        _event_panel(event),
    )


def _event_path_count(event: MemoryReadEvent, path_filter: str | None) -> int:
    targets = memory_read_event_targets(event)
    return sum(path_filter is None or target == path_filter for target in targets)


def _event_panel(event: MemoryReadEvent) -> Panel:
    detail = Table.grid(padding=(0, 2))
    detail.add_column(style="bold")
    detail.add_column()
    detail.add_row("ID", event.id)
    detail.add_row("Timestamp", format_local(event.timestamp))
    detail.add_row("Project", event.project)
    if event.target_project is not None:
        kind = f" ({event.target_kind})" if event.target_kind else ""
        detail.add_row(
            "Memory of", Text.assemble(_project_chip(event.target_project), kind)
        )
    if event.target_root is not None:
        detail.add_row("Read from checkout", event.target_root)
    detail.add_row("Memory path", event.canonical_path)
    detail.add_row("Resolved path", event.resolved_path)
    detail.add_row("Agent", event.agent_name)
    detail.add_row("Agent source", event.agent_source)
    detail.add_row("Reason", event.reason)
    detail.add_row("CWD", event.cwd)
    detail.add_row("Artifacts dir", event.artifacts_dir or "none")
    detail.add_row("Byte count", str(event.byte_count))
    detail.add_row("Frontmatter stripped", str(event.frontmatter_stripped).lower())
    detail.add_row("Blob OID", event.blob_oid or "none")
    if event.included_blob_oids:
        detail.add_row(
            "Blob OIDs",
            ", ".join(f"{path}={oid}" for path, oid in event.included_blob_oids),
        )
    return Panel(detail, title=f"Memory Read Event {event.id}", border_style="cyan")


def _filter_label(path_filter: str | None, agent_filter: str | None) -> str:
    parts: list[str] = []
    path = _normalized_filter(path_filter)
    agent = _normalized_filter(agent_filter)
    if path is not None:
        parts.append(f"path={path}")
    if agent is not None:
        parts.append(f"agent={agent}")
    return ", ".join(parts) if parts else "none"


def _select_memory_read_event(
    events: tuple[MemoryReadEvent, ...],
    read_id: str | None,
) -> MemoryReadEvent:
    normalized = _normalized_filter(read_id)
    if normalized is None:
        raise _MemoryLogLookupError("memory read id must not be empty")

    exact_matches = tuple(event for event in events if event.id == normalized)
    if len(exact_matches) == 1:
        return exact_matches[0]
    if len(exact_matches) > 1:
        raise _MemoryLogLookupError(f"memory read id is not unique: {normalized}")

    prefix_matches = tuple(event for event in events if event.id.startswith(normalized))
    if len(prefix_matches) == 1:
        return prefix_matches[0]
    if not prefix_matches:
        raise _MemoryLogLookupError(f"unknown memory read id: {normalized}")

    matches = ", ".join(event.id for event in prefix_matches[:_ID_ERROR_MATCH_LIMIT])
    if len(prefix_matches) > _ID_ERROR_MATCH_LIMIT:
        matches += ", ..."
    raise _MemoryLogLookupError(
        f"memory read id prefix is ambiguous: {normalized} (matches: {matches})"
    )


def _include_glossary(args: argparse.Namespace) -> bool:
    return "glossary" in (getattr(args, "include", None) or ())


def _normalized_filter(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _reason_preview(reason: str) -> str:
    one_line = " ".join(reason.split())
    if len(one_line) <= _REASON_PREVIEW_WIDTH:
        return one_line
    return one_line[: _REASON_PREVIEW_WIDTH - 3].rstrip() + "..."
