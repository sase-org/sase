"""Leading chrome for one agent-list row.

Owns the gutter, marks, type/provider badges, and left-side title that
precede the status parenthetical in :func:`format_agent_option`.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING

from rich.text import Text

from sase.ace.tui.widgets.update_accents import UPDATE_RECOVERY_GLYPH

from ..models._agent_tree import agent_is_tree_child, agent_tree_depth, agent_tree_title
from ..models.agent import Agent, AgentType
from ..models.tribe_display import (
    TRIBE_IDENTITY_FALLBACK_COLOR,
    compose_tribe_identity_style,
)
from ..provider_styles import provider_emoji_badge
from ._agent_list_helpers import ordered_row_providers
from ._agent_list_render_layout import render_tier_gutter
from ._clan_project_label import append_clan_project_label

if TYPE_CHECKING:
    from ._clan_wave_gutter import ClanWaveGutter
from ._agent_list_render_rail import (
    gate_glyph_style as _gate_glyph_style,
    monitor_glyph_style as _monitor_glyph_style,
    row_kind_glyph,
)
from ._agent_list_styling import (
    _AGENT_TYPE_COLORS,
    _APPROVE_ICON,
    _CHILD_INDENT,
    _HIDDEN_ICON,
    _MONITOR_ROW_STYLE,
    _NAMED_PROC_ROW_STYLE,
    _REVERTED_GLYPH,
    _REVERTED_GLYPH_STYLE,
    _STEP_TYPE_COLORS,
    _TREE_DEPTH_COLORS,
    _TREE_GUIDE,
)


def _should_render_provider_badge(agent: Agent) -> bool:
    return not (agent.is_child_row and not agent.is_agent_entry)


def _should_render_reverted_badge(agent: Agent) -> bool:
    return agent.reverted and not agent_is_tree_child(agent)


def _is_early_top_level_kind(agent: Agent) -> bool:
    """Return whether *agent*'s top-level kind glyph renders early.

    Monitor, gate, and named-proc rows lead the row (as they did before
    55e4bf73b). The top-level type badge (e.g. workflow ``≡``) instead
    renders later, after the hidden icon, retry badge, and machine chip —
    where the old ``_TYPE_GLYPHS`` badge sat.
    """
    return agent.is_monitor or agent.is_gate or agent.is_named_proc


def _is_indented_member_turn(agent: Agent) -> bool:
    """Return whether *agent* is a turn nested under an already-chipped node.

    Session and clan containers still carry a host chip even when they nest
    under another container. Member turns (session children, workflow
    steps, monitors, gates, procs) do not repeat the parent's chip.
    """
    if agent.is_clan_container or agent.is_agent_session_container_row:
        return False
    if not agent_is_tree_child(agent):
        return False
    return (
        agent.is_child_row or agent.is_monitor or agent.is_gate or agent.is_named_proc
    )


def _append_machine_chip(text: Text, agent: Agent) -> None:
    alias = agent.fleet_origin_alias
    if not alias or _is_indented_member_turn(agent):
        return
    text.append(f"{alias} ", style="bold #5FD7FF")


def _tree_depth_style(depth: int, *, is_selected: bool) -> str:
    """Return the Rich style for a tree connector at one-based *depth*."""
    color = _TREE_DEPTH_COLORS[(depth - 1) % len(_TREE_DEPTH_COLORS)]
    return f"bold {color}" if is_selected else color


def _append_tree_indent(
    text: Text,
    depth: int,
    *,
    is_selected: bool,
    wave_gutter: "ClanWaveGutter | None" = None,
) -> None:
    """Append a depth-aware branch using the existing child-row footprint.

    Leading spacing, each ancestor guide, and the terminal branch are
    separate spans so a connector keeps the color of the level it represents.
    """
    # Deferred so the clan-wave modules stay off the TUI startup import path;
    # after first use this is only a ``sys.modules`` hit.
    from ._clan_wave_presentation import WAVE_LANE_GLYPH, wave_connector_style

    if depth <= 0:
        return
    if depth == 1 and wave_gutter is not None and wave_gutter.bracket is not None:
        label = wave_gutter.label or ""
        text.append(label.rjust(2), style=_wave_label_style(wave_gutter))
        text.append(" ")
        text.append(
            wave_gutter.bracket,
            style=wave_connector_style(is_selected=is_selected),
        )
        text.append(" ")
        return
    if depth > 1 and wave_gutter is not None and wave_gutter.lane is not None:
        if wave_gutter.lane:
            text.append(
                f"   {WAVE_LANE_GLYPH} ",
                style=wave_connector_style(is_selected=is_selected),
            )
        else:
            text.append(" " * 5)
        for ancestor_depth in range(2, depth):
            text.append(
                _TREE_GUIDE,
                style=_tree_depth_style(ancestor_depth, is_selected=is_selected),
            )
        text.append(
            _CHILD_INDENT.lstrip(),
            style=_tree_depth_style(depth, is_selected=is_selected),
        )
        return
    text.append("  ")
    for ancestor_depth in range(1, depth):
        text.append(
            _TREE_GUIDE,
            style=_tree_depth_style(ancestor_depth, is_selected=is_selected),
        )
    text.append(
        _CHILD_INDENT.lstrip(),
        style=_tree_depth_style(depth, is_selected=is_selected),
    )


def tribe_style(
    tribe: str,
    tribe_colors: Mapping[str, str] | None,
) -> str:
    """Return the bold identity style for a ``@tribe`` annotation."""
    color = (
        tribe_colors.get(tribe, TRIBE_IDENTITY_FALLBACK_COLOR)
        if tribe_colors is not None
        else TRIBE_IDENTITY_FALLBACK_COLOR
    )
    return compose_tribe_identity_style(color, bold=True)


def append_agent_row_prefix(
    agent: Agent,
    *,
    is_selected: bool,
    is_expanded: bool = False,
    is_marked: bool = False,
    hint_char: str | None = None,
    tribe_label: str | None = None,
    tribe_colors: Mapping[str, str] | None = None,
    tier_styles: tuple[str, ...] = (),
    show_machine_chip: bool = False,
    tab_chip: tuple[str, str] | None = None,
    clan_projects: tuple[str, ...] = (),
    clan_wave_gutter: "ClanWaveGutter | None" = None,
) -> Text:
    """Build the left-side chrome that precedes the status parenthetical."""
    text = render_tier_gutter(tier_styles)
    tree_depth = agent_tree_depth(agent)
    if hint_char is not None:
        text.append(f"[{hint_char}] ", style="bold #FFFF00")

    if is_marked:
        text.append("[✓] ", style="bold #00D700")

    # Approve icon for autonomous agents. The bare ``⚡`` marks a normal-plan
    # auto-approve; ``⚡E``/``⚡T`` distinguish the epic/tale plan actions.
    approve_icon: str | None = None
    if agent.approve:
        if agent.auto_approve_plan_action == "epic":
            approve_icon = f"{_APPROVE_ICON}E"
        elif agent.auto_approve_plan_action == "legend":
            approve_icon = f"{_APPROVE_ICON}L"
        elif agent.auto_approve_plan_action == "tale":
            approve_icon = f"{_APPROVE_ICON}T"
        else:
            approve_icon = _APPROVE_ICON
    if approve_icon is not None and tree_depth == 0:
        text.append(f"{approve_icon} ", style="bold #00FFFF")

    # Indentation for retry-chain attempts: render under the chain
    # root so the user sees the lineage at a glance.  retry_attempt
    # tracks chain depth (1 = first retry, 2 = retry-of-retry, …).
    if agent.retry_attempt > 0 and tree_depth == 0:
        indent = "  " * agent.retry_attempt + "↳ "
        text.append(indent, style="dim #808080")

    # The kind badge is shared with the rail density through
    # ``row_kind_glyph`` so the two renderings cannot drift.
    kind = row_kind_glyph(agent, is_expanded=is_expanded)
    # Indentation for rows linked under a parent agent/workflow.
    if tree_depth > 0:
        _append_tree_indent(
            text,
            tree_depth,
            is_selected=is_selected,
            wave_gutter=clan_wave_gutter,
        )
        if approve_icon is not None:
            text.append(f"{approve_icon} ", style="bold #00FFFF")
        if kind is not None:
            glyph, glyph_style = kind
            text.append(f"{glyph} ", style=glyph_style)
    elif kind is not None and _is_early_top_level_kind(agent):
        glyph, glyph_style = kind
        text.append(f"{glyph} ", style=glyph_style)

    # Hidden icon for agents that are normally hidden
    if agent.hidden:
        text.append(f"{_HIDDEN_ICON} ", style="bold #FF5F87")

    # Spawn-on-retry: prefix retry attempts with a small ↻N badge so
    # the user can pattern-match the chain depth without opening the
    # detail panel.  retry_attempt == 0 means "not a retry" and is not
    # rendered.
    if agent.retry_attempt > 0:
        badge_color = "#FFAF00"  # warm yellow
        text.append(f"↻{agent.retry_attempt} ", style=f"bold {badge_color}")
    elif agent.auto_restart_provenance:
        # Same-name replacement relaunched by update-skew auto-restart:
        # a bare ↻ chip in the retry-badge style (no new keymap).
        text.append(f"{UPDATE_RECOVERY_GLYPH} ", style="bold #FFAF00")

    if show_machine_chip:
        _append_machine_chip(text, agent)

    # Agent type indicator with color
    dt = agent.get_display_type(is_expanded=is_expanded)
    is_agent_session_container_row = agent.is_agent_session_container_row

    # Color: RUNNING blue for appears_as_agent, per-step-type for workflow steps.
    is_appears_as_agent = agent.appears_as_agent and not (
        agent.is_anonymous and is_expanded
    )
    if agent.is_monitor:
        color = _MONITOR_ROW_STYLE
    elif agent.is_gate:
        color = _gate_glyph_style(agent).removeprefix("bold ")
    elif agent.is_named_proc:
        color = _NAMED_PROC_ROW_STYLE
    elif is_appears_as_agent:
        color = _AGENT_TYPE_COLORS[AgentType.RUNNING]
    elif agent.is_workflow_step_child and agent.step_type in _STEP_TYPE_COLORS:
        color = _STEP_TYPE_COLORS[agent.step_type]
    else:
        color = _AGENT_TYPE_COLORS.get(agent.agent_type, "#FFFFFF")

    # Compact type prefix: ``agent``-typed rows omit the bracket entirely
    # (their color already encodes the type and the workflow-child indent
    # already marks tree depth).  Other top-level types render as a
    # single-glyph badge; unknown types fall back to ``[X] `` for debug
    # readability.
    if tree_depth == 0 and kind is not None and not _is_early_top_level_kind(agent):
        # The top-level type badge (e.g. workflow ``≡``) renders here,
        # after the hidden icon, retry badge, and machine chip — where
        # the old ``_TYPE_GLYPHS`` badge sat before 55e4bf73b.
        glyph, glyph_style = kind
        text.append(f"{glyph} ", style=glyph_style)
    elif (
        kind is None
        and not (agent.is_clan_container or is_agent_session_container_row)
        and not (
            is_appears_as_agent
            or agent_is_tree_child(agent)
            or agent.is_monitor
            or agent.is_gate
            or agent.is_named_proc
        )
    ):
        # Unknown display types keep the ``[X]`` debug badge.
        text.append(f"[{dt}] ", style=f"bold {color}")

    if _should_render_provider_badge(agent):
        for provider in ordered_row_providers(agent):
            emoji_badge = provider_emoji_badge(provider)
            if emoji_badge:
                text.append(f"{emoji_badge} ")

    if not agent.is_clan_container:
        is_reverted_root = _should_render_reverted_badge(agent)
        if agent.is_named_proc:
            name_style = f"bold {color}" if is_selected else color
        elif is_reverted_root:
            text.append(_REVERTED_GLYPH, style=_REVERTED_GLYPH_STYLE)
            text.append(" ")
            name_style = "bold strike #00D7AF" if is_selected else "strike #00D7AF"
        else:
            name_style = "bold #00D7AF" if is_selected else "#00D7AF"

        # Bash/python workflow steps keep their step name as identity. Sase
        # turns (session members, monitors, workflow agent steps) omit the
        # left-side title; identity is the right-hand %id annotation.
        title = agent_tree_title(agent)
        if title:
            text.append(title, style=name_style)
        if tab_chip is not None:
            chip_name, chip_style = tab_chip
            text.append(f" [{chip_name}]", style=chip_style)
        if tribe_label:
            text.append(
                f" @{tribe_label}",
                style=tribe_style(tribe_label, tribe_colors),
            )
    else:
        append_clan_project_label(text, clan_projects, bold=is_selected)

    return text


def _wave_label_style(gutter: "ClanWaveGutter") -> str:
    # Deferred so the clan-wave modules stay off the TUI startup import path;
    # after first use this is only a ``sys.modules`` hit.
    from ._clan_wave_presentation import (
        WAVE_NUMBER_DONE_STYLE,
        WAVE_NUMBER_OPEN_STYLE,
        WAVE_UNRESOLVED_STYLE,
    )

    if gutter.label_kind == "unresolved":
        return WAVE_UNRESOLVED_STYLE
    return WAVE_NUMBER_OPEN_STYLE if gutter.open else WAVE_NUMBER_DONE_STYLE
