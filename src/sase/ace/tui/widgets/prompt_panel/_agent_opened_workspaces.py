"""Agent-specific WORKSPACES context section helpers for the prompt panel."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text

from sase.ace.tui.opened_workspaces import OpenedWorkspaceDisplayEvent
from sase.project_display_names import (
    cached_project_display_snapshot,
    project_display_snapshot_is_warm,
)
from sase.project_tags.catalog import peek_project_tag_catalog

from ._agent_commits import agent_commit_groups
from ._agent_context_common import (
    COLOR_EMPTY,
    COLOR_EXTERNAL_REPO_GLYPH,
    COLOR_EXTERNAL_REPO_NAME,
    COLOR_SUMMARY,
    COLOR_TRUNCATION,
    COLOR_WORKSPACE_GLYPH,
    COLOR_WORKSPACE_MEMORY_READ,
    COLOR_WORKSPACE_MEMORY_UNREAD,
    COLOR_WORKSPACE_MEMORY_UNREAD_CHANGED,
    COLOR_WORKSPACE_NAME,
    COLOR_WORKSPACE_OBSERVED,
    COLOR_WORKSPACE_PATH,
    COLOR_WORKSPACE_SUBHEADER,
    EXTERNAL_REPO_GLYPH,
    WORKSPACE_GLYPH,
    WORKSPACE_PATH_CONNECTOR,
    append_context_lane_header,
    append_context_reason,
    append_lane_row,
    count_phrase,
    format_local_hhmm,
    normalize_context_display,
    truncate_display,
)
from ._agent_deltas import visible_agent_linked_delta_groups

if TYPE_CHECKING:
    from sase.ace.tui.memory_reads import MemoryReadDisplayEvent
    from sase.ace.tui.models.agent import Agent
    from sase.ace.tui.widgets.file_panel._linked_deltas import LinkedDeltaGroup
    from sase.memory.read_log import MemoryReadEvent

MAX_VISIBLE_OPENED_WORKSPACES = 5
WORKSPACE_NAME_LIMIT = 48
WORKSPACE_PATH_LIMIT = 64


@dataclass(frozen=True)
class _WorkspaceMemoryMarker:
    """Display-only memory-read status appended to one prompted workspace row."""

    text: str
    style: str


def _workspace_path_display(workspace_dir: str) -> str:
    display = normalize_context_display(workspace_dir)
    if len(display) <= WORKSPACE_PATH_LIMIT:
        return display
    name = Path(display).name
    compact = f"…/{name}" if name else "…"
    return truncate_display(compact, WORKSPACE_PATH_LIMIT)


def _norm_path(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    return os.path.normcase(
        os.path.normpath(os.path.abspath(os.path.expanduser(value.strip())))
    )


def _path_is_same_or_inside(child: str | None, parent: str | None) -> bool:
    if child is None or parent is None:
        return False
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        return False


def _workspace_project_identities(
    event: OpenedWorkspaceDisplayEvent,
) -> frozenset[str]:
    """Return casefolded project keys and display names for *event* (no disk I/O)."""
    names: set[str] = set()
    for raw in (event.name, event.memory_target_project):
        if raw and raw.strip():
            names.add(raw.strip().casefold())

    catalog = peek_project_tag_catalog()
    if catalog is not None:
        for target in catalog.targets:
            key = target.key.strip().casefold()
            display = target.name.strip().casefold()
            if key in names or display in names:
                if key:
                    names.add(key)
                if display:
                    names.add(display)

    if project_display_snapshot_is_warm():
        snapshot = cached_project_display_snapshot()
        for key, display in snapshot.items():
            key_cf = key.strip().casefold()
            display_cf = display.strip().casefold()
            if key_cf in names or display_cf in names:
                if key_cf:
                    names.add(key_cf)
                if display_cf:
                    names.add(display_cf)

    return frozenset(names)


def _read_matches_workspace(
    read: MemoryReadEvent,
    *,
    workspace_dir: str | None,
    project_identities: frozenset[str],
) -> bool:
    """Whether *read* came from *workspace_dir* or one of *project_identities*."""
    if workspace_dir is not None:
        if _path_is_same_or_inside(_norm_path(read.target_root), workspace_dir):
            return True
        if (
            read.resolved_path
            and _path_is_same_or_inside(_norm_path(read.resolved_path), workspace_dir)
            and not _is_home_only_read(read)
        ):
            return True
    if (
        read.target_project
        and read.target_project.strip().casefold() in project_identities
    ):
        return True
    return False


def _is_home_only_read(read: MemoryReadEvent) -> bool:
    if not read.scope_origin:
        return False
    return all(origin == "home" for _path, origin in read.scope_origin)


def _workspace_was_changed(
    event: OpenedWorkspaceDisplayEvent,
    *,
    workspace_dir: str | None,
    project_identities: frozenset[str],
    agent: Agent | None,
    linked_delta_groups: tuple[LinkedDeltaGroup, ...],
) -> bool:
    """Return whether the run modified *event*'s repository (in-memory only)."""
    if event.observed:
        return False

    for group in visible_agent_linked_delta_groups(linked_delta_groups):
        if _path_is_same_or_inside(_norm_path(group.workspace_dir), workspace_dir):
            return True
        if (
            group.kind == event.kind
            and group.repo_name.strip().casefold() in project_identities
        ):
            return True

    if agent is None:
        return False

    for member in (agent, *agent.followup_agents):
        for commit_group in agent_commit_groups(member):
            if commit_group.repo_kind == "primary" or not commit_group.commits:
                continue
            for commit in commit_group.commits:
                if _path_is_same_or_inside(
                    _norm_path(commit.view_spec.cwd), workspace_dir
                ):
                    return True
            if commit_group.repo_name.strip().casefold() in project_identities:
                return True
    return False


def _resolve_workspace_memory_marker(
    event: OpenedWorkspaceDisplayEvent,
    *,
    memory_reads: tuple[MemoryReadDisplayEvent, ...],
    memory_reads_ready: bool,
    agent: Agent | None,
    linked_delta_groups: tuple[LinkedDeltaGroup, ...],
) -> _WorkspaceMemoryMarker | None:
    """Compute the memory-read status marker for one opened workspace row."""
    if not event.memory_prompted or not memory_reads_ready:
        return None

    workspace_dir = _norm_path(event.workspace_dir)
    project_identities = _workspace_project_identities(event)

    matches = [
        item.event
        for item in memory_reads
        if _read_matches_workspace(
            item.event,
            workspace_dir=workspace_dir,
            project_identities=project_identities,
        )
    ]
    if matches:
        earliest = min(
            matches,
            key=lambda read: (read.timestamp == "", read.timestamp),
        )
        return _WorkspaceMemoryMarker(
            text=f"memory read {format_local_hhmm(earliest.timestamp)}",
            style=COLOR_WORKSPACE_MEMORY_READ,
        )

    from sase.ace.tui.memory_reads import MAX_KEPT_READS

    if len(memory_reads) >= MAX_KEPT_READS:
        return None

    changed = _workspace_was_changed(
        event,
        workspace_dir=workspace_dir,
        project_identities=project_identities,
        agent=agent,
        linked_delta_groups=linked_delta_groups,
    )
    return _WorkspaceMemoryMarker(
        text="memory not read",
        style=(
            COLOR_WORKSPACE_MEMORY_UNREAD_CHANGED
            if changed
            else COLOR_WORKSPACE_MEMORY_UNREAD
        ),
    )


def append_agent_opened_workspaces_section(
    text: Text,
    *,
    events: tuple[OpenedWorkspaceDisplayEvent, ...] = (),
    memory_reads: tuple[MemoryReadDisplayEvent, ...] = (),
    memory_reads_ready: bool = True,
    agent: Agent | None = None,
    linked_delta_groups: tuple[LinkedDeltaGroup, ...] = (),
    show_empty: bool = False,
) -> None:
    """Append a WORKSPACES sub-section listing opened linked workspaces."""
    if not events:
        if show_empty:
            append_context_lane_header(
                text,
                "WORKSPACES",
                label_style=COLOR_WORKSPACE_SUBHEADER,
                details="none recorded",
                details_style=COLOR_EMPTY,
            )
        return

    distinct_repos = len({item.name for item in events})
    distinct_agents = len({item.agent_label for item in events if item.agent_label})
    details = (
        f"{count_phrase(len(events), 'open')} · {count_phrase(distinct_repos, 'repo')}"
    )
    if distinct_agents > 1:
        details += f" · {count_phrase(distinct_agents, 'agent')}"
    append_context_lane_header(
        text,
        "WORKSPACES",
        label_style=COLOR_WORKSPACE_SUBHEADER,
        details=details,
    )

    visible = events[:MAX_VISIBLE_OPENED_WORKSPACES]
    show_role_column = any(item.agent_label for item in visible)
    for event in visible:
        external = event.kind == "external"
        reason_indent = append_lane_row(
            text,
            timestamp=event.opened_at,
            glyph=EXTERNAL_REPO_GLYPH if external else WORKSPACE_GLYPH,
            glyph_style=(
                COLOR_EXTERNAL_REPO_GLYPH if external else COLOR_WORKSPACE_GLYPH
            ),
            primary=truncate_display(event.name, WORKSPACE_NAME_LIMIT),
            primary_style=(
                COLOR_EXTERNAL_REPO_NAME if external else COLOR_WORKSPACE_NAME
            ),
            role_label=event.agent_label,
            show_role_column=show_role_column,
        )
        path_display = _workspace_path_display(event.workspace_dir)
        if path_display:
            text.append(
                f"  {WORKSPACE_PATH_CONNECTOR} {path_display}",
                style=COLOR_WORKSPACE_PATH,
            )
        if event.observed_badge:
            text.append(f" · {event.observed_badge}", style=COLOR_WORKSPACE_OBSERVED)
        memory_marker = _resolve_workspace_memory_marker(
            event,
            memory_reads=memory_reads,
            memory_reads_ready=memory_reads_ready,
            agent=agent,
            linked_delta_groups=linked_delta_groups,
        )
        if memory_marker is not None:
            separator = " · " if (path_display or event.observed_badge) else "  "
            text.append(separator, style=COLOR_SUMMARY)
            text.append(memory_marker.text, style=memory_marker.style)
        text.append("\n")
        append_context_reason(text, event.reason, indent=reason_indent)

    overflow = len(events) - len(visible)
    if overflow > 0:
        earliest = events[-1]
        text.append(
            f"  + {overflow} more · {format_local_hhmm(earliest.opened_at)} earliest\n",
            style=COLOR_TRUNCATION,
        )
