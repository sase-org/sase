"""Panel- and group-scoped clan fold target resolution and transitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._folding_agent_tree import AgentStructuralFoldingMixin
from ._navigation_order import rendered_panel_slice

if TYPE_CHECKING:
    from ...models import Agent
    from ...models.agent_group_fold import GroupKey
    from ...models.agent_panels import PanelKey
    from ...models.fold_state import FoldStateManager


@dataclass(frozen=True, slots=True)
class _MemberJumpTarget:
    """Resolved ``l`` jump target and its footer chip label."""

    row: Agent
    label: str


@dataclass(frozen=True, slots=True)
class _AgentPanelClanCollapseTarget:
    """Validated open clan folds owned by one selected tribe panel."""

    panel_key: PanelKey
    fold_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _AgentGroupClanCollapseTarget:
    """Validated open clan folds owned by one panel/group scope."""

    panel_key: PanelKey
    group_key: GroupKey
    fold_keys: tuple[str, ...]
    reanchor_index: int | None = None


def _is_canonical_clan_owner(
    agent: Agent,
    *,
    fold_key: str,
    owners_by_key: dict[str, list[Agent]],
) -> bool:
    """Return whether one loaded row uniquely owns a synthetic clan fold."""
    from ...models._agent_tree import agent_fold_key, agent_parent_fold_key

    owner_matches = owners_by_key.get(fold_key, [])
    return bool(
        agent.is_clan_container
        and agent.agent_clan
        and agent.raw_suffix is None
        and not agent.is_child_row
        and agent_parent_fold_key(agent) is None
        and agent.tree_parent_key is None
        and agent.tree_depth == 0
        and agent_fold_key(agent) == fold_key
        and len(owner_matches) == 1
        and owner_matches[0] is agent
    )


def _open_canonical_clan_keys(
    owner: Any,
    *,
    panel_agents: list[Agent],
    global_indices: list[int],
    candidate_indices: tuple[int, ...],
) -> tuple[tuple[str, ...], dict[str, int]]:
    """Return validated open clan keys and their global owner indices."""
    from ...models._agent_tree import agent_fold_key
    from ...models.fold_state import FoldLevel

    # FoldStateManager is global across panels. Validate every candidate key
    # against the complete cached projection, including rows filtered out of
    # the current render, so a panel/group-local action cannot cross scopes.
    loaded_agents = getattr(owner, "_agents_with_children", None) or getattr(
        owner, "_agents", panel_agents
    )
    owners_by_key: dict[str, list[Agent]] = {}
    for candidate in loaded_agents:
        candidate_key = agent_fold_key(candidate)
        if candidate_key is not None:
            owners_by_key.setdefault(candidate_key, []).append(candidate)

    open_keys: list[str] = []
    owner_global_index: dict[str, int] = {}
    seen: set[str] = set()
    for local_index in candidate_indices:
        if not (0 <= local_index < len(panel_agents)):
            continue
        candidate = panel_agents[local_index]
        fold_key = agent_fold_key(candidate)
        if fold_key is None or fold_key in seen:
            continue
        seen.add(fold_key)
        if not _is_canonical_clan_owner(
            candidate,
            fold_key=fold_key,
            owners_by_key=owners_by_key,
        ):
            continue
        if owner._fold_manager.get(fold_key) == FoldLevel.COLLAPSED:
            continue
        if not (0 <= local_index < len(global_indices)):
            continue
        open_keys.append(fold_key)
        owner_global_index[fold_key] = global_indices[local_index]

    return tuple(open_keys), owner_global_index


def resolve_panel_clan_collapse_target(
    owner: Any,
    panel_key: PanelKey,
) -> _AgentPanelClanCollapseTarget | None:
    """Resolve every open canonical clan fold in one panel's stable order."""
    global_indices, panel_agents = rendered_panel_slice(owner, panel_key)
    open_keys, _owner_global_index = _open_canonical_clan_keys(
        owner,
        panel_agents=panel_agents,
        global_indices=global_indices,
        candidate_indices=tuple(range(len(panel_agents))),
    )

    if not open_keys:
        return None
    return _AgentPanelClanCollapseTarget(panel_key, open_keys)


def _resolve_group_clan_collapse_target(
    owner: Any,
    group_key: GroupKey,
) -> _AgentGroupClanCollapseTarget | None:
    """Resolve every open canonical clan in one focused-panel group."""
    from ...models._agent_tree import agent_parent_fold_key
    from ...models.agent_groups import build_agent_tree
    from ...models.group_fold import GroupFoldRegistry

    global_indices, panel_agents, _registry = owner._focused_panel_fold_context()
    target_group = next(
        (
            entry.group
            for entry in build_agent_tree(
                panel_agents,
                fold_registry=GroupFoldRegistry(),
                mode=owner._active_grouping_mode(),
            )
            if entry.kind == "group"
            and entry.group is not None
            and entry.group.group_key == group_key
        ),
        None,
    )
    if target_group is None:
        return None

    open_keys, owner_global_index = _open_canonical_clan_keys(
        owner,
        panel_agents=panel_agents,
        global_indices=global_indices,
        candidate_indices=target_group.agent_indices,
    )
    if not open_keys:
        return None

    reanchor_index: int | None = None
    if getattr(owner, "_current_group_key", None) is None:
        selected = owner._get_selected_agent()
        selected_parent_key = (
            agent_parent_fold_key(selected) if selected is not None else None
        )
        if selected_parent_key in owner_global_index:
            reanchor_index = owner_global_index[selected_parent_key]

    panel_group = getattr(owner, "_panel_group", None)
    panel_key = panel_group.focused_key if panel_group is not None else None
    return _AgentGroupClanCollapseTarget(
        panel_key=panel_key,
        group_key=group_key,
        fold_keys=open_keys,
        reanchor_index=reanchor_index,
    )


def selected_enclosing_clan_fold_key(
    agents: list[Agent],
    selected_index: int,
) -> str | None:
    """Return the canonical clan fold structurally enclosing one selection."""
    if not (0 <= selected_index < len(agents)):
        return None

    from ...models._agent_tree import (
        agent_fold_key,
        presentation_anchor,
        presentation_anchor_lookup,
        tree_parent_lookup,
    )

    selected = agents[selected_index]
    if selected.is_clan_container:
        return agent_fold_key(selected)

    parent_lookup = tree_parent_lookup(agents)
    anchors = presentation_anchor_lookup(agents, parent_lookup)
    anchor = presentation_anchor(selected, parent_lookup, anchors)
    if not anchor.is_clan_container:
        return None
    return agent_fold_key(anchor)


def _clan_jump_members(clan: Agent) -> tuple[str, tuple[Agent, ...]] | None:
    """Return the status word and members of the group ``l`` jumps into.

    The first non-empty group wins in the order failed, stopped, running,
    monitoring, so the footer names the same group as the clan's count chip.
    """
    from ...models._agent_clan import (
        clan_failed_members,
        clan_monitoring_members,
        clan_running_members,
        clan_stopped_members,
    )

    failed = clan_failed_members(clan)
    if failed:
        return "failed", failed
    stopped = clan_stopped_members(clan)
    if stopped:
        return "stopped", stopped
    running = clan_running_members(clan)
    if running:
        return "running", running
    monitoring = clan_monitoring_members(clan)
    if monitoring:
        return "monitoring", monitoring
    return None


class AgentPanelClanFoldingMixin(AgentStructuralFoldingMixin):
    """Add scoped clan folding to the Agents structural ladder."""

    _fold_manager: FoldStateManager

    def _first_member_in_display_order(self, candidates: tuple[Agent, ...]) -> Agent:
        """Return the first *candidates* member in Agents-list projection order.

        Walks ``_agents_with_children`` (falling back to ``_agents``) only when
        two or more candidates exist. A lone candidate is returned as-is. If
        no candidate appears in the projection, returns ``candidates[0]``.
        """
        if len(candidates) <= 1:
            return candidates[0]
        by_identity = {candidate.identity: candidate for candidate in candidates}
        roster = getattr(self, "_agents_with_children", None)
        if not roster:
            roster = getattr(self, "_agents", [])
        for row in roster:
            match = by_identity.get(row.identity)
            if match is not None:
                return match
        return candidates[0]

    def _resolve_member_jump_target(self) -> _MemberJumpTarget | None:
        """Return the ``l`` jump target for a failed/stopped/in-flight node.

        Applies on the Agents tab with no whole-panel focus and no grouping-
        banner focus. A clan targets its first failed member in list order,
        else its first stopped member, else its first running member, else its
        first monitoring member: a session whose only in-flight turn is a
        monitor.
        A failed member wins while other members are still in flight. A clan
        jump never opens a member session; ``l`` on the session row then
        reaches its monitor or failed turn. Any other selected row jumps to
        its lone running monitor, or to its failed turn when the session
        itself failed with nothing in flight. The footer reuses this resolver
        so the chip and the key cannot disagree. The Archive and Tools-card
        routes stay in the dispatcher before ``_expand_fold``.
        """
        if getattr(self, "current_tab", None) != "agents":
            return None
        resolve_panel = getattr(self, "_resolve_focused_panel", None)
        try:
            panel_focus = resolve_panel() if callable(resolve_panel) else None
        except Exception:
            panel_focus = None
        if panel_focus is not None:
            return None
        if getattr(self, "_current_group_key", None) is not None:
            return None
        get_selected = getattr(self, "_get_selected_agent", None)
        selected = get_selected() if callable(get_selected) else None
        if selected is None:
            return None
        from ...models.agent_session_members import (
            agent_session_failed_turn_row,
            agent_session_lone_running_monitor_row,
        )

        try:
            if selected.is_clan_container:
                jump_members = _clan_jump_members(selected)
                if jump_members is None:
                    return None
                word, candidates = jump_members
                member = self._first_member_in_display_order(candidates)
                if member.identity == selected.identity:
                    return None
                label = f"{word} member"
                if len(candidates) > 1:
                    label = f"first {label}"
                return _MemberJumpTarget(row=member, label=label)
            monitor = agent_session_lone_running_monitor_row(selected)
            if monitor is not None and monitor.identity != selected.identity:
                return _MemberJumpTarget(row=monitor, label="running monitor")
            failed_turn = agent_session_failed_turn_row(selected)
            if failed_turn is not None and failed_turn.identity != selected.identity:
                return _MemberJumpTarget(row=failed_turn, label="failed turn")
            return None
        except Exception:
            return None

    def _jump_to_member_row(self, member: Agent) -> bool:
        """Reveal a failed/stopped/in-flight member or turn row without a toast."""
        reveal = getattr(self, "_try_reveal_agent_row", None)
        if not callable(reveal):
            return False
        try:
            return reveal(member.identity) is None
        except Exception:
            return False

    def _resolve_agent_clan_collapse_target(
        self,
    ) -> _AgentGroupClanCollapseTarget | None:
        """Resolve the group-wide clan step that precedes structural ``H``."""
        resolve_group = getattr(self, "_resolve_group_collapse_target", None)
        group_key = resolve_group() if callable(resolve_group) else None
        if group_key is None:
            return None
        return _resolve_group_clan_collapse_target(self, group_key)

    def _narrow_agent_clan_collapse_target_to_selection(
        self,
        target: _AgentGroupClanCollapseTarget,
    ) -> _AgentGroupClanCollapseTarget | None:
        """Narrow one validated group-wide target to the selected open clan."""
        if getattr(self, "_current_group_key", None) is not None:
            return None

        from ...models._agent_tree import agent_fold_key

        agents = getattr(self, "_agents", [])
        selected_index = getattr(self, "current_idx", -1)
        selected_key = selected_enclosing_clan_fold_key(agents, selected_index)
        if selected_key is None or selected_key not in target.fold_keys:
            return None

        selected = agents[selected_index]
        reanchor_index: int | None = None
        if not (
            selected.is_clan_container and agent_fold_key(selected) == selected_key
        ):
            owner_indices = [
                index
                for index, candidate in enumerate(agents)
                if not candidate.is_child_row
                and agent_fold_key(candidate) == selected_key
            ]
            if len(owner_indices) != 1:
                return None
            reanchor_index = owner_indices[0]

        return _AgentGroupClanCollapseTarget(
            panel_key=target.panel_key,
            group_key=target.group_key,
            fold_keys=(selected_key,),
            reanchor_index=reanchor_index,
        )

    def _collapse_agent_clan_folds(
        self,
        target: _AgentGroupClanCollapseTarget | None = None,
    ) -> bool:
        """Drive every validated open clan in one grouping scope closed."""
        if target is None:
            target = self._resolve_agent_clan_collapse_target()
        if target is None:
            return False

        if target.reanchor_index is not None:
            self.current_idx = target.reanchor_index  # type: ignore[attr-defined]
        if not self._fold_manager.collapse_fully_all(list(target.fold_keys)):
            return False
        self._refilter_agents(  # type: ignore[attr-defined]
            refresh_content_index=False
        )
        if target.reanchor_index is not None:
            remember = getattr(self, "_remember_focused_panel_selection", None)
            if callable(remember):
                remember()
        return True


__all__ = [
    "AgentPanelClanFoldingMixin",
    "resolve_panel_clan_collapse_target",
    "selected_enclosing_clan_fold_key",
]
