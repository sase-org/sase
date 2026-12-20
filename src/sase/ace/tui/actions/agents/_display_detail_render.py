"""Agent detail-panel rendering and refresh-event helpers."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from ...util.trace import tui_trace
from ...widgets.prompt_panel_messages import (
    AgentDetailHeaderEnriched,
    ClanSectionSnapshotLoaded,
    TribeSectionSnapshotLoaded,
)
from ._display_helpers import (
    TabName,
    agents_inbox_detail_allowed,
    cancel_inbox_detail_debounce,
    schedule_owned_inbox_detail_update,
    scheduled_agents_detail_is_current,
)

if TYPE_CHECKING:
    from sase.memory.legacy_glossary_read_report import GlossaryReadReportSpec
    from sase.memory.memory_read_report import MemoryReadReportSpec

    from ...artifact_reads import ArtifactReadRefSpec
    from ...models import Agent
    from ...llm_calls.report import SlowToolCallReportSpec
    from ...util.debounce import DetailPanelDebouncer
    from ...widgets import AgentDetail, KeybindingFooter
    from ...widgets.prompt_panel._agent_display_state import CommitViewSpec

log = logging.getLogger(__name__)


def _projected_detail_row_version(agent: Agent) -> tuple[object, ...]:
    """Snapshot compact facts that identify the selected row generation."""
    return (
        agent.identity,
        agent.record_shape,
        agent.index_record_dir,
        agent.status,
        agent.pid,
        agent.process_identity,
        agent.raw_suffix,
        repr(agent.step_output),
    )


class AgentDetailRenderMixin:
    """Render and refresh the selected agent's detail panel."""

    current_attempt_number: int | None
    current_tab: TabName
    refresh_interval: int
    _agent_detail_debouncer: DetailPanelDebouncer
    _hint_mode_active: bool
    _hint_mappings: dict[int, str]
    _hint_commit_views: dict[int, CommitViewSpec]
    _hint_tool_call_reports: dict[str, SlowToolCallReportSpec]
    _hint_glossary_reports: dict[str, GlossaryReadReportSpec]
    _hint_memory_reports: dict[str, MemoryReadReportSpec]
    _hint_memory_version_pins: dict[int, object]
    _hint_artifact_read_refs: dict[str, ArtifactReadRefSpec]

    if TYPE_CHECKING:

        def _sync_agents_onboarding(
            self,
            *,
            agent_detail: AgentDetail | None = None,
            footer_widget: KeybindingFooter | None = None,
        ) -> bool: ...

        def _apply_agent_footer_update(
            self,
            agent_detail: AgentDetail,
            footer_widget: KeybindingFooter,
            current_agent: Agent | None,
        ) -> None: ...

    def _focused_tribe_panel_context(self) -> object | None:
        """Resolve whole-panel focus without constructing its document."""
        for resolver_name in (
            "_resolve_focused_panel",
            "_resolve_focused_collapsed_panel",
        ):
            resolver = getattr(self, resolver_name, None)
            focus = resolver() if callable(resolver) else None
            if focus is not None:
                return focus
        return None

    def _apply_tribe_summary(
        self,
        agent_detail: AgentDetail,
        footer_widget: KeybindingFooter | None = None,
        *,
        cheap: bool = False,
    ) -> bool:
        """Render the live tribe document when whole-panel focus is active."""
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: no Inbox-originated summary
            # rendering (immediate, debounced, or refresh-driven) may paint.
            return False
        if cheap:
            try:
                focus = self._focused_tribe_panel_context()
            except Exception:
                focus = None
            if focus is not None:
                focus_identity = getattr(focus, "container_identity", None)
                shows_complete = getattr(
                    agent_detail, "shows_complete_tribe_document", None
                )
                try:
                    if callable(shows_complete) and bool(
                        shows_complete(focus_identity)
                    ):
                        return True
                except Exception:
                    pass
        resolver = getattr(self, "_focused_tribe_summary", None)
        snapshot = resolver(with_entry_target=not cheap) if callable(resolver) else None
        if snapshot is None:
            return False
        agent_detail.show_tribe_summary(snapshot, cheap=cheap)
        if footer_widget is not None:
            self._apply_agent_footer_update(agent_detail, footer_widget, None)
        return True

    def _apply_agent_detail_immediate(self) -> bool:
        """Update the detail surface without spawning agent-detail workers.

        Returns True only when no debounced agent-detail phase is required.
        Tribe and clan documents stay on the debounced path because rebuilding
        their multi-section detail on every j/k tick can delay the selection
        highlight's next paint.
        """
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: Inbox-originated immediate
            # rendering (including onboarding and summary paths below) stays
            # out. True means no debounced phase is required.
            return True
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail, KeybindingFooter

        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except NoMatches:
            return False

        if self._sync_agents_onboarding(agent_detail=agent_detail):
            return False

        footer_widget = None
        try:
            footer_widget = self.query_one("#keybinding-footer", KeybindingFooter)  # type: ignore[attr-defined]
        except NoMatches:
            pass
        if self._apply_tribe_summary(
            agent_detail,
            footer_widget,
            cheap=True,
        ):
            return False

        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        self._sync_selected_named_proc_detail_proc(current_agent)
        if current_agent is None:
            self._render_agents_detail_empty(agent_detail)
            return False
        if current_agent.is_clan_container:
            return False
        if self._defer_projected_record_detail(current_agent):
            return False
        if self._should_render_agent_detail_with_hints():
            self._render_agent_detail_with_hints(agent_detail, current_agent)
            return False
        agent_detail.update_display_immediate(
            current_agent, attempt_number=self.current_attempt_number
        )
        return False

    def watch_theme(self, old: str | None = None, new: str | None = None) -> None:
        """Rebuild authored-prompt caches so theme-derived colors cannot go stale."""
        try:
            parent = getattr(super(), "watch_theme", None)
        except TypeError:
            parent = None
        if callable(parent):
            parent(old, new)
        if getattr(self, "current_tab", None) != "agents":
            return
        self._refresh_agent_focus_detail(render_immediate=False)

    def _refresh_agent_focus_detail(self, *, render_immediate: bool = True) -> None:
        """Repaint info/detail after focus changes and debounce full documents.

        Selected-tribe ``j``/``k`` navigation suppresses even the cheap
        prompt repaint: changing that document forces a layout before the
        selected-panel chrome can paint. Other focus transitions retain the
        immediate header path.

        Runtime-state init assigns ``theme`` while ``current_tab`` is already
        ``agents`` and before the detail debouncer exists; skip until then so
        the first theme application cannot schedule a timer or crash.
        """
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: hidden Inbox focus paths
            # must neither paint immediately nor disturb the Archive's
            # pending hydration on the shared debouncer.
            return
        debouncer = getattr(self, "_agent_detail_debouncer", None)
        if debouncer is None:
            return
        if not render_immediate:
            schedule_owned_inbox_detail_update(self)
            return
        update_info = getattr(self, "_update_agents_info_panel", None)
        if callable(update_info):
            update_info()
        if self._apply_agent_detail_immediate():
            cancel_inbox_detail_debounce(self)
            return
        schedule_owned_inbox_detail_update(self)

    def _refresh_tribe_summary_only(self) -> bool:
        """Rebuild only an active tribe after mark/unread state changes."""
        if not agents_inbox_detail_allowed(self):
            return False
        resolver = getattr(self, "_focused_tribe_summary", None)
        snapshot = resolver() if callable(resolver) else None
        if snapshot is None:
            return False
        try:
            focus = self._focused_tribe_panel_context()
        except Exception:
            focus = None
        if focus is not None:
            prompt_active = getattr(self, "_prompt_input_active", None)
            try:
                is_active = bool(prompt_active()) if callable(prompt_active) else False
            except Exception:
                is_active = False
            if is_active:
                try:
                    schedule_owned_inbox_detail_update(self)
                except Exception:
                    pass
                return True
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail

        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except NoMatches:
            return False
        agent_detail.show_tribe_summary(snapshot)
        return True

    def _fire_debounced_detail_update(self) -> None:
        """Apply the debounced detail update once the j/k burst quiesces."""
        if not scheduled_agents_detail_is_current(self):
            # The view switched since this update was scheduled: drop it
            # instead of repainting a panel owned by the other view.
            return
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: drop Inbox-originated
            # debounced work, including workers started before the switch.
            return
        nav_gate = getattr(self, "_nav_gate", None)
        is_navigating = getattr(nav_gate, "is_navigating", None)
        if callable(is_navigating) and is_navigating():
            # The 150 ms detail timer can land between individually painted
            # keys while the wider navigation activity window is still open.
            # Keep this pump callback thin and try again after another quiet
            # interval instead of laying out a document mid-navigation.
            schedule_owned_inbox_detail_update(self)
            return
        try:
            tribe_focus = self._focused_tribe_panel_context()
        except Exception:
            tribe_focus = None
        if tribe_focus is not None:
            prompt_active = getattr(self, "_prompt_input_active", None)
            try:
                input_active = (
                    bool(prompt_active()) if callable(prompt_active) else False
                )
            except Exception:
                input_active = False
            if input_active:
                schedule_owned_inbox_detail_update(self)
                return
        update_info = getattr(self, "_update_agents_info_panel", None)
        if callable(update_info):
            update_info()
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail, KeybindingFooter

        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
            footer_widget = self.query_one("#keybinding-footer", KeybindingFooter)  # type: ignore[attr-defined]
        except NoMatches:
            log.debug("debounced detail update skipped: widget tree unavailable")
            return

        self._apply_agent_detail_update(agent_detail, footer_widget)

    def _apply_agent_detail_update(
        self,
        agent_detail: AgentDetail,
        footer_widget: KeybindingFooter,
    ) -> None:
        """Apply the expensive agent detail panel and footer updates.

        Args:
            agent_detail: The agent detail panel widget.
            footer_widget: The keybinding footer widget.
        """
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: no Inbox debounced update,
            # footer repaint, or hydration follow-up may paint.
            return
        if self._sync_agents_onboarding(
            agent_detail=agent_detail, footer_widget=footer_widget
        ):
            return

        if self._apply_tribe_summary(agent_detail, footer_widget):
            return

        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        self._sync_selected_named_proc_detail_proc(current_agent)
        if current_agent is not None:
            from ._loading_helpers import hydrate_agent_attempt_history

            if (
                not current_agent.is_clan_container
                and self._defer_projected_record_detail(current_agent)
            ):
                self._apply_agent_footer_update(
                    agent_detail, footer_widget, current_agent
                )
                return

            from ...models.agent_groups import GroupingMode
            from ._display_panel_widgets_keys import painted_row_facts

            grouping_mode = getattr(self, "_grouping_mode", GroupingMode.STANDARD)
            before_facts = (
                None
                if current_agent.is_clan_container
                else painted_row_facts(current_agent, grouping_mode)
            )
            changed = (
                False
                if current_agent.is_clan_container
                else hydrate_agent_attempt_history(current_agent)
            )
            if changed:
                self._invalidate_agent_panel_cache()  # type: ignore[attr-defined]
                if (
                    before_facts is not None
                    and painted_row_facts(current_agent, grouping_mode) != before_facts
                ):
                    refresh = getattr(self, "_refresh_panel_widgets", None)
                    if callable(refresh):
                        refresh(jump_hints=None)
                    debounce = getattr(self, "_refresh_agents_display_debounced", None)
                    if callable(debounce):
                        debounce()
            if self._should_render_agent_detail_with_hints():
                self._render_agent_detail_with_hints(agent_detail, current_agent)
            else:
                agent_detail.update_display(
                    current_agent,
                    stale_threshold_seconds=self.refresh_interval,
                    attempt_number=self.current_attempt_number,
                )
        else:
            self._render_agents_detail_empty(agent_detail)

        self._apply_agent_footer_update(agent_detail, footer_widget, current_agent)

    def _render_agents_detail_empty(self, agent_detail: AgentDetail) -> None:
        """Render the empty detail: the active tab's cause, else the default.

        With the tab strip up, an empty active tab names its empty cause
        (genuinely empty, query-hidden, or unavailable feed) instead of the
        generic empty state. Falls back to the default on any failure so
        the detail panel never goes blank.
        """
        show_tab_empty = getattr(self, "_show_active_tab_empty_state", None)
        if callable(show_tab_empty):
            try:
                if show_tab_empty(agent_detail):
                    return
            except Exception:
                pass
        agent_detail.show_empty()

    def _defer_projected_record_detail(self, current_agent: Agent) -> bool:
        """Start full-record hydration and defer detail rendering while pending."""
        import weakref

        from ...models._projected_record import (
            mark_projected_agent_hydration_attempted,
            mark_projected_agent_hydration_pending,
            projected_agent_needs_hydration,
            projected_agent_waiting_for_hydration,
        )
        from ...util.pump_tasks import spawn_pump_free_task

        selected_ref = getattr(self, "_projected_record_selected_agent_ref", None)
        selected_before = selected_ref() if callable(selected_ref) else None
        selection_generation = getattr(
            self, "_projected_record_selection_generation", 0
        )
        if selected_before is not current_agent:
            selection_generation += 1
            self._projected_record_selection_generation = selection_generation  # type: ignore[attr-defined]
            self._projected_record_selected_agent_ref = weakref.ref(current_agent)  # type: ignore[attr-defined]

        if not projected_agent_waiting_for_hydration(current_agent):
            return False
        if not projected_agent_needs_hydration(current_agent):
            return True

        mark_projected_agent_hydration_pending(current_agent, True)
        task = spawn_pump_free_task(
            self,
            self._hydrate_projected_record_detail(
                current_agent.identity,
                current_agent,
                _projected_detail_row_version(current_agent),
                selection_generation,
                getattr(self, "current_tab", None),
            ),
            name="agents.projected_record_hydration",
            registry_attr="_projected_record_hydration_tasks",
        )
        if task is None:
            mark_projected_agent_hydration_pending(current_agent, False)
            mark_projected_agent_hydration_attempted(current_agent)
            return False
        return True

    async def _hydrate_projected_record_detail(
        self,
        agent_identity: tuple[object, ...],
        agent: Agent,
        row_version: tuple[object, ...],
        selection_generation: int,
        selected_tab: object,
    ) -> None:
        """Load detail off-pump, then apply only to its current row generation."""
        from ...models._projected_record import (
            apply_projected_agent_record,
            load_projected_agent_record,
            mark_projected_agent_hydration_attempted,
            mark_projected_agent_hydration_pending,
        )

        artifact_dir = agent.index_record_dir
        if not artifact_dir:
            mark_projected_agent_hydration_pending(agent, False)
            mark_projected_agent_hydration_attempted(agent)
            return
        try:
            record, retryable = await asyncio.to_thread(
                load_projected_agent_record,
                artifact_dir,
            )
        finally:
            mark_projected_agent_hydration_pending(agent, False)

        if (
            not agents_inbox_detail_allowed(self)
            or getattr(self, "current_tab", None) != selected_tab
            or getattr(self, "_projected_record_selection_generation", 0)
            != selection_generation
        ):
            return
        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if (
            current_agent is not agent
            or current_agent.identity != agent_identity
            or current_agent.index_record_dir != artifact_dir
            or _projected_detail_row_version(current_agent) != row_version
        ):
            return
        if record is None:
            if not retryable:
                mark_projected_agent_hydration_attempted(agent)
                schedule_owned_inbox_detail_update(self)
            return
        from ...models.agent_groups import GroupingMode
        from ._display_panel_widgets_keys import painted_row_facts

        grouping_mode = getattr(self, "_grouping_mode", GroupingMode.STANDARD)
        before_facts = painted_row_facts(agent, grouping_mode)
        if not apply_projected_agent_record(
            agent,
            record,
            expected_artifact_dir=artifact_dir,
        ):
            return
        self._invalidate_agent_panel_cache()  # type: ignore[attr-defined]
        if painted_row_facts(agent, grouping_mode) != before_facts:
            refresh = getattr(self, "_refresh_panel_widgets", None)
            if callable(refresh):
                refresh(jump_hints=None)
            debounce = getattr(self, "_refresh_agents_display_debounced", None)
            if callable(debounce):
                debounce()
        self._kick_fast_lane_for_projected_row(agent)
        schedule_owned_inbox_detail_update(self)

    def _kick_fast_lane_for_projected_row(self, agent: Agent) -> None:
        """Refresh a hydrated projected row and start Fast-Lane enrichment.

        Hydration already paid the record load, so the row must not wait
        another 150 ms for Fast-Lane: update the immediate header when needed,
        then kick the panel's enrichment worker so Fast-Lane lanes resolve
        ahead of the debounced full update (which still follows for the rest).
        If a complete document for this subject is already shown, only
        enrichment is kicked and that document stays intact.
        """
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail

        if not agents_inbox_detail_allowed(self):
            return
        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except (NoMatches, KeyError, LookupError):
            return
        try:
            if agent_detail._current_attempt_number is not None:  # type: ignore[attr-defined]
                return
        except Exception:
            pass
        try:
            agent_detail.update_display_immediate(agent)
        except Exception:
            return
        try:
            prompt_panel = agent_detail.query_one("#agent-prompt-panel")
        except Exception:
            return
        try:
            set_context = getattr(prompt_panel, "set_agent_detail_render_context", None)
            if callable(set_context):
                set_context(
                    generation=agent_detail._agent_detail_generation,  # type: ignore[attr-defined]
                    attempt_view_mode=agent_detail._attempt_view_mode,  # type: ignore[attr-defined]
                    attempt_pinned_number=agent_detail._current_attempt_number,  # type: ignore[attr-defined]
                    is_current=agent_detail._is_agent_detail_render_current,  # type: ignore[attr-defined]
                )
        except Exception:
            pass
        kick = getattr(
            prompt_panel, "_start_agent_detail_header_enrichment_from_context", None
        )
        if callable(kick):
            try:
                kick(agent)
            except Exception:
                pass

    def _sync_selected_named_proc_detail_proc(
        self, current_agent: Agent | None
    ) -> None:
        """Ask the proc observer to hydrate log output for the selected named proc."""
        proc_id = (
            current_agent.proc_id
            if current_agent is not None and current_agent.is_named_proc
            else None
        )
        if getattr(self, "_selected_named_proc_detail_proc_id", None) == proc_id:
            return
        self._selected_named_proc_detail_proc_id = proc_id  # type: ignore[attr-defined]
        observer = getattr(self, "_proc_observer", None)
        old_token = getattr(self, "_selected_named_proc_tail_token", None)
        if old_token is not None:
            unsubscribe = getattr(observer, "unsubscribe_tail", None)
            if callable(unsubscribe):
                unsubscribe(old_token)
            self._selected_named_proc_tail_token = None  # type: ignore[attr-defined]
        if observer is None:
            return
        if proc_id is not None:
            subscribe = getattr(observer, "subscribe_tail", None)
            if callable(subscribe):
                self._selected_named_proc_tail_token = subscribe(proc_id)  # type: ignore[attr-defined]
                return
        set_detail_proc = getattr(observer, "set_detail_proc", None)
        request_poll = getattr(observer, "request_poll", None)
        if callable(set_detail_proc):
            set_detail_proc(proc_id)
        if callable(request_poll):
            request_poll()

    def _should_render_agent_detail_with_hints(self) -> bool:
        """Return whether Agents-tab detail repaints preserve active hints."""
        return self.current_tab == "agents" and bool(
            getattr(self, "_hint_mode_active", False)
        )

    def _render_agent_detail_with_hints(
        self,
        agent_detail: AgentDetail,
        current_agent: Agent,
    ) -> None:
        """Render the Agents detail prompt with hints and refresh hint state."""
        ready = getattr(self, "_agent_hint_render_ready", None)
        if ready is not None and not ready.is_set():
            return
        with tui_trace("agents.view_hints_refresh") as extra:
            extra["agent_session_container"] = (
                current_agent.is_agent_session_container_row
            )
            is_current = getattr(agent_detail, "hint_document_is_current", None)
            if callable(is_current) and is_current(current_agent):
                extra["cache"] = "current"
                return
            hint_render = agent_detail.update_display_with_hints(current_agent)
            extra["cache"] = "rebuilt"
            extra["hints"] = len(hint_render.file_hints)
            extra["commit_views"] = len(hint_render.commit_views)
            self._hint_mappings = hint_render.file_hints
            self._hint_commit_views = hint_render.commit_views
            self._hint_tool_call_reports = hint_render.tool_call_reports
            self._hint_glossary_reports = hint_render.glossary_reports
            self._hint_memory_reports = hint_render.memory_reports
            self._hint_memory_version_pins = hint_render.memory_version_pins
            self._hint_artifact_read_refs = hint_render.artifact_read_refs

    def on_agent_detail_header_enriched(
        self,
        message: AgentDetailHeaderEnriched,
    ) -> None:
        """Repaint an enriched header without clobbering active view hints.

        Detail-header enrichment now publishes once per resolved lane batch
        (bead sase-l6.4) rather than once at the very end, so this handler
        can fire several times for one selection. The non-hint branch
        routes the repaint through the shared detail debouncer -- the same
        mechanism ``on_clan_section_snapshot_loaded`` already uses below --
        so a burst of batch publishes collapses to one paint instead of
        rebuilding the document per batch. The hint-mode branch stays
        immediate (hint numbering must never lag what is on screen) but
        gains a second escape hatch: even with a typed hint value, a
        publish that finished the *last* lane is still allowed through, so
        a hint session started mid-stream is not stuck on a partial
        document until the user clears the input.
        """
        from textual.css.query import NoMatches
        from textual.widgets import Input

        from ...widgets import AgentDetail

        if self._focused_tribe_panel_context() is not None:
            return
        if not agents_inbox_detail_allowed(self):
            return
        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if current_agent is None or current_agent.identity != message.agent_identity:
            return

        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except (NoMatches, KeyError, LookupError):
            return

        if self._should_render_agent_detail_with_hints():
            try:
                hint_input = self.query_one("#hint-input", Input)  # type: ignore[attr-defined]
            except (NoMatches, KeyError, LookupError):
                hint_input = None
            hint_empty = hint_input is None or not hint_input.value
            if hint_empty or agent_detail.detail_header_summary_complete(current_agent):
                self._render_agent_detail_with_hints(agent_detail, current_agent)
        elif not message.content_changed:
            message.stop()
            return
        elif message.fast_lane and not self._is_navigating_for_fast_lane():
            self._schedule_fast_lane_detail_repaint()
        else:
            schedule_owned_inbox_detail_update(self)
        message.stop()

    def _is_navigating_for_fast_lane(self) -> bool:
        """Return whether a navigation burst should keep the debounced path."""
        nav_gate = getattr(self, "_nav_gate", None)
        is_navigating = getattr(nav_gate, "is_navigating", None)
        if not callable(is_navigating):
            return False
        try:
            return bool(is_navigating())
        except Exception:
            return False

    def _schedule_fast_lane_detail_repaint(self) -> None:
        """Repaint Fast-Lane arrivals on the next UI turn, coalesced.

        A burst of Fast-Lane publishes collapses to one direct
        ``_apply_agent_detail_update`` instead of paying a second 150 ms
        ``DetailPanelDebouncer`` wait per arrival; Slow-Lane arrivals keep
        the debounced coalescing path.
        """
        if getattr(self, "_fast_lane_repaint_scheduled", False):
            return
        self._fast_lane_repaint_scheduled = True  # type: ignore[attr-defined]
        call_after_refresh = getattr(self, "call_after_refresh", None)
        if not callable(call_after_refresh):
            self._fast_lane_repaint_scheduled = False  # type: ignore[attr-defined]
            schedule_owned_inbox_detail_update(self)
            return
        call_after_refresh(self._apply_fast_lane_detail_repaint)

    def _apply_fast_lane_detail_repaint(self) -> None:
        """Apply one coalesced Fast-Lane repaint directly."""
        self._fast_lane_repaint_scheduled = False  # type: ignore[attr-defined]
        if not agents_inbox_detail_allowed(self):
            return
        if self._focused_tribe_panel_context() is not None:
            return
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail, KeybindingFooter

        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if current_agent is None:
            return
        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
            footer_widget = self.query_one("#keybinding-footer", KeybindingFooter)  # type: ignore[attr-defined]
        except (NoMatches, KeyError, LookupError):
            return
        self._apply_agent_detail_update(agent_detail, footer_widget)

    def on_clan_section_snapshot_loaded(
        self,
        message: ClanSectionSnapshotLoaded,
    ) -> None:
        """Debounce the repaint for a current clan enrichment result."""
        if not agents_inbox_detail_allowed(self):
            return
        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if (
            current_agent is None
            or not current_agent.is_clan_container
            or current_agent.identity != message.agent_identity
        ):
            return
        schedule_owned_inbox_detail_update(self)
        message.stop()

    def on_tribe_section_snapshot_loaded(
        self,
        message: TribeSectionSnapshotLoaded,
    ) -> None:
        """Debounce repaint only while the enriched tribe remains focused."""
        if not agents_inbox_detail_allowed(self):
            return
        focus = self._focused_tribe_panel_context()
        if (
            focus is None
            or getattr(focus, "container_identity", None) != message.panel_identity
        ):
            return
        schedule_owned_inbox_detail_update(self)
        message.stop()
