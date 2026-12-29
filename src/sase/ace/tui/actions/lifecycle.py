"""Lifecycle, quit, and selection-persistence methods for sase's TUI app."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from ..util.shutdown import request_shutdown

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ...patch import Patch
    from ..modals.notification_modal_tags import NotificationTagTab
    from ..quit_impact import TuiExitImpact
    from ..util.gc_policy import GCPolicy
    from ..util.gc_telemetry import GCTelemetry
    from textual.timer import Timer

# Type alias for tab names (used in type hints)
TabName = Literal["artifacts", "agents", "services"]
type NotificationActivityCursor = tuple[str, str]
type NotificationStartupState = tuple[
    set[str],
    set[NotificationActivityCursor],
    list[NotificationTagTab],
]


class LifecycleMixin:
    """Mixin providing quit, selection persistence, and agent tracking init."""

    # Type hints for attributes accessed from AceApp (defined at runtime)
    patches: list[Patch]
    current_idx: int
    current_tab: TabName
    _patches_last_idx: int
    _last_unread_ids: set[str]
    _delivered_notification_activity_cursors: set[NotificationActivityCursor]
    _startup_deferred_fallback_timer: Timer | None
    _gc_telemetry: GCTelemetry | None
    _gc_policy: GCPolicy | None

    def on_unmount(self) -> None:
        """Clean up resources when Textual tears the app down."""
        from .agent_workflow._types import cancel_relaunch_hold_preparations

        cancel_relaunch_hold_preparations(self)
        try:
            from sase.bead.relaunch_hold import release_tui_relaunch_holds

            release_tui_relaunch_holds()
        except Exception:  # noqa: BLE001 - relaunch cleanup is best-effort.
            pass
        from ..util.heap import stop_tui_heap_sampler
        from ..util.pump_tasks import cancel_pump_free_tasks
        from ..util.trace import set_startup_window

        try:
            from sase.footprint._tui import flush_now

            flush_now()
        except Exception:
            pass
        set_startup_window(False)
        try:
            self._artifacts_discovery_teardown = True  # type: ignore[attr-defined]
        except Exception:
            pass
        stop_tui_heap_sampler(self)
        stop_capacity_feed = getattr(self, "_stop_machine_capacity_report_feed", None)
        if callable(stop_capacity_feed):
            stop_capacity_feed()
        self._stop_gc_policy()
        self._stop_gc_telemetry()
        fallback_timer = getattr(self, "_startup_deferred_fallback_timer", None)
        self._startup_deferred_fallback_timer = None
        if fallback_timer is not None:
            try:
                fallback_timer.stop()
            except Exception:
                pass
        cancel_monitor_backstop = getattr(
            self, "_cancel_monitor_reconcile_backstop", None
        )
        if callable(cancel_monitor_backstop):
            cancel_monitor_backstop()
        cancel_patch_follow_up = getattr(
            self, "_cancel_patches_refresh_follow_up_timer", None
        )
        if callable(cancel_patch_follow_up):
            cancel_patch_follow_up()
        from .patch._relation_index import clear_patch_relation_index_memo
        from ..relations._native_link_index import clear_native_link_index_cache

        clear_patch_relation_index_memo()
        clear_native_link_index_cache()
        cancel_agent_hint_render = getattr(
            self, "_cancel_agent_hint_render_tasks", None
        )
        if callable(cancel_agent_hint_render):
            cancel_agent_hint_render()
        cancel_notification_deadlines = getattr(
            self, "_cancel_notification_deadline_coordinator", None
        )
        if callable(cancel_notification_deadlines):
            cancel_notification_deadlines()
        from .agents._archive_controller import cancel_archive_controller

        cancel_archive_controller(self)
        cancel_pump_free_tasks(self)
        from .agents._archive_view import invalidate_agents_detail_ownership

        invalidate_agents_detail_ownership(self)
        from ..models._projected_record_detail import (
            release_projected_agent_detail,
        )

        for agent in tuple(getattr(self, "_agents", ()) or ()):
            release_projected_agent_detail(agent)
        shutdown_hijack = getattr(self, "_shutdown_hijack_decision_executor", None)
        if callable(shutdown_hijack):
            shutdown_hijack()
        from ..widgets.prompt_panel._agent_display_header_worker import (
            shutdown_app_header_enrichment_service,
        )

        shutdown_app_header_enrichment_service(self)
        try:
            from ..models._agent_associated_plan_cache import (
                clear_agent_plan_enrichment_peek_cache,
            )

            clear_agent_plan_enrichment_peek_cache()
        except Exception:
            pass
        getattr(self, "_link_chip_requests", set()).clear()
        self._stop_tui_stall_watchdog()
        stop_watcher = getattr(self, "_stop_artifact_watcher", None)
        if stop_watcher is not None:
            stop_watcher()
        stop_prompt_watcher = getattr(self, "_stop_prompt_source_watcher", None)
        if stop_prompt_watcher is not None:
            stop_prompt_watcher()
        cancel_discovery = getattr(
            self, "_cancel_pending_artifact_file_discovery", None
        )
        if cancel_discovery is not None:
            cancel_discovery()
        cancel_content_search = getattr(
            self, "_cancel_pending_content_search_refresh", None
        )
        if cancel_content_search is not None:
            cancel_content_search()
        from sase.ace.tui.models._loaders._json_cache import (
            shutdown_loader_executor,
        )
        from sase.logs import flush_toasts

        flush_toasts(timeout=1.0)
        stop_proc_observer = getattr(self, "_stop_proc_observer", None)
        if stop_proc_observer is not None:
            stop_proc_observer()
        shutdown_loader_executor()
        restore_artifact_decoration = getattr(
            self, "_restore_artifact_file_tmux_decoration", None
        )
        if restore_artifact_decoration is not None:
            restore_artifact_decoration(notify_warnings=False)
        restore_artifact_signal = getattr(
            self, "_restore_artifact_file_viewer_close_signal_handler", None
        )
        if restore_artifact_signal is not None:
            restore_artifact_signal()
        restore_screenshot_signal = getattr(
            self, "_restore_screenshot_export_signal_handler", None
        )
        if restore_screenshot_signal is not None:
            restore_screenshot_signal()

    def _read_unread_notification_ids(self) -> set[str]:
        """Read active-unread (non-silent, non-muted) notification ids from disk.

        Pure disk I/O with no widget access — safe to call from a worker
        thread (e.g. via ``asyncio.to_thread``) during startup so the
        Textual event loop stays free for the startup stopwatch to tick.
        """
        from sase.notifications import read_notification_snapshot

        notifications = read_notification_snapshot().notifications
        return {
            n.id for n in notifications if not n.read and not n.silent and not n.muted
        }

    def _read_notifications_for_startup(self) -> NotificationStartupState:
        """Single-pass disk read returning unread IDs, delivered cursors, and tabs.

        Avoids parsing the JSONL twice during startup (once for the unread-id
        seed, once for the indicator's per-tab counts).
        """
        from sase.notifications import (
            notification_activity_cursor,
            read_notification_snapshot,
        )

        from ..modals.notification_modal_tags import notification_tabs_from_core

        snapshot = read_notification_snapshot()
        notifications = snapshot.notifications
        unread_ids: set[str] = set()
        delivered_activity_cursors: set[NotificationActivityCursor] = set()
        for n in notifications:
            if n.read or n.silent:
                continue
            if not n.muted:
                unread_ids.add(n.id)
                delivered_activity_cursors.add(notification_activity_cursor(n))
        return (
            unread_ids,
            delivered_activity_cursors,
            notification_tabs_from_core(getattr(snapshot, "tabs", [])),
        )

    def _initialize_agent_tracking(
        self,
        state: NotificationStartupState | None = None,
    ) -> None:
        """Seed unread-id tracker and notification tabs from preloaded state.

        ``state`` is ``(unread_ids, delivered_activity_cursors, tabs)``, where
        ``tabs`` are the notification-panel tabs in panel order; when ``None``
        we read from disk inline (kept for callers outside the startup path).
        Seeding the activity cursors prevents bell/toast for notifications
        that were already unread when the TUI started.
        """
        from ..widgets import NotificationIndicator

        if state is None:
            state = self._read_notifications_for_startup()
        unread_ids, delivered_activity_cursors, tabs = state
        self._last_unread_ids = unread_ids
        self._delivered_notification_activity_cursors = delivered_activity_cursors

        indicator = self.query_one("#notification-indicator", NotificationIndicator)  # type: ignore[attr-defined]
        indicator.set_tabs(tabs)

    def _save_current_selection(self) -> None:
        """Save the currently selected Patch name."""
        from ...last_selection import save_last_selection

        if self.patches:
            if self.current_tab == "artifacts":
                idx = min(self.current_idx, len(self.patches) - 1)
            else:
                idx = min(self._patches_last_idx, len(self.patches) - 1)
            patch = self.patches[idx]
            save_last_selection(patch.name)
            self._save_selection_for_current_query()  # type: ignore[attr-defined]

    def _read_last_selection_name(self) -> str | None:
        """Read the persisted last-selection name from disk.

        Pure disk read. Safe to call from a worker thread. Must NOT grow
        widget calls — if it does, ``on_mount``'s ``asyncio.to_thread``
        wrapping becomes unsafe.
        """
        from ...last_selection import load_last_selection

        return load_last_selection()

    def _restore_last_selection(self, last_name: str | None = None) -> None:
        """Restore the previously selected Patch if it exists.

        ``last_name`` may be pre-loaded off the main thread; if omitted,
        the name is read from disk inline.
        """
        if last_name is None:
            last_name = self._read_last_selection_name()
        if last_name is None:
            return
        for idx, cs in enumerate(self.patches):
            if cs.name == last_name:
                self.current_idx = idx
                return

    def action_dismiss_toasts(self) -> None:
        """Dismiss all currently-visible toast notifications.

        Uses Textual's private ``_notifications`` / ``_refresh_notifications``
        because the Textual version in use has no public clear API. This
        mirrors what ``App._unnotify()`` does internally per-toast on expiry.
        """
        self._notifications.clear()  # type: ignore[attr-defined]
        self._refresh_notifications()  # type: ignore[attr-defined]

    async def action_quit(self) -> None:
        """Quit the application, saving the current selection."""
        if (reboot := getattr(self, "active_reboot", None)) is not None:
            reboot.cancel_reboot()
            return
        toggle_artifact = getattr(self, "_toggle_tracked_artifact_file_tmux_pane", None)
        if callable(toggle_artifact) and toggle_artifact():
            return
        if getattr(self, "_quit_confirm_open", False):
            return
        from ..modals.confirm_action_modal import ConfirmActionModal
        from ..modals.confirm_dialog import ConfirmKind
        from ..quit_impact import TuiExitImpact, collect_tui_exit_impact

        impact: TuiExitImpact = collect_tui_exit_impact(self)
        if impact.is_empty:
            await self._begin_controlled_exit()
            return
        self._quit_confirm_open = True  # type: ignore[attr-defined]

        def _on_confirm(confirmed: bool | None) -> None:
            self._quit_confirm_open = False  # type: ignore[attr-defined]
            if confirmed is True:
                self._request_controlled_exit()  # type: ignore[attr-defined]

        self.push_screen(  # type: ignore[attr-defined]
            ConfirmActionModal(
                "Quit sase's TUI?",
                "\n".join(impact.summary_lines()),
                kind=ConfirmKind.DANGER,
                confirm_label="Quit",
                cancel_label="Stay",
            ),
            _on_confirm,
        )

    async def _flush_then_do_quit(self) -> None:
        """Drain best-effort async persistence, then run synchronous cleanup."""
        try:
            flushes = []
            flush_folds = getattr(self, "_flush_agents_fold_state", None)
            if callable(flush_folds):
                flushes.append(flush_folds())
            flush_decks = getattr(self, "_flush_agents_deck_state", None)
            if callable(flush_decks):
                flushes.append(flush_decks())
            flush_tabs = getattr(self, "_flush_agent_tab_state", None)
            if callable(flush_tabs):
                flushes.append(flush_tabs())
            flush_admin_center = getattr(self, "_flush_admin_center_tab_state", None)
            if callable(flush_admin_center):
                flushes.append(flush_admin_center())
            flush_agents_query = getattr(self, "_flush_agents_query_state", None)
            if callable(flush_agents_query):
                flushes.append(flush_agents_query())
            flush_pending_launches = getattr(
                self, "_flush_pending_launch_stashes", None
            )
            if callable(flush_pending_launches):
                flushes.append(flush_pending_launches())
            if flushes:
                await asyncio.gather(*flushes, return_exceptions=True)
        except Exception:
            # Persistence can never trap the user in the TUI.
            pass
        finally:
            self._do_quit()

    def _stash_quit_draft_or_cancel(self) -> bool:
        """Stash a mounted prompt draft before quit; ``False`` cancels exit.

        Runs at most once per exit attempt: a failed stash leaves the flag
        clear so the next quit retries the write instead of dropping the
        draft. Never called from signal handlers — only from the explicit
        quit paths below, which ``_stop_axe_and_quit`` also funnels through.
        """
        if getattr(self, "_quit_draft_stash_attempted", False):
            return True
        stash = getattr(self, "_stash_prompt_bar_before_exit", None)
        if not callable(stash):
            return True
        try:
            outcome = stash(source="quit")
        except Exception:
            log.exception("Failed to stash prompt draft before quit")
            outcome = None
        if outcome is None:
            self._quit_draft_stash_attempted = False  # type: ignore[attr-defined]
            try:
                self.notify(  # type: ignore[attr-defined]
                    "Failed to stash prompt draft — staying so no text is lost",
                    severity="error",
                )
            except Exception:
                pass
            return False
        self._quit_draft_stash_attempted = True  # type: ignore[attr-defined]
        return True

    async def _begin_controlled_exit(self) -> None:
        """Start the shared flush-and-exit sequence at most once."""
        if getattr(self, "_controlled_exit_started", False):
            return
        if not self._stash_quit_draft_or_cancel():
            return
        request_shutdown()
        self._controlled_exit_started = True  # type: ignore[attr-defined]
        await self._flush_then_do_quit()

    def _request_controlled_exit(self) -> None:
        """Schedule the shared async exit sequence from a sync callback."""
        if getattr(self, "_controlled_exit_started", False):
            return
        if not self._stash_quit_draft_or_cancel():
            return
        request_shutdown()
        self._controlled_exit_started = True  # type: ignore[attr-defined]
        if not any(
            callable(getattr(self, name, None))
            for name in (
                "_flush_agents_fold_state",
                "_flush_agents_deck_state",
                "_flush_agent_tab_state",
                "_flush_admin_center_tab_state",
                "_flush_agents_query_state",
                "_flush_pending_launch_stashes",
            )
        ):
            self._do_quit()
            return
        call_later = getattr(self, "call_later", None)
        if callable(call_later):
            # Controlled exit intentionally keeps pump ordering: no further UI
            # input should run while the final persistence flush precedes exit.
            call_later(self._flush_then_do_quit)
            return
        try:
            asyncio.get_running_loop().create_task(self._flush_then_do_quit())
        except RuntimeError:
            self._do_quit()

    def _do_quit(self) -> None:
        """Run the quit cleanup sequence and exit."""
        request_shutdown()

        def cleanup(step: Callable[[], None]) -> None:
            try:
                step()
            except Exception:
                pass

        def stop_artifact_watcher() -> None:
            # Stop the inotify watcher before exit so its worker thread releases
            # the fd cleanly and Textual's call_from_thread doesn't fire after
            # the event loop is gone.
            stop_watcher = getattr(self, "_stop_artifact_watcher", None)
            if stop_watcher is not None:
                stop_watcher()
            stop_prompt_watcher = getattr(self, "_stop_prompt_source_watcher", None)
            if stop_prompt_watcher is not None:
                stop_prompt_watcher()

        def cancel_artifact_discovery() -> None:
            cancel_discovery = getattr(
                self, "_cancel_pending_artifact_file_discovery", None
            )
            if cancel_discovery is not None:
                cancel_discovery()

        def cancel_content_search_refresh() -> None:
            cancel_content_search = getattr(
                self, "_cancel_pending_content_search_refresh", None
            )
            if cancel_content_search is not None:
                cancel_content_search()

        def cancel_async_refresh_tasks() -> None:
            from ..util.pump_tasks import cancel_pump_free_tasks

            cancel_pump_free_tasks(self)

        def cancel_notification_deadlines() -> None:
            cancel = getattr(
                self,
                "_cancel_notification_deadline_coordinator",
                None,
            )
            if callable(cancel):
                cancel()

        def shutdown_hijack_decision_executor() -> None:
            shutdown = getattr(self, "_shutdown_hijack_decision_executor", None)
            if callable(shutdown):
                shutdown()

        def shutdown_agent_detail_header_executor() -> None:
            from ..widgets.prompt_panel._agent_display_header_worker import (
                shutdown_app_header_enrichment_service,
            )

            shutdown_app_header_enrichment_service(self)

        def shutdown_loader_executor() -> None:
            from sase.ace.tui.models._loaders._json_cache import (
                shutdown_loader_executor as shutdown,
            )

            shutdown()

        def flush_tui_toasts() -> None:
            from sase.logs import flush_toasts

            flush_toasts(timeout=1.0)

        def stop_proc_observer() -> None:
            stop_observer = getattr(self, "_stop_proc_observer", None)
            if stop_observer is not None:
                stop_observer()

        def unregister_live_session() -> None:
            from ..util.session_registration import unregister_ace_session

            unregister_ace_session()

        def release_relaunch_holds() -> None:
            from .agent_workflow._types import cancel_relaunch_hold_preparations
            from sase.bead.relaunch_hold import release_tui_relaunch_holds

            cancel_relaunch_hold_preparations(self)
            release_tui_relaunch_holds()

        def restore_artifact_file_tmux_decoration() -> None:
            restore_artifact_decoration = getattr(
                self, "_restore_artifact_file_tmux_decoration", None
            )
            if restore_artifact_decoration is not None:
                restore_artifact_decoration(notify_warnings=False)

        def restore_artifact_file_viewer_signal_handler() -> None:
            restore_artifact_signal = getattr(
                self, "_restore_artifact_file_viewer_close_signal_handler", None
            )
            if restore_artifact_signal is not None:
                restore_artifact_signal()

        def restore_screenshot_export_signal_handler() -> None:
            restore_screenshot_signal = getattr(
                self, "_restore_screenshot_export_signal_handler", None
            )
            if restore_screenshot_signal is not None:
                restore_screenshot_signal()

        try:
            cleanup(self._save_current_selection)
            cleanup(self._stop_tui_stall_watchdog)
            cleanup(self._stop_gc_telemetry)
            cleanup(stop_artifact_watcher)
            cleanup(cancel_notification_deadlines)
            cleanup(cancel_async_refresh_tasks)
            cleanup(shutdown_hijack_decision_executor)
            cleanup(shutdown_agent_detail_header_executor)
            cleanup(cancel_artifact_discovery)
            cleanup(cancel_content_search_refresh)
            cleanup(flush_tui_toasts)
            cleanup(stop_proc_observer)
            cleanup(unregister_live_session)
            cleanup(release_relaunch_holds)
            cleanup(shutdown_loader_executor)
            cleanup(restore_artifact_file_tmux_decoration)
            cleanup(restore_artifact_file_viewer_signal_handler)
            cleanup(restore_screenshot_export_signal_handler)
        finally:
            self.exit()  # type: ignore[attr-defined]

    def _stop_tui_stall_watchdog(self) -> None:
        """Stop the event-loop stall watchdog if it was started."""
        watchdog = getattr(self, "_stall_watchdog", None)
        if watchdog is None:
            return
        self._stall_watchdog = None
        try:
            watchdog.stop()
        except Exception:
            pass

    def _stop_gc_policy(self) -> None:
        """Stop the GC idle policy, restoring thresholds and freeze state."""
        handle = getattr(self, "_gc_policy", None)
        if handle is None:
            return
        self._gc_policy = None
        try:
            from ..util.gc_policy import uninstall_gc_policy

            uninstall_gc_policy(handle)
        except Exception:
            pass

    def _stop_gc_telemetry(self) -> None:
        """Stop GC telemetry, restoring ``gc.callbacks`` as it was found."""
        from ..util.gc_telemetry import unregister_heartbeat_provider

        unregister_heartbeat_provider("perf_activity")
        unregister_heartbeat_provider("default_executor")
        handle = getattr(self, "_gc_telemetry", None)
        if handle is None:
            return
        self._gc_telemetry = None
        try:
            from ..util.gc_telemetry import uninstall_gc_telemetry

            uninstall_gc_telemetry(handle)
        except Exception:
            pass
