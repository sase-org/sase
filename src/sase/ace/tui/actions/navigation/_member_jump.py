"""Digit-key navigation for numbered tribe, clan, and session rosters."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol

from textual.screen import ModalScreen

from ...models.agent import Agent, AgentType
from ...models.agent_session_members import (
    concrete_agent_session_turn_rows,
    agent_session_roster_container,
)
from ...models.agent_hoods import agent_owns_sase_agent
from ...models.agent_tribe_summary import AgentPanelFocus
from ._agent_reveal import (
    AgentRevealFailure,
    prepare_agent_navigation_target,
    reveal_agent_navigation_target,
)
from ._types import NavigationMixinBase

if TYPE_CHECKING:
    from ...widgets.prompt_panel._member_roster import (
        MemberJumpContainerIdentity,
        MemberJumpMap,
    )

type MemberIdentity = tuple[AgentType, str, str | None]
type SelectedMemberJumpContainer = Agent | AgentPanelFocus


class _MemberJumpTargetLike(Protocol):
    """Structural jump-target view kept local to navigation."""

    @property
    def number(self) -> str: ...

    @property
    def member_identity(self) -> MemberIdentity: ...

    @property
    def role(
        self,
    ) -> Literal["member", "neighbor", "dismissed", "clan_neighbor", "wait_target"]: ...


class MemberJumpNavigationMixin(NavigationMixinBase):
    """Handle the fixed digit hints rendered in container member rosters."""

    def _selected_member_jump_container(
        self,
    ) -> SelectedMemberJumpContainer | None:
        """Return the selected tribe, clan, or session roster container."""
        if self.current_tab != "agents":
            return None
        for resolver_name in (
            "_resolve_focused_panel",
            "_resolve_focused_collapsed_panel",
        ):
            resolver = getattr(self, resolver_name, None)
            focus = resolver() if callable(resolver) else None
            if focus is not None:
                return focus
        if getattr(self, "_current_group_key", None) is not None:
            return None
        get_selected = getattr(self, "_get_selected_agent", None)
        if not callable(get_selected):
            return None
        agent = get_selected()
        if agent is None or not (
            agent.is_clan_container
            or agent_owns_sase_agent(agent)
            or agent_session_roster_container(agent) is not None
        ):
            return None
        return agent

    def _member_jump_container_identity(
        self,
        container: SelectedMemberJumpContainer,
    ) -> MemberJumpContainerIdentity:
        """Return the registry key shared by a selected container and map."""
        if isinstance(container, Agent):
            return container.identity
        return container.container_identity

    def _member_jump_map_for(
        self,
        container: SelectedMemberJumpContainer,
    ) -> MemberJumpMap | None:
        """Return only a map that belongs to the live selected container."""
        identity = self._member_jump_container_identity(container)
        jump_map = getattr(self, "_member_jump_maps", {}).get(identity)
        if jump_map is None or jump_map.container_identity != identity:
            return None
        return jump_map

    def _roster_jump_noun(
        self,
        container: SelectedMemberJumpContainer | None,
    ) -> str:
        """Return the user-facing noun for one selected roster's digits."""
        if container is None or not isinstance(container, Agent):
            return "member"
        if container.is_clan_container:
            return "member"
        if (
            container.is_agent_session_container_row
            or agent_session_roster_container(container) is not None
        ):
            return "turn"
        return "neighbor"

    def _roster_jump_label(
        self,
        container: SelectedMemberJumpContainer | None,
    ) -> str:
        """Return the stale-map subject for one selected roster."""
        return f"{self._roster_jump_noun(container).capitalize()} roster"

    def _set_jump_panel_prefix(self, prefix: str | None) -> None:
        """Mirror the pending digit onto the Agents jump panel, if mounted."""
        try:
            from ...widgets import AgentDetail

            detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except Exception:
            return
        setter = getattr(detail, "set_jump_panel_prefix", None)
        if not callable(setter):
            return
        try:
            setter(prefix)
        except Exception:
            pass

    def _update_member_jump_footer(self, first_digit: str) -> None:
        """Show the pending two-digit indicator without rebuilding detail."""
        try:
            from ...widgets import KeybindingFooter

            footer = self.query_one("#keybinding-footer", KeybindingFooter)  # type: ignore[attr-defined]
            footer.update_member_jump_bindings(
                first_digit,
                noun=self._roster_jump_noun(self._selected_member_jump_container()),
            )
        except Exception:
            pass
        self._set_jump_panel_prefix(first_digit)

    def _cancel_member_jump_pending(self, *, refresh_footer: bool = True) -> bool:
        """Clear a buffered first digit and optionally restore normal bindings."""
        if getattr(self, "_member_jump_pending_digit", None) is None:
            return False
        self._member_jump_pending_digit = None  # type: ignore[attr-defined]
        self._member_jump_pending_container_identity = None  # type: ignore[attr-defined]
        self._set_jump_panel_prefix(None)
        if refresh_footer and self.current_tab == "agents":
            refresh = getattr(self, "_refresh_agent_footer_bindings_only", None)
            if callable(refresh):
                refresh()
        return True

    def _notify_member_jump(self, message: str) -> None:
        """Show a deliberately brief member-navigation notification."""
        self.notify(message, timeout=1.5)  # type: ignore[attr-defined]

    def _current_member_target_is_valid(
        self,
        container: SelectedMemberJumpContainer,
        target: _MemberJumpTargetLike,
    ) -> bool:
        """Reject maps whose target no longer belongs to the container."""
        target_identity = target.member_identity
        if target.role == "neighbor":
            if not isinstance(container, Agent):
                return False
            index_resolver = getattr(self, "_agent_neighbor_index", None)
            if not callable(index_resolver):
                return False
            return target_identity in index_resolver().related_target_identities_for(
                container.identity
            )
        if target.role == "clan_neighbor":
            if not isinstance(container, Agent):
                return False
            if not container.is_clan_container:
                return False
            index_resolver = getattr(self, "_agent_neighbor_index", None)
            if not callable(index_resolver):
                return False
            index = index_resolver()
            lookup = getattr(index, "clan_neighbor_identities_for", None)
            if not callable(lookup):
                return False
            return target_identity in lookup(container.identity)
        if target.role == "dismissed":
            if not isinstance(container, Agent):
                return False
            dismissed_resolver = getattr(self, "_dismissed_descendant_agents", None)
            if callable(dismissed_resolver) and any(
                agent.identity == target_identity
                for agent in dismissed_resolver(container)
            ):
                return True
            dismissed_all = getattr(self, "_active_dismissed_agent_objects", None)
            if not callable(dismissed_all):
                return False
            return any(agent.identity == target_identity for agent in dismissed_all())
        if target.role == "wait_target":
            return self._wait_jump_target_is_valid(container, target_identity)
        if target.role != "member":
            return False
        if not isinstance(container, Agent):
            from ...models._agent_tree import agent_is_tree_child

            panel_index = getattr(self, "_agent_panel_index", None)
            if callable(panel_index):
                agents = panel_index().slice_for(container.panel_key).agents
            else:
                agents = getattr(self, "_agents_in_focused_panel", lambda: [])()
            return any(
                agent.identity == target_identity and not agent_is_tree_child(agent)
                for agent in agents
            )
        if container.is_clan_container:
            return any(
                member.identity == target_identity
                for member in container.runtime_children
                if not member.is_clan_container
            )
        if container.is_agent_session_container_row:
            return any(
                member.identity == target_identity
                for member in concrete_agent_session_turn_rows(container)
            )
        roster_container = agent_session_roster_container(container)
        if roster_container is None:
            return False
        return any(
            member.identity == target_identity and member.identity != container.identity
            for member in concrete_agent_session_turn_rows(roster_container)
        )

    def _wait_jump_target_is_valid(
        self,
        container: SelectedMemberJumpContainer,
        target_identity: MemberIdentity,
    ) -> bool:
        """Return whether *target_identity* is still a wait relation of *container*."""
        if not isinstance(container, Agent):
            return False
        from sase.agent.status_buckets import agent_status_bucket

        from ..._agent_completion_wait_maps import agent_wait_status_maps_for_app
        from ...models.agent_wait_targets import agent_wait_target_views

        maps = agent_wait_status_maps_for_app(self)
        if maps is None:
            return False
        if agent_status_bucket(container) == "Waiting" and any(
            view.identity == target_identity
            for view in agent_wait_target_views(container, maps)
        ):
            return True
        waiters = maps.waited_on_by.get(container.identity, ())
        return any(waiter.identity == target_identity for waiter in waiters)

    def _member_jump_target(
        self,
        container: SelectedMemberJumpContainer,
        jump_map: MemberJumpMap,
        number: str,
    ) -> _MemberJumpTargetLike | None:
        """Resolve and revalidate one visible number from a published map."""
        target = next(
            (target for target in jump_map.targets if target.number == number),
            None,
        )
        if target is None:
            self._notify_member_jump(f"No {self._roster_jump_noun(container)} {number}")
            return None
        if not self._current_member_target_is_valid(container, target):
            if target.role == "neighbor":
                subject = "Neighbor list"
            elif target.role == "clan_neighbor":
                subject = "Clan neighbor list"
            elif target.role == "wait_target":
                subject = "Wait list"
            else:
                subject = self._roster_jump_label(container)
            self._notify_member_jump(f"{subject} changed; jump cancelled")
            return None
        return target

    def _activate_member_jump_target(
        self,
        target: _MemberJumpTargetLike,
        *,
        subject: str = "Member",
    ) -> None:
        """Jump to a current target, or open a dismissed neighbor read-only."""
        if target.role != "dismissed":
            if target.role == "neighbor":
                subject = "Neighbor"
            elif target.role == "clan_neighbor":
                subject = "Clan neighbor"
            elif target.role == "wait_target":
                subject = "Wait target"
            self._reveal_agent_row(target.member_identity, subject=subject)
            return

        from ..agents._archive_view import archive_detail_owns_panel

        if archive_detail_owns_panel(self):
            return
        dismissed_resolver = getattr(self, "_active_dismissed_agent_objects", None)
        if not callable(dismissed_resolver):
            return
        dismissed = next(
            (
                agent
                for agent in dismissed_resolver()
                if agent.identity == target.member_identity
            ),
            None,
        )
        if dismissed is not None:
            from ..agents._archive_arrival import open_archive_for_agent

            open_archive_for_agent(
                self,
                str(getattr(dismissed, "agent_name", "") or ""),
                source="Jumped to the dismissed target read-only in the Archive",
            )

    def _handle_member_jump_key(self, key: str) -> bool:
        """Handle a digit, pending second digit, or pending cancellation.

        A non-digit key while pending clears the buffer and returns ``False``
        so Textual can process that key normally.
        """
        if isinstance(getattr(self, "screen", None), ModalScreen):
            self._cancel_member_jump_pending(refresh_footer=False)
            return False

        pending_digit = getattr(self, "_member_jump_pending_digit", None)
        if pending_digit is not None:
            if key == "escape":
                self._cancel_member_jump_pending()
                return True
            if key not in "0123456789":
                self._cancel_member_jump_pending()
                return False

            pending_container = getattr(
                self,
                "_member_jump_pending_container_identity",
                None,
            )
            self._cancel_member_jump_pending(refresh_footer=False)
            container = self._selected_member_jump_container()
            if (
                container is None
                or self._member_jump_container_identity(container) != pending_container
            ):
                self._notify_member_jump(
                    f"{self._roster_jump_noun(container).capitalize()} "
                    "selection changed; jump cancelled"
                )
                self._refresh_member_jump_footer_after_action()
                return True
            jump_map = self._member_jump_map_for(container)
            if jump_map is None:
                self._notify_member_jump(
                    f"{self._roster_jump_label(container)} changed; jump cancelled"
                )
                self._refresh_member_jump_footer_after_action()
                return True
            target = self._member_jump_target(
                container,
                jump_map,
                f"{pending_digit}{key}",
            )
            if target is not None:
                self._activate_member_jump_target(
                    target,
                    subject=self._roster_jump_noun(container).capitalize(),
                )
            self._refresh_member_jump_footer_after_action()
            return True

        if key not in "0123456789":
            return False
        container = self._selected_member_jump_container()
        if container is None:
            return False
        guard = getattr(self, "_guard_agent_navigation_for_artifact_file_viewer", None)
        if callable(guard) and guard():
            return False

        jump_map = self._member_jump_map_for(container)
        if jump_map is None or not jump_map.targets:
            self._notify_member_jump(
                f"{self._roster_jump_label(container)} is not ready"
            )
            return True
        if len(jump_map.targets[0].number) == 2:
            self._member_jump_pending_digit = key  # type: ignore[attr-defined]
            self._member_jump_pending_container_identity = (  # type: ignore[attr-defined]
                self._member_jump_container_identity(container)
            )
            self._update_member_jump_footer(key)
            return True

        target = self._member_jump_target(container, jump_map, key)
        if target is not None:
            self._activate_member_jump_target(
                target,
                subject=self._roster_jump_noun(container).capitalize(),
            )
        return True

    def _refresh_member_jump_footer_after_action(self) -> None:
        """Restore normal footer bindings after a completed/cancelled number."""
        refresh = getattr(self, "_refresh_agent_footer_bindings_only", None)
        if callable(refresh):
            refresh()

    def _reveal_agent_row(
        self, target_identity: MemberIdentity, *, subject: str = "Member"
    ) -> bool:
        """Reveal a roster target through folds and notify on failure."""
        failure = self._try_reveal_agent_row(target_identity)
        if failure is not None:
            self._notify_member_reveal_failure(failure, subject=subject)
            return False
        return True

    def _try_reveal_agent_row(
        self, target_identity: MemberIdentity
    ) -> AgentRevealFailure | None:
        """Reveal a roster target through folds without issuing a notification."""
        plan, failure = prepare_agent_navigation_target(
            self,
            target_identity,
            require_current=False,
        )
        if plan is None:
            return failure

        from ..agents._agent_tab_jump import (
            ensure_agent_tab_for_identity,
            restore_agent_tab,
        )

        # Capture the source selection and stacks, and save the back-anchor
        # with the source tab key, before switching tabs — otherwise the
        # anchor records the destination tab's remembered row instead of
        # where this jump started.
        old_idx = self.current_idx
        old_group_key = getattr(self, "_current_group_key", None)
        old_agent = (
            self._agents[old_idx]
            if old_group_key is None and 0 <= old_idx < len(self._agents)
            else None
        )
        back_stack = list(getattr(self, "_entry_jump_agents_anchor_stack", ()))
        forward_stack = list(
            getattr(self, "_entry_jump_agents_forward_anchor_stack", ())
        )
        save_anchor = getattr(self, "_save_agents_jump_anchor", None)
        if callable(save_anchor):
            save_anchor()

        previous_tab = ensure_agent_tab_for_identity(self, target_identity)

        outcome = reveal_agent_navigation_target(self, plan)
        reveal = outcome.result
        if reveal is None:
            self._restore_member_jump_history(back_stack, forward_stack)
            restore_agent_tab(self, previous_tab)
            return outcome.failure
        if old_agent is not None and reveal.tree_changed:
            rebase_anchor = getattr(self, "_rebase_latest_agents_jump_anchor", None)
            if callable(rebase_anchor):
                rebase_anchor(old_agent.identity)

        panel_group = getattr(self, "_panel_group", None)
        focus_changed = False
        if panel_group is not None:
            focus_changed = reveal.panel_idx != panel_group.focused_idx
            panel_group.focused_idx = reveal.panel_idx

        # A member jump always descends into the target row, including from an
        # explicitly selected expanded panel.
        self._expanded_panel_focus = False  # type: ignore[attr-defined]

        if old_agent is not None and old_agent.identity != target_identity:
            arm_manual = getattr(self, "_arm_manual_unread_after_departure", None)
            if callable(arm_manual):
                arm_manual(old_agent)

        self._current_group_key = None  # type: ignore[attr-defined]
        self.current_idx = reveal.target_idx
        if hasattr(self, "current_attempt_number"):
            self.current_attempt_number = None
        acknowledge = getattr(self, "_acknowledge_agent_unread", None)
        if callable(acknowledge):
            acknowledge(reveal.target_agent)

        if (
            (old_agent is not None and old_agent.identity == target_identity)
            or old_group_key is not None
            or reveal.structural_changed
            or focus_changed
        ):
            refresh = getattr(self, "_refresh_agents_display", None)
            if callable(refresh):
                try:
                    refresh(list_changed=True, defer_detail=True)
                except TypeError:
                    refresh(list_changed=True)
        return None

    def _restore_member_jump_history(
        self,
        back_stack: list[object],
        forward_stack: list[object],
    ) -> None:
        """Undo the tentative history save when reveal application fails."""
        current_back = getattr(self, "_entry_jump_agents_anchor_stack", None)
        if isinstance(current_back, list):
            current_back[:] = back_stack
        current_forward = getattr(
            self,
            "_entry_jump_agents_forward_anchor_stack",
            None,
        )
        if isinstance(current_forward, list):
            current_forward[:] = forward_stack

    def _notify_member_reveal_failure(
        self,
        failure: AgentRevealFailure | None,
        *,
        subject: str = "Member",
    ) -> None:
        """Preserve the member-jump notification contract after extraction.

        ``subject`` swaps the wording for callers outside the member-roster
        jump (e.g. the Procs tab's monitor-agent jump), without changing the
        default member-jump notifications any existing caller depends on.
        """
        if failure in {
            AgentRevealFailure.TARGET_MISSING,
            AgentRevealFailure.TARGET_AMBIGUOUS,
            AgentRevealFailure.TARGET_FILTERED,
        }:
            self._notify_member_jump(f"{subject} roster changed; jump cancelled")
        elif failure in {
            AgentRevealFailure.PANEL_MISSING,
            AgentRevealFailure.TARGET_NOT_VISIBLE,
        }:
            self._notify_member_jump(f"{subject} is no longer visible")
        else:
            self._notify_member_jump(f"{subject} is no longer available")


__all__ = ["MemberJumpNavigationMixin"]
