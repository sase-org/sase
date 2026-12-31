"""Aggregate detail rendering for synthetic agent-clan rows."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from rich.text import Text

from ...models._agent_clan import clan_member_counts
from ...models._agent_clan_sections import (
    ClanAgentIdentity,
    ClanDiskSection,
    ClanSectionSnapshot,
    aggregate_clan_in_memory,
    clan_section_member_rows,
)
from ...models.agent import Agent, AgentType
from ...models.fold_scale import CLAN_FOLD_SCALE, effective_fold_level
from ...models.fold_state import FoldLevel
from .._agent_list_styling import _CLAN_IDENTITY_COLOR
from ._agent_display_clan_identity import (
    append_clan_identity_fields,
    build_clan_compact_lines,
)
from ._agent_display_clan_roster import (
    CLAN_NEIGHBORS_IDENTITY_COLOR,
    CLAN_NEIGHBORS_ROSTER_TITLE,
    CLAN_NEIGHBORS_SECTION_ID,
    clan_neighbor_roster_entries,
    clan_roster_entries,
    clan_roster_title_suffix,
    agent_session_children,
    agent_session_rows,
    ordered_clan_members,
)
from ._agent_clan_summary_text import clan_summary_text
from ._agent_display_clan_sections import (
    append_context_section,
    append_errors_section,
    append_slow_tool_calls_section,
    append_text_section,
    append_variables_section,
    disk_section_loaded,
    minimal_context_lanes,
)
from ._agent_display_state import HeaderHintState
from ._container_hint_text import (
    container_hint_path_resolver,
    container_text_with_file_hints,
)
from ._file_path_hints import has_file_path, resolve_agent_workspace_dir
from ._fold_language import append_scanning_tail
from ._helpers import append_kind_header
from ._hint_caps import HintContentBudget
from ._identity_header import (
    IdentityHeader,
    shift_document_ranges,
    strip_leading_document_chrome,
)
from ._agent_display_header_renderable import AgentHeaderRenderable
from ._member_roster import (
    MemberJumpMap,
    MemberJumpNumbering,
    append_member_roster,
    merged_member_jump_map,
)

if TYPE_CHECKING:
    from ._agent_display_header_renderable import ResponsiveHeaderSection
    from ._output_variable_layout import VariableBlockRange

_DISK_SECTION_IDS: dict[str, ClanDiskSection] = {
    "replies": "replies",
    "context": "context",
    "slow-tool-calls": "slow-tool-calls",
    "prompts": "prompts",
}


def _effective_fold_level(
    section_id: str,
    panel_level: FoldLevel,
    overrides: Mapping[str, FoldLevel],
) -> FoldLevel:
    return effective_fold_level(
        overrides.get(section_id, panel_level),
        CLAN_FOLD_SCALE,
    )


def clan_disk_sections_for_fold_state(
    panel_level: FoldLevel,
    overrides: Mapping[str, FoldLevel] | None = None,
) -> frozenset[ClanDiskSection]:
    """Return sections needed to discover presence or render open bodies.

    Even a collapsed clan summary needs one off-thread enrichment pass to
    distinguish represented disk-backed sections from known-empty ones.  The
    first paint remains pure: unknown sections stay hidden behind the shared
    scanning tail while the existing worker populates the mtime-keyed cache.
    """
    del panel_level, overrides
    return frozenset(_DISK_SECTION_IDS.values())


def panel_fold_state_from_widget(
    widget: object,
) -> tuple[FoldLevel, Mapping[str, FoldLevel]]:
    """Read shared detail-panel fold state without coupling renderers to App."""
    try:
        app = widget.app  # type: ignore[attr-defined]
    except Exception:
        return FoldLevel.COLLAPSED, {}
    panel_level = getattr(app, "panel_fold_level", FoldLevel.COLLAPSED)
    if not isinstance(panel_level, FoldLevel):
        panel_level = FoldLevel.COLLAPSED
    manager = getattr(app, "_panel_fold_overrides", None)
    snapshot = getattr(manager, "snapshot", None)
    overrides = snapshot() if callable(snapshot) else {}
    return panel_level, overrides


# Compatibility name retained for callers and tests from the clan-only era.
clan_fold_state_from_widget = panel_fold_state_from_widget


def build_clan_detail_text(
    agent: Agent,
    *,
    hint_state: HeaderHintState | None = None,
    now: datetime | None = None,
    unread_ids: Collection[tuple[AgentType, str, str | None]] = (),
    snapshot: ClanSectionSnapshot | None = None,
    fold_level: FoldLevel = FoldLevel.COLLAPSED,
    section_fold_overrides: Mapping[str, FoldLevel] | None = None,
    member_jump_map_publisher: Callable[[MemberJumpMap], None] | None = None,
    detach_identity: bool = False,
    clan_neighbor_agents: tuple[Agent, ...] | None = None,
) -> Text | AgentHeaderRenderable:
    """Build a fold-aware clan detail document without filesystem access."""
    fold_level = effective_fold_level(fold_level, CLAN_FOLD_SCALE)
    snapshot = snapshot or ClanSectionSnapshot(
        in_memory=aggregate_clan_in_memory(agent)
    )
    overrides = section_fold_overrides or {}
    hint_budget = HintContentBudget() if hint_state is not None else None
    hint_path_resolver = (
        container_hint_path_resolver(
            snapshot.disk.hint_paths if snapshot.disk is not None else {}
        )
        if hint_state is not None
        else None
    )
    member_hint_workspace = (
        _clan_member_hint_workspace_resolver(
            agent,
            hint_state=hint_state,
        )
        if hint_state is not None
        else None
    )
    members = ordered_clan_members(agent)
    agent_session_members = tuple(
        member for member in members if agent_session_children(member)
    )
    agent_count = sum(
        max(1, len(agent_session_rows(member, agent_session_children(member))))
        if agent_session_children(member)
        else 1
        for member in members
    )

    counts = clan_member_counts(agent, unread_ids)
    agent_session_count = len(agent_session_members)

    identity_ranges: dict[str, tuple[int, int]] = {}
    if detach_identity:
        identity_text = Text()
        queue_section = append_clan_identity_fields(
            identity_text,
            agent,
            counts=counts,
            agent_count=agent_count,
            agent_session_count=agent_session_count,
            fold_level=fold_level,
            now=now,
            responsive_ranges=identity_ranges,
        )
        body = Text()
    else:
        text = Text()
        append_kind_header(text, "CLAN", _CLAN_IDENTITY_COLOR)
        queue_section = append_clan_identity_fields(
            text,
            agent,
            counts=counts,
            agent_count=agent_count,
            agent_session_count=agent_session_count,
            fold_level=fold_level,
            now=now,
            responsive_ranges=identity_ranges,
        )
        body = text
    identity_sections: list[tuple[int, int, ResponsiveHeaderSection]] = []
    if queue_section is not None:
        identity_sections = [
            (start, end, queue_section) for start, end in identity_ranges.values()
        ]

    roster_entries = clan_roster_entries(
        agent,
        members,
        now=now,
        digests=snapshot.in_memory.members,
    )
    neighbor_agents = clan_neighbor_agents or ()
    neighbor_entries = (
        clan_neighbor_roster_entries(neighbor_agents, now=now)
        if neighbor_agents
        else ()
    )
    focus = getattr(agent, "failure_focus", None)
    if focus is not None:
        from ...models.failure_focus import failure_has_structured_causes
        from ._agent_failure_callout import (
            append_failure_callout,
            format_failure_where_clan,
        )

        if not failure_has_structured_causes(focus):
            focus = None
    if focus is not None:
        total = len(roster_entries) + len(neighbor_entries)
        width = 1 if total <= 10 else 2
        jump_number: str | None = None
        member_label = getattr(focus, "member_label", None)
        if member_label is not None:
            for index, entry in enumerate(roster_entries):
                if entry.label == member_label:
                    jump_number = f"{index:0{width}d}"
                    break
        append_failure_callout(
            body,
            focus,
            where=format_failure_where_clan(agent, focus),
            jump_number=jump_number,
        )

    # Deferred so the clan-wave modules stay off the TUI startup import path;
    # after first use this is only a ``sys.modules`` hit.
    from ._agent_display_clan_waves import append_clan_waves_section

    append_clan_waves_section(
        body,
        agent,
        level=_effective_fold_level("waves", fold_level, overrides),
    )

    roster_text: Text | None = Text() if detach_identity else None
    roster_dest = roster_text if roster_text is not None else body
    document_numbering = MemberJumpNumbering(
        total=len(roster_entries) + len(neighbor_entries)
    )
    members_map = append_member_roster(
        roster_dest,
        container_identity=agent.identity,
        entries=roster_entries,
        title="CLAN MEMBERS",
        accent=_CLAN_IDENTITY_COLOR,
        panel_level=fold_level,
        section_fold_overrides=overrides,
        fold_scale=CLAN_FOLD_SCALE,
        numbering=document_numbering,
        title_suffix=clan_roster_title_suffix(agent),
    )
    neighbors_map = None
    if neighbor_entries:
        neighbors_map = append_member_roster(
            roster_dest,
            container_identity=agent.identity,
            entries=neighbor_entries,
            title=CLAN_NEIGHBORS_ROSTER_TITLE,
            accent=CLAN_NEIGHBORS_IDENTITY_COLOR,
            panel_level=fold_level,
            section_fold_overrides=overrides,
            fold_scale=CLAN_FOLD_SCALE,
            section_id=CLAN_NEIGHBORS_SECTION_ID,
            member_anchor_prefix="clan-neighbor:",
            numbering=document_numbering,
            hidden_tail_label="clan neighbors",
            target_role="clan_neighbor",
        )
    jump_map = merged_member_jump_map(agent.identity, members_map, neighbors_map)
    if member_jump_map_publisher is not None:
        member_jump_map_publisher(jump_map)

    if agent.clan_summary:
        body.append("\n")
        summary = clan_summary_text(agent)
        if hint_state is not None:
            hint_state.workspace_dir = _clan_hint_workspace(agent)
            summary = container_text_with_file_hints(
                summary,
                hint_state,
                workspace_dir=hint_state.workspace_dir,
                budget=hint_budget,
                path_resolver=hint_path_resolver,
            )
        body.append_text(summary)
        body.append("\n\n")

    errors = snapshot.in_memory.errors
    if errors:
        append_errors_section(
            body,
            errors,
            level=_effective_fold_level("errors", fold_level, overrides),
            hint_state=hint_state,
            hint_budget=hint_budget,
            member_hint_workspace=member_hint_workspace,
        )

    variable_ranges: list[VariableBlockRange] = []
    output_variables = snapshot.in_memory.output_variables
    if output_variables:
        append_variables_section(
            body,
            output_variables,
            title="OUTPUT VARIABLES",
            section_id="output-variables",
            level=_effective_fold_level(
                "output-variables",
                fold_level,
                overrides,
            ),
            ranges=variable_ranges,
            hint_state=hint_state,
            hint_budget=hint_budget,
            member_hint_workspace=member_hint_workspace,
        )

    workflow_variables = snapshot.in_memory.workflow_variables
    if workflow_variables:
        append_variables_section(
            body,
            workflow_variables,
            title="WORKFLOW VARIABLES",
            section_id="workflow-variables",
            level=_effective_fold_level(
                "workflow-variables",
                fold_level,
                overrides,
            ),
            ranges=variable_ranges,
            hint_state=hint_state,
            hint_budget=hint_budget,
            member_hint_workspace=member_hint_workspace,
        )

    required_disk_sections = clan_disk_sections_for_fold_state(
        fold_level,
        overrides,
    )
    disk = snapshot.disk

    replies = disk.replies if disk is not None else ()
    if replies and disk_section_loaded(snapshot, "replies"):
        append_text_section(
            body,
            replies,
            title="REPLIES",
            section_id="replies",
            level=_effective_fold_level("replies", fold_level, overrides),
            hint_state=hint_state,
            hint_budget=hint_budget,
            member_hint_workspace=member_hint_workspace,
        )

    context_loaded = disk_section_loaded(snapshot, "context")
    context_lanes = (
        disk.context_lanes
        if disk is not None and context_loaded
        else minimal_context_lanes(snapshot, agent)
    )
    if context_lanes:
        context_level = _effective_fold_level("context", fold_level, overrides)
        if (
            hint_state is not None
            and context_level == FoldLevel.FULLY_EXPANDED
            and hint_state.workspace_dir is None
        ):
            hint_state.workspace_dir = _clan_hint_workspace(agent)
        append_context_section(
            body,
            context_lanes,
            level=context_level,
            count_known=context_loaded,
            hint_state=hint_state,
            member_workspaces=(
                _clan_member_hint_workspaces(agent, snapshot)
                if hint_state is not None and context_level == FoldLevel.FULLY_EXPANDED
                else None
            ),
            fallback_workspace=(
                hint_state.workspace_dir if hint_state is not None else None
            ),
        )

    slow_tool_calls = disk.slow_tool_calls if disk is not None else ()
    if slow_tool_calls and disk_section_loaded(snapshot, "slow-tool-calls"):
        append_slow_tool_calls_section(
            body,
            slow_tool_calls,
            level=_effective_fold_level(
                "slow-tool-calls",
                fold_level,
                overrides,
            ),
            hint_state=hint_state,
        )

    prompts = disk.prompts if disk is not None else ()
    if prompts and disk_section_loaded(snapshot, "prompts"):
        append_text_section(
            body,
            prompts,
            title="PROMPTS",
            section_id="prompts",
            level=_effective_fold_level("prompts", fold_level, overrides),
            hint_state=hint_state,
            hint_budget=hint_budget,
            member_hint_workspace=member_hint_workspace,
        )
    loaded_disk_sections = disk.loaded_sections if disk is not None else frozenset()
    if snapshot.loading_sections.intersection(required_disk_sections) or not (
        required_disk_sections.issubset(loaded_disk_sections)
    ):
        append_scanning_tail(body)
    if detach_identity:
        stripped_body, removed_chars = strip_leading_document_chrome(body)
        carrier = AgentHeaderRenderable(
            stripped_body,
            shift_document_ranges(variable_ranges, removed_chars),
            identity_header=IdentityHeader(
                kind_label="CLAN",
                accent=_CLAN_IDENTITY_COLOR,
                expanded=(
                    AgentHeaderRenderable(identity_text, tuple(identity_sections))
                    if identity_sections
                    else identity_text
                ),
                compact=build_clan_compact_lines(
                    agent=agent,
                    counts=counts,
                    agent_count=agent_count,
                    agent_session_count=agent_session_count,
                    fold_level=fold_level,
                    now=now,
                ),
            ),
        )
        if hint_state is None and (jump_map.targets or jump_map.sections):
            from ._member_roster import detached_roster_text

            roster = (
                detached_roster_text(roster_text) if roster_text is not None else None
            )
            carrier.with_member_jump_map(jump_map, roster=roster)
        return carrier
    # The identity block comes first, so its ranges already precede the variables.
    if identity_sections or variable_ranges:
        return AgentHeaderRenderable(body, (*identity_sections, *variable_ranges))
    return body


def _clan_hint_workspace(agent: Agent) -> str | None:
    """Resolve the first real clan member workspace for summary paths."""
    for member in clan_section_member_rows(agent):
        if not member.workspace_dir and not (
            member.effective_workspace_num is not None
            and member.effective_workspace_num > 0
        ):
            continue
        return resolve_agent_workspace_dir(
            member.effective_workspace_num,
            member.project_file,
            member.workspace_dir,
        )
    return None


def _clan_member_hint_workspace_resolver(
    agent: Agent,
    *,
    hint_state: HeaderHintState,
) -> Callable[[ClanAgentIdentity, str], str | None]:
    """Resolve and cache member-local workspaces only for path-bearing text."""
    members = {member.identity: member for member in clan_section_member_rows(agent)}
    resolved: dict[ClanAgentIdentity, str | None] = {}

    def resolve(identity: ClanAgentIdentity, content: str) -> str | None:
        if not has_file_path(content):
            return hint_state.workspace_dir
        if identity not in resolved:
            member = members.get(identity)
            member_workspace = (
                resolve_agent_workspace_dir(
                    member.effective_workspace_num,
                    member.project_file,
                    member.workspace_dir,
                )
                if member is not None
                else None
            )
            if member_workspace is None and hint_state.workspace_dir is None:
                hint_state.workspace_dir = _clan_hint_workspace(agent)
            resolved[identity] = member_workspace or hint_state.workspace_dir
        return resolved[identity]

    return resolve


def _clan_member_hint_workspaces(
    agent: Agent,
    snapshot: ClanSectionSnapshot,
) -> dict[str, str | None]:
    """Resolve context member labels to their owning primary workspaces."""
    labels = {member.identity: member.label for member in snapshot.in_memory.members}
    return {
        labels[row.identity]: resolve_agent_workspace_dir(
            row.effective_workspace_num,
            row.project_file,
            row.workspace_dir,
        )
        for row in clan_section_member_rows(agent)
        if row.identity in labels
    }


__all__ = [
    "build_clan_detail_text",
    "clan_disk_sections_for_fold_state",
    "clan_fold_state_from_widget",
    "panel_fold_state_from_widget",
]
