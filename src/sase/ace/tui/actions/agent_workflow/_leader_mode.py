"""Leader mode handling for sase's TUI app."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..agents._unread_state import BulkUnreadToggleOutcome
from ..refresh_panel import FULL_HISTORY_MIGRATION_BANNER
from ._types import TabName

if TYPE_CHECKING:
    from ....patch import Patch
    from ...keymaps import KeymapRegistry
    from ...models import Agent


class LeaderModeMixin:
    """Mixin providing leader mode key handling and footer updates."""

    # Type hints for attributes accessed from AceApp (defined at runtime)
    patches: list[Patch]
    current_idx: int
    current_tab: TabName
    marked_indices: set[int]
    _agents: list[Agent]
    _leader_mode_active: bool
    _last_leader_key: str | None
    _keymap_registry: KeymapRegistry

    def action_start_leader_mode(self) -> None:
        """Enter leader mode for quick shortcuts (bound to ,)."""
        self._leader_mode_active = True
        self._update_leader_footer(current_tab=self.current_tab)

    def _handle_leader_key(self, key: str) -> bool:
        """Handle a key press in leader mode.

        Args:
            key: The key that was pressed.

        Returns:
            True if the key was handled, False otherwise.
        """
        # Always exit leader mode
        self._leader_mode_active = False

        if key == "escape":
            # Cancel silently and restore footer
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        leader_keys = self._keymap_registry.leader_mode.keys
        if key == leader_keys["repeat_last"]:
            if self._last_leader_key is None:
                self.notify("No leader command to repeat")  # type: ignore[attr-defined]
                self._refresh_current_tab()  # type: ignore[attr-defined]
                return True
            return LeaderModeMixin._dispatch_leader_key(
                self, self._last_leader_key, remember=False
            )

        return LeaderModeMixin._dispatch_leader_key(self, key, remember=True)

    def _remember_leader_key(self, key: str, *, remember: bool) -> None:
        """Remember a matched raw leader subkey for future repeat dispatch."""
        if remember:
            self._last_leader_key = key

    @staticmethod
    def _begin_leader_perf(app: object, action: str) -> None:
        """Start a key-to-paint sample for a leader key (``SASE_TUI_PERF=1``)."""
        perf_begin = getattr(app, "_jk_perf_begin", None)
        if callable(perf_begin):
            perf_begin(action)

    @staticmethod
    def _finish_leader_perf(app: object) -> None:
        """Schedule the key-to-paint paint marker for a leader key.

        Jumps that move ``current_idx`` already schedule this through the
        index watcher; the duplicate is a harmless no-op because the timer
        holds a single in-flight sample. ``,u`` never moves the cursor, so
        without this its sample would never close.
        """
        perf = getattr(app, "_jk_perf", None)
        if perf is not None:
            call_after_refresh = getattr(app, "call_after_refresh", None)
            if callable(call_after_refresh):
                call_after_refresh(perf.mark_painted)

    @staticmethod
    def _leader_unread_span(app: object, action: str) -> Any:
        """Return the ``leader.unread_jump`` trace span for a jump key."""
        from ...util.trace import tui_trace

        unread_ids: Any = getattr(app, "_unread_completed_agent_ids", set())
        agents = getattr(app, "_agents", [])
        try:
            unread_count = len(unread_ids)
        except TypeError:
            unread_count = -1
        try:
            loaded = len(agents)
        except TypeError:
            loaded = -1
        return tui_trace(
            "leader.unread_jump",
            action=action,
            loaded_agents=loaded,
            unread=unread_count,
        )

    @staticmethod
    def _triple_miss_toast(app: object) -> str:
        """Return the `,j` triple-miss toast, naming the stranded backlog."""
        base = "No unread completed, stopped, or stranded agents"
        try:
            from ...models.agent_stranded import stranded_count_for_agents

            roster = getattr(app, "_agents_with_children", None) or getattr(
                app, "_agents", []
            )
            backlog = stranded_count_for_agents(roster)
        except Exception:  # noqa: BLE001 - toast stays fail-open without I/O.
            backlog = 0
        if backlog <= 0:
            return base
        return (
            f"{base} · ⚐ {backlog} stranded beads have no agent row here "
            "(Beads: status:stranded)"
        )

    @staticmethod
    def _bulk_ack_chord(app: object) -> str:
        """Render the configured bulk-ack leader chord (for example ``,u``).

        The undo toast names the configured keys rather than a hardcoded
        ``,u`` so remapped keymaps still read correctly; falls back to
        ``,u`` when the registry is unavailable.
        """
        try:
            from ...keymaps.display import leader_key_display

            registry = getattr(app, "_keymap_registry", None)
            if registry is not None:
                return leader_key_display(registry, "mark_all_unread_done_agents_read")
        except Exception:
            pass
        return ",u"

    @staticmethod
    def _leader_bulk_ack_span(app: object) -> Any:
        """Return the ``leader.unread_bulk_ack`` trace span for ``,u``."""
        from ...util.trace import tui_trace

        unread_ids: Any = getattr(app, "_unread_completed_agent_ids", set())
        agents = getattr(app, "_agents", [])
        try:
            unread_count = len(unread_ids)
        except TypeError:
            unread_count = -1
        try:
            loaded = len(agents)
        except TypeError:
            loaded = -1
        return tui_trace(
            "leader.unread_bulk_ack",
            loaded_agents=loaded,
            targets=unread_count,
        )

    def _dispatch_leader_key(self, key: str, *, remember: bool) -> bool:
        """Dispatch a non-repeat leader subkey."""
        leader_keys = self._keymap_registry.leader_mode.keys

        search_forward_key = leader_keys.get("search_forward")
        if isinstance(search_forward_key, str) and key == search_forward_key:
            if self.current_tab != "agents":
                self._refresh_current_tab()  # type: ignore[attr-defined]
                return True
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self.action_search_forward()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        archive_key = leader_keys.get("toggle_agents_archive")
        if isinstance(archive_key, str) and key == archive_key:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self.action_toggle_agents_archive()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        hijack_key = leader_keys.get("hijack_agent")
        if isinstance(hijack_key, str) and key == hijack_key:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                self._start_hijack_agent()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        note_key = leader_keys.get("add_bead_note")
        if isinstance(note_key, str) and key == note_key:
            from ..agents._bead_note import add_note_to_selected_row, beads_pane_active

            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                add_note_to_selected_row(self)
            elif beads_pane_active(self):
                self.action_beads_add_note()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        view_key = leader_keys.get("view_bead")
        if isinstance(view_key, str) and key == view_key:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                from ..agents._view_bead import view_selected_bead

                view_selected_bead(self)
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["run_cmd"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab != "artifacts":
                self._refresh_current_tab()  # type: ignore[attr-defined]
                return True
            self._start_bgcmd_from_patch()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["runners"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self.action_show_runners()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys.get("reboot_details"):
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self._refresh_current_tab()  # type: ignore[attr-defined]
            if self.current_tab == "agents":
                self.action_show_reboot_details()  # type: ignore[attr-defined]
            return True

        capacity_inspector_key = leader_keys.get("capacity_inspector")
        if isinstance(capacity_inspector_key, str) and key == capacity_inspector_key:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                self.action_show_capacity_inspector()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["revert_agent"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                self._start_revert_selected_agent()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["kill_mentors"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "artifacts":
                self.action_kill_mentors()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["review_mentors"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "artifacts":
                self._open_mentor_review()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["agent_home"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            # Shortcut for @ → ~ (home): skip the ProjectSelectModal
            self._show_prompt_input_bar_for_home()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["agent_from_cl"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab in {
                "artifacts",
                "patches",
                "changespecs",  # legacy compatibility alias
            }:
                if self.marked_indices:
                    self._start_agents_from_marked()  # type: ignore[attr-defined]
                else:
                    legacy_quick = getattr(
                        self,
                        "_start_agent_from_changespec_quick",  # legacy compatibility alias
                        None,
                    )
                    if callable(legacy_quick):
                        legacy_quick()
                        self._refresh_current_tab()  # type: ignore[attr-defined]
                        return True
                    legacy_quick = getattr(self, "_start_agent_from_patch_quick", None)
                    if callable(legacy_quick):
                        legacy_quick()
                    else:
                        self._start_agent_from_patch_quick()  # type: ignore[attr-defined]
            elif self.current_tab == "agents":
                self._start_agent_from_agent_quick()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["collapse_fold_by_hint"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab != "agents":
                self._refresh_current_tab()  # type: ignore[attr-defined]
                return True
            self.action_collapse_fold_by_hint()  # type: ignore[attr-defined]
            if not getattr(self, "_panel_fold_hint_mode_active", False):
                self._refresh_agent_footer_bindings_only()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["jump_to_next_unread_done_agent"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            LeaderModeMixin._begin_leader_perf(self, ",j")
            if self.current_tab == "agents":
                with LeaderModeMixin._leader_unread_span(self, ",j") as trace:
                    hit = self._jump_to_next_unread_done_agent()  # type: ignore[attr-defined]
                    fell_back = not hit
                    stranded_fallback = False
                    if fell_back:
                        # Try stopped, then stranded, before toasting on a triple miss.
                        hit = self._jump_to_next_stopped_agent()  # type: ignore[attr-defined]
                        if not hit:
                            stranded_fallback = True
                            hit = self._jump_to_next_stranded_agent()  # type: ignore[attr-defined]
                    trace["fallback"] = fell_back
                    trace["stranded_fallback"] = stranded_fallback
                if not hit:
                    self.notify(  # type: ignore[attr-defined]
                        LeaderModeMixin._triple_miss_toast(self)
                    )
                # All three jumps paint their own highlight with detail behind
                # the debouncer; no trailing refresh, even on a triple miss.
            LeaderModeMixin._finish_leader_perf(self)
            return True

        if key == leader_keys["jump_to_next_stopped_agent"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            LeaderModeMixin._begin_leader_perf(self, ",J")
            if self.current_tab == "agents":
                with LeaderModeMixin._leader_unread_span(self, ",J"):
                    hit = self._jump_to_next_stopped_agent()  # type: ignore[attr-defined]
                if not hit:
                    self.notify("No stopped agents")  # type: ignore[attr-defined]
                # Same fast path as ,j: the jump paints its own
                # highlight; no trailing refresh on hit or miss.
            LeaderModeMixin._finish_leader_perf(self)
            return True

        if key == leader_keys["full_history_refresh"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self._open_refresh_panel(  # type: ignore[attr-defined]
                initial_choice="full_history",
                banner=FULL_HISTORY_MIGRATION_BANNER,
            )
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["mark_all_unread_done_agents_read"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            LeaderModeMixin._begin_leader_perf(self, ",u")
            if self.current_tab == "agents":
                with LeaderModeMixin._leader_bulk_ack_span(self):
                    result = self._toggle_all_unread_done_agents_read()  # type: ignore[attr-defined]
                if result.outcome is BulkUnreadToggleOutcome.MARKED_READ:
                    from ..agents._unread_bulk_scope import (
                        BULK_READ_UNDO_WINDOW_SECONDS,
                    )

                    self.notify(  # type: ignore[attr-defined]
                        "Marked "
                        f"{result.count} completed agents read · press "
                        f"{LeaderModeMixin._bulk_ack_chord(self)} within "
                        f"{BULK_READ_UNDO_WINDOW_SECONDS:.0f}s to undo"
                    )
                elif result.outcome is BulkUnreadToggleOutcome.RESTORED_UNREAD:
                    self.notify(  # type: ignore[attr-defined]
                        f"Restored {result.count} completed agents unread"
                    )
                else:
                    self.notify("No unread completed agents")  # type: ignore[attr-defined]
                    self._refresh_current_tab()  # type: ignore[attr-defined]
            else:
                self._refresh_current_tab()  # type: ignore[attr-defined]
            LeaderModeMixin._finish_leader_perf(self)
            return True

        if key == leader_keys["kill_and_edit"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                # Marks take precedence: when any agent is marked, ,x operates on
                # the marked set; otherwise it acts on the focused row.  The raw
                # ``x`` subkey is remembered, so a repeat re-evaluates marks.
                if getattr(self, "_marked_agents", None):
                    self._bulk_kill_marked_agents_and_edit()  # type: ignore[attr-defined]
                else:
                    self._kill_and_edit_agent()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["kill_and_edit_last"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                # Marks are ignored by design: ,X always targets the most
                # recently launched agent this session accepted, never the
                # focused or marked row(s).
                self._kill_and_edit_last_launch()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["clear_comments"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "artifacts":
                self._clear_patch_comments()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["open_prompt_stash"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            # Intentional pump ordering: this async action contains no await;
            # it only spawns its disk-reading coroutine as a retained task.
            self.call_later(self.action_open_prompt_stash)  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["capture_agents_repro"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                self.action_capture_agents_repro()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["toggle_agents_repro_checks"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab == "agents":
                self.action_toggle_agents_repro_checks()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["prompt_history"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self._start_prompt_history_from_last_selection()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["prompt_history_edit_first"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self._start_prompt_history_from_last_selection(edit_first=True)  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["prompt_history_cancelled"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self._start_prompt_history_from_last_selection(show_cancelled=True)  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["agent_run_log"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            if self.current_tab in {
                "artifacts",
                "patches",
                "changespecs",  # legacy compatibility alias
            }:
                self.action_show_agent_run_log()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        # ``models_panel`` (leader ``,m``) replaced the old
        # ``temporary_llm_override`` action; accept the legacy key too so a
        # user keymap override referencing the old action id keeps working.
        if key == leader_keys.get("models_panel") or key == leader_keys.get(
            "temporary_llm_override"
        ):
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self._open_models_panel()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["update_sase"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self.action_update_sase_shortcut()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["update_everything"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self.action_update_everything_shortcut()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        if key == leader_keys["jump_to_last_error"]:
            LeaderModeMixin._remember_leader_key(self, key, remember=remember)
            self.action_jump_to_last_error()  # type: ignore[attr-defined]
            self._refresh_current_tab()  # type: ignore[attr-defined]
            return True

        # Unknown key - just exit mode and restore footer
        self._refresh_current_tab()  # type: ignore[attr-defined]
        return True

    def action_open_models_panel(self) -> None:
        """Open Launch settings (status-row launch-context chips click here)."""
        self._open_models_panel()

    def _open_launch_settings(self) -> None:
        from ...modals.config_hub_session import ConfigHubEntry

        self._open_config_center(  # type: ignore[attr-defined]
            "config",
            config_entry=ConfigHubEntry(subtab="launch"),
        )

    def _refresh_launch_indicators(
        self, *, provider_routing_changed: bool = False
    ) -> None:
        from ...widgets import (
            AliasOverridesIndicator,
            ProviderUsageIndicator,
        )
        from ...widgets.launch_context_source import LaunchContextSource

        _ = provider_routing_changed
        # Refresh the override pills: the gold ``default`` pill (one per
        # tab status row) and the merged ``overrides:`` pill covering alias,
        # priority, and disable facts. A single override action may touch
        # either lane. Every Launch Control write also invalidates the cached
        # launch default so effort and persistent default-model edits land
        # without waiting on the peek token. The gold pill is a render-only
        # view now, so the invalidation goes through the app-scoped source,
        # which rebroadcasts to every mounted view.
        for selector, widget_type in (
            ("#alias-overrides-indicator", AliasOverridesIndicator),
            ("#provider-usage-indicator", ProviderUsageIndicator),
        ):
            try:
                indicator = self.query_one(selector, widget_type)  # type: ignore[attr-defined]
            except Exception:
                continue
            indicator.refresh()
        try:
            source = self.query_one("#launch-context-source", LaunchContextSource)  # type: ignore[attr-defined]
        except Exception:
            return
        source.invalidate_launch_default()

    def _open_models_panel(self) -> None:
        """Open Launch settings (leader ``,m`` by default)."""
        LeaderModeMixin._open_launch_settings(self)

    def _update_leader_footer(self, *, current_tab: TabName = "artifacts") -> None:
        """Update the footer to show leader mode bindings.

        Args:
            current_tab: The currently active tab name.
        """
        from ...widgets import KeybindingFooter
        from ..agents._bead_note import can_add_bead_note
        from ..agents._view_bead import can_view_bead

        has_comments = False
        has_mentor_results = False
        patches = getattr(
            self,
            "patches",
            getattr(self, "changespecs", []),  # legacy compatibility alias
        )
        if (
            current_tab
            in {
                "artifacts",
                "patches",
                "changespecs",  # legacy compatibility alias
            }
            and patches
        ):
            cs = patches[self.current_idx]
            has_comments = bool(cs.comments)
            if cs.mentors:
                for entry in cs.mentors:
                    if entry.status_lines:
                        for sl in entry.status_lines:
                            if sl.status in ("COMMENTED", "FAILED"):
                                has_mentor_results = True
                                break
                    if has_mentor_results:
                        break

        has_unread_completed_agent = False
        has_bulk_read_undo = False
        has_stopped_agent = False
        can_hijack_selected_agent = False
        has_revertable_agent = False
        marked_agent_count = 0
        has_live_launch_record = False
        if current_tab == "agents":
            from ...models.agent_status import is_revertable_agent_status
            from ._launch_records import latest_live_launch_record

            agent = self._get_selected_agent()  # type: ignore[attr-defined]
            if agent is not None:
                has_revertable_agent = is_revertable_agent_status(agent.status)
                from ..agents._hijack_decision import (
                    cheap_hijack_ingress_available,
                    hijack_ingress_available_for_footer,
                )

                schedule_hijack = getattr(self, "_schedule_hijack_decision", None)
                if callable(schedule_hijack) and cheap_hijack_ingress_available(agent):
                    schedule_hijack(agent)
                can_hijack_selected_agent = hijack_ingress_available_for_footer(
                    self, agent
                )
            has_unread_completed_agent = self._has_unread_completed_agent()  # type: ignore[attr-defined]
            has_bulk_read_undo = self._has_bulk_read_undo_available()  # type: ignore[attr-defined]
            has_stopped_agent = self._has_stopped_agent()  # type: ignore[attr-defined]
            marked_agent_count = len(getattr(self, "_marked_agents", set()))
            has_live_launch_record = latest_live_launch_record(self) is not None

        try:
            footer = self.query_one("#keybinding-footer", KeybindingFooter)  # type: ignore[attr-defined]
            footer.update_leader_bindings(
                current_tab=current_tab,
                has_comments=has_comments,
                has_mentor_results=has_mentor_results,
                has_unread_completed_agent=has_unread_completed_agent,
                has_bulk_read_undo_available=has_bulk_read_undo,
                has_stopped_agent=has_stopped_agent,
                can_hijack_selected_agent=can_hijack_selected_agent,
                can_add_bead_note=can_add_bead_note(self),
                can_view_bead=can_view_bead(self),
                has_revertable_agent=has_revertable_agent,
                marked_agent_count=marked_agent_count,
                has_live_launch_record=has_live_launch_record,
            )
        except Exception:
            pass
