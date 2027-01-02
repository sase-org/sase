"""Agents-tab applicability predicates for command palette entries."""

from __future__ import annotations

from sase.plan_chain import (
    agent_session_value,
)

from sase.agent.status_buckets import AUTO_APPROVE_ELIGIBLE_STATUSES
from sase.ace.tui.agent_completion import agent_prompt_name
from sase.ace.tui.commands.types import CommandContext, CommandSpec
from sase.ace.tui.models.agent_panels import is_reserved_default_panel
from sase.ace.tui.models.agent_status import (
    DISMISSABLE_STATUSES,
    is_failed_agent_status,
    is_resumable_done_status,
    is_revertable_agent_status,
)
from sase.ace.tui.models.fold_scale import (
    fold_level_at_position,
    resolve_summary_fold_scale,
)


# Agent actions that require a focused agent (not a group banner).
# ``app.edit_hooks`` (fork) is deliberately excluded: unlike the rest of this
# set it also applies to named-proc/monitor rows, which the generic
# ``is_named_proc`` guard below would otherwise block. Its own predicate
# branch handles every row kind, including ``agent is None``.
_REQUIRES_AGENT: frozenset[str] = frozenset(
    {
        "app.edit_spec",
        "app.agents_retry",
        "app.edit_agent_tribe",
        "app.rename_cl",
        "app.toggle_attempt_view",
        "app.toggle_agent_unread",
        "app.act_on_agent",
        "app.jump_to_agent_patch",
        "app.view_agent_metadata",
    }
)

_COLLAPSED_PANEL_HIDDEN_AGENT_COMMANDS: frozenset[str] = frozenset(
    {
        "app.edit_panel",
        "app.open_artifact_files",
        "app.open_tmux",
        "app.start_tmux_mode",
        "app.toggle_mark",
        "leader.agent_from_cl",
    }
)
_REMOTE_AGENT_LOCAL_COMMANDS: frozenset[str] = frozenset(
    {
        "app.accept_proposal",
        "app.add_tag",
        "app.edit_agent_tribe",
        "app.edit_hooks",
        "app.edit_spec",
        "app.jump_to_agent_patch",
        "app.kill_agent",
        "app.open_artifact_files",
        "app.open_tmux",
        "app.rename_cl",
        "app.agents_retry",
        "app.start_tmux_mode",
        "app.toggle_agent_unread",
        "app.toggle_attempt_view",
        "app.view_agent_metadata",
        "leader.agent_from_cl",
        "leader.kill_and_edit",
        "leader.kill_and_edit_last",
        "leader.revert_agent",
    }
)

# Agent statuses considered "done" (no active process, no edits).
_DONE_AGENT_STATUSES: frozenset[str] = frozenset({"DONE", "FAILED"})


def agents_available(spec: CommandSpec, ctx: CommandContext) -> bool:
    """Return whether an Agents-tab command is runnable."""
    if spec.id in {
        "app.start_saved_query_mode",
        "app.open_saved_query_picker",
    } or spec.id.startswith("saved_query."):
        return ctx.agents_archive_active

    if spec.id == "app.continue_paused_agents":
        return ctx.continuable_pause_count > 0

    agent = ctx.agent
    if ctx.agents_archive_active and spec.id == "app.open_artifact_files":
        return agent is not None
    panel_focused = ctx.panel_focused or ctx.collapsed_panel_focused
    summary_scale = resolve_summary_fold_scale(
        whole_panel_focused=panel_focused,
        group_focused=ctx.group_focused,
        agent=agent,
    )

    if spec.id == "app.start_fold_mode" or spec.id.startswith("fold.agents."):
        if summary_scale is None:
            return False
        direct_prefix = "fold.agents.set_level_"
        if spec.id.startswith(direct_prefix):
            try:
                position = int(spec.id.removeprefix(direct_prefix))
            except ValueError:
                return False
            return fold_level_at_position(position, summary_scale) is not None

    if spec.id == "app.connect_agent_machine":
        return ctx.selected_agent_remote

    if spec.id == "app.setup_agent_machine":
        return not ctx.fleet_enabled

    if spec.id == "app.retry_remote_agent":
        return _remote_lifecycle_command_available(ctx, "lifecycle.retry")

    if spec.id == "app.view_remote_agent_content":
        return _remote_content_command_available(ctx)

    if spec.id == "app.answer_remote_attention":
        return _remote_attention_command_available(ctx)

    if spec.id == "app.check_dispatch_launch_outcome":
        return bool(
            ctx.selected_agent_remote
            and agent is not None
            and getattr(agent, "fleet_dispatch_operation_key", None)
        )

    if ctx.selected_agent_remote:
        if spec.id == "app.kill_agent":
            return _remote_lifecycle_command_available(ctx, "lifecycle.stop")
        if spec.id == "app.agents_retry":
            return _remote_lifecycle_command_available(ctx, "lifecycle.retry")
        if spec.id == "app.edit_hooks":
            return _remote_lifecycle_command_available(ctx, "lifecycle.fork")
        if spec.id == "app.edit_spec":
            if ctx.mark_count > 0:
                return True
            return _remote_content_command_available(ctx)
        if spec.id == "app.accept_proposal":
            return _remote_attention_command_available(ctx)
        if spec.id in _REMOTE_AGENT_LOCAL_COMMANDS:
            return False
        if spec.id in {
            "copy.agents.chat",
            "copy.agents.file_path",
            "copy.agents.tool_run_id",
        }:
            return False

    # ToolRun palette commands (sase-1bt.11): "Show tool runs" needs a node
    # with runs; "Stop live tool run" needs a local live run.
    if spec.id == "tool_runs.show":
        return bool(ctx.selected_node_has_tool_runs)
    if spec.id == "tool_runs.stop":
        return bool(ctx.selected_node_has_live_tool_run)

    # The cleanup panel is discoverable even when every row action inside it is
    # currently disabled.
    if spec.id == "app.open_agent_cleanup_panel":
        return True

    if spec.id == "app.search_reverse":
        return ctx.agents_metadata_search_active

    if spec.id == "app.clear_marks":
        return ctx.mark_count > 0

    if spec.id == "app.save_marked_agents":
        return ctx.mark_count > 0

    if getattr(agent, "is_named_proc", False) and spec.id in _REQUIRES_AGENT:
        return False

    if spec.id == "app.agents_retry" and (
        getattr(agent, "is_monitor", False) or getattr(agent, "is_gate", False)
    ):
        return False

    if spec.id in {
        "app.next_deck_card",
        "app.prev_deck_card",
        "app.next_deck",
        "app.prev_deck",
        "app.pick_deck",
    }:
        return True
    if spec.id in {
        "app.next_agents_tab",
        "app.prev_agents_tab",
        "app.pick_agents_tab",
    }:
        return bool(ctx.agent_tab_strip_visible)
    if spec.id.startswith(("agents.show_deck.", "agents.show_deck_other.")):
        return True
    if spec.id in {
        "app.toggle_deck_split_below",
        "app.toggle_deck_split_right",
        "app.toggle_node_panel",
    }:
        return True
    if spec.id in {
        "app.toggle_deck_focus",
        "app.toggle_deck_focus_reverse",
        "app.swap_deck_panel_next",
        "app.swap_deck_panel_prev",
        "app.close_deck_panel",
        "app.turn_deck_layout",
        "app.grow_deck_panel",
        "app.shrink_deck_panel",
    }:
        return bool(ctx.agent_deck_split)
    if spec.id in {
        "app.prev_card_block",
        "app.next_card_block",
    }:
        return bool(ctx.card_blocks_navigable)
    if spec.id == "app.cycle_deck_view":
        return bool(ctx.deck_view_cycle_available)
    if spec.id == "app.toggle_deck_view_lock":
        return bool(
            ctx.deck_view_deck in {"main", "files"}
            and ctx.deck_view_policy is not None
            and (ctx.deck_view_cycle_available or ctx.deck_view_policy != "auto")
        )
    if spec.id.startswith("agents.deck_view."):
        deck = ctx.deck_view_deck
        if deck not in ("main", "files"):
            return False
        view = spec.id.removeprefix("agents.deck_view.")
        if view == "page_blocks" and deck != "main":
            return False
        if ctx.deck_view_policy is not None and view == ctx.deck_view_policy:
            return False
        return True
    if spec.id in {
        "app.scroll_prompt_down",
        "app.scroll_prompt_up",
    }:
        return False
    if spec.id == "app.zoom_panel":
        return True

    if spec.id == "app.isolate_panels":
        return ctx.split_panel_count >= 2

    if spec.id == "app.collapse_panel_folds":
        return panel_focused or agent is not None

    # add_tag on Agents starts a new prompt with a wait dependency. Marks
    # take precedence over every focused row/scope, matching the action.
    if spec.id == "app.add_tag":
        if ctx.mark_count > 0:
            return True
        if panel_focused:
            return not is_reserved_default_panel(ctx.focused_panel_key)
        if ctx.group_focused or agent is None:
            return False
        if getattr(agent, "is_clan_container", False):
            return bool(getattr(agent, "agent_clan", None))
        if not getattr(agent, "is_agent_entry", False):
            return False
        return bool(agent_prompt_name(agent))

    # kill_agent: marks, a whole panel, and an in-panel group banner
    # are explicit scopes. Otherwise it needs a focused agent.
    if spec.id == "app.kill_agent":
        if ctx.mark_count > 0 or panel_focused or ctx.group_focused:
            return True
        return agent is not None

    if (
        panel_focused
        and agent is None
        and spec.id in _COLLAPSED_PANEL_HIDDEN_AGENT_COMMANDS
    ):
        return False

    # toggle_attempt_view needs an agent with prior attempts and not
    # already pinned to one.
    if spec.id == "app.toggle_attempt_view":
        if agent is None or ctx.attempt_pinned:
            return False
        return bool(getattr(agent, "attempt_history", None))

    # toggle_agent_header needs the header panel (visible metadata with an
    # identity).
    if spec.id == "app.toggle_agent_header":
        return bool(ctx.header_toggle_available)

    # toggle_agent_jump_panel needs the jump panel (a document with live
    # numbered targets); unavailable until the panel exists.
    if spec.id == "app.toggle_agent_jump_panel":
        return bool(ctx.jump_panel_toggle_available)

    # jump_to_agent_patch needs a resolvable target.
    if spec.id == "app.jump_to_agent_patch":
        return agent is not None and ctx.can_jump_to_patch

    # act_on_agent needs at least one Enter target (gate or Patch).
    if spec.id == "app.act_on_agent":
        return agent is not None and ctx.agent_enter_available

    # accept_proposal on agents tab -> answer/approve, only when status fits.
    if spec.id == "app.accept_proposal":
        if agent is None:
            return False
        return agent.status == "WAITING INPUT" or (
            agent.status in AUTO_APPROVE_ELIGIBLE_STATUSES
        )

    # edit_spec targets marks when any exist; the action validates the
    # marked set precisely and warns when no chat transcript is usable.
    if spec.id == "app.edit_spec":
        if ctx.mark_count > 0:
            return True
        if agent is None:
            return False
        return is_resumable_done_status(agent.status)

    if spec.id == "app.edit_hooks":
        if panel_focused:
            return not is_reserved_default_panel(ctx.focused_panel_key)
        if ctx.group_focused:
            return False
        if agent is None:
            return False
        if getattr(agent, "is_clan_container", False):
            return bool(getattr(agent, "agent_clan", None))
        if getattr(agent, "is_named_proc", False):
            return bool(getattr(agent, "proc_id", None))
        if getattr(agent, "is_monitor", False):
            return bool(getattr(agent, "monitor_id", None))
        if is_failed_agent_status(agent.status):
            return agent_prompt_name(agent) is not None
        if agent.status not in DISMISSABLE_STATUSES:
            return bool(getattr(agent, "agent_name", None)) or bool(
                agent_session_value(agent)
            )
        return is_resumable_done_status(agent.status) and bool(
            getattr(agent, "response_path", None)
        )

    # rename_cl on agents tab -> "name" - disabled for done/failed agents.
    if spec.id == "app.rename_cl":
        if agent is None:
            return False
        return agent.status not in _DONE_AGENT_STATUSES

    # tmux open - only when workspace exists.
    if spec.id in {"app.open_tmux", "app.start_tmux_mode"}:
        if agent is None:
            return True  # global mode prefix still usable
        ws = getattr(agent, "workspace_num", None)
        return ws is not None and ws > 0

    # Generic: agent-required commands need a focused agent.
    if spec.id in _REQUIRES_AGENT and agent is None:
        return False

    # Copy-mode agent commands need a focused agent. Row-specific warm state
    # further filters paths that the visible detail pane cannot currently copy.
    if spec.id.startswith("copy.agents."):
        if spec.id == "copy.agents.chat":
            return agent is not None and bool(getattr(agent, "response_path", None))
        if spec.id == "copy.agents.file_path":
            return agent is not None and ctx.file_panel_visible
        return agent is not None

    # Leader commands scoped to agents.
    if spec.id == "leader.jump_to_next_unread_done_agent":
        return (
            ctx.unread_completed_agent_count > 0
            or ctx.stopped_agent_count > 0
            or ctx.stranded_agent_count > 0
        )

    if spec.id == "leader.jump_to_next_stopped_agent":
        return ctx.stopped_agent_count > 0

    if spec.id == "leader.kill_and_edit":
        # ,x is contextual: it acts on the marked set when marks exist
        # (runnable regardless of the focused row), otherwise on the
        # focused agent.
        if ctx.mark_count > 0:
            return True
        return agent is not None

    if spec.id == "leader.kill_and_edit_last":
        # ,X always targets this session's most recent accepted launch,
        # independent of the focused row or marks.
        return ctx.has_live_launch_record

    if spec.id == "leader.add_bead_note":
        # Decided for the bead, not the row: a clan that carries the alias of
        # its one remote agent can still hold a local agent with a bead.
        return ctx.can_add_bead_note

    if spec.id == "leader.view_bead":
        return ctx.can_view_bead

    if spec.id == "leader.revert_agent":
        # Marks drive a bulk revert of every marked agent, so the command is
        # runnable when marks exist even if the focused row is a group banner
        # or a non-revertable agent.
        if ctx.mark_count > 0:
            return True
        return agent is not None and is_revertable_agent_status(agent.status)

    return True


def _remote_lifecycle_command_available(ctx: CommandContext, capability: str) -> bool:
    from sase.ace.tui.actions.agents._remote_lifecycle import (
        is_remote_fleet_agent,
        remote_capability_enabled,
    )

    if not ctx.selected_agent_remote:
        return False
    agent = ctx.agent
    return bool(
        agent is not None
        and is_remote_fleet_agent(agent)
        and remote_capability_enabled(agent, capability)
    )


def _remote_attention_command_available(ctx: CommandContext) -> bool:
    from sase.ace.tui.actions.agents._remote_attention import (
        has_pending_remote_attention,
    )

    if not ctx.selected_agent_remote:
        return False
    return has_pending_remote_attention(ctx.agent)


def _remote_content_command_available(ctx: CommandContext) -> bool:
    from sase.ace.tui.actions.agents._remote_content import (
        remote_content_available,
    )

    if not ctx.selected_agent_remote:
        return False
    return remote_content_available(ctx.agent)
