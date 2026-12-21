"""Auto-refresh timer handling for sase's TUI event refreshes."""

from __future__ import annotations

import time

from .._debug_leaks import debug_leaks_enabled, log_leak_snapshot
from ...util.pump_tasks import spawn_pump_free_task
from ._auto_refresh_capacity import EventAutoRefreshCapacityMixin
from ._auto_refresh_surfaces import EventAutoRefreshSurfacesMixin


class _CapacityReportFeedMixin(EventAutoRefreshCapacityMixin):
    """Poll capacity tokens and compute reports away from Textual's pump."""


class EventAutoRefreshMixin(_CapacityReportFeedMixin, EventAutoRefreshSurfacesMixin):
    """Mixin for auto-refresh timers and lightweight live-file updates."""

    def _maybe_pump_queued_agent_deltas_from_tick(self, *, source: str) -> bool:
        """Schedule queued exact deltas from a 1 s tick without a broad load.

        Honors the navigation gate and never starts a Tier-1 broad load.
        While the prompt composer is open only bounded deltas within the
        fast-path row limit apply; larger queues wait for the prompt to
        close. Returns True when a delta was scheduled.
        """
        try:
            nav_gate = getattr(self, "_nav_gate", None)
            if nav_gate is not None and nav_gate.is_navigating():
                return False
            if getattr(self, "_agents_loading", False):
                return False
            if getattr(self, "_agents_refresh_scheduled", False):
                return False
            if getattr(self, "_agents_refresh_pending", False):
                return False
            if getattr(self, "_agents_artifact_delta_scheduled", None) is not None:
                return False
            queued = tuple(getattr(self, "_dirty_agent_artifact_dirs", ()) or ())
            if not queued:
                return False
            if getattr(self, "_dirty_agent_artifact_fallback_reason", None) is not None:
                return False
            prompt_active = False
            try:
                prompt_active = bool(self._prompt_input_active())  # type: ignore[attr-defined]
            except Exception:
                prompt_active = False
            if prompt_active:
                try:
                    from ..agents._loading_delta_scaled import (
                        _SCALAR_ONLY_MAX_INCOMING,
                    )
                except Exception:
                    _SCALAR_ONLY_MAX_INCOMING = 16
                if len(queued) > _SCALAR_ONLY_MAX_INCOMING:
                    return False
            consume = getattr(self, "_consume_agent_artifact_delta_refresh", None)
            if not callable(consume):
                return False
            return bool(consume(source=source))
        except Exception:
            return False

    def _on_auto_refresh(self) -> None:
        """Timer-facing sync callback that launches a pump-free refresh.

        When the user is mid-burst on j/k the refresh defers itself for the
        remainder of the navigation window plus a small overshoot.  A new
        ``set_timer`` call schedules a single retry; if the user is *still*
        navigating when that fires, the same gate will defer it again.

        When the inotify watcher is active each surface's refresh is gated
        on its dirty flag; flags clear after the refresh runs. Stat-only
        token probes additionally skip unchanged surfaces. Every sanity
        interval we ignore those gates and run a full reconcile to recover
        from missed events.
        """
        self._countdown_remaining = self.refresh_interval
        self._startup_auto_refresh_tick_count = (
            getattr(self, "_startup_auto_refresh_tick_count", 0) + 1
        )
        if self._nav_gate.is_navigating():
            if getattr(self, "_auto_refresh_deferred", False):
                return
            self._auto_refresh_deferred = True
            delay = self._nav_gate.time_until_idle() + 0.05
            self.set_timer(delay, self._retry_auto_refresh)  # type: ignore[attr-defined]
            return
        if self._prompt_input_active():
            # prompt_deltas=bounded: pump-free bounded exact deltas apply
            # while composing; broad loads stay deferred until close.
            self._maybe_pump_queued_agent_deltas_from_tick(source="auto_refresh")
            return
        from ..agents._archive_controller import (
            _ARCHIVE_IDLE_BACKGROUND_SECONDS,
            _ARCHIVE_IDLE_FOREGROUND_SECONDS,
            schedule_archive_idle_tick,
        )

        try:
            now = time.monotonic()
            last = float(getattr(self, "_archive_last_idle_tick_mono", 0.0))
            try:
                view = getattr(
                    getattr(self, "_agents_archive_view", None),
                    "active_view",
                    "inbox",
                )
            except Exception:
                view = "inbox"
            interval = (
                _ARCHIVE_IDLE_FOREGROUND_SECONDS
                if view == "archive"
                else _ARCHIVE_IDLE_BACKGROUND_SECONDS
            )
            if not (now - last < interval):
                self._archive_last_idle_tick_mono = now
                schedule_archive_idle_tick(self)
        except Exception:
            schedule_archive_idle_tick(self)
        if getattr(self, "_auto_refresh_running", False):
            self._auto_refresh_pending = True
            return
        if getattr(self, "_auto_refresh_scheduled", False):
            return
        self._auto_refresh_scheduled = True
        self._spawn_auto_refresh_task()

    def _retry_auto_refresh(self) -> None:
        """Navigation-gate timer callback that only invokes the sync spawner."""
        self._auto_refresh_deferred = False
        self._on_auto_refresh()

    def _spawn_auto_refresh_task(self) -> None:
        """Run auto-refresh without making Textual's message pump await it."""
        task = spawn_pump_free_task(
            self,
            self._run_auto_refresh(),
            name="sase-auto-refresh",
            registry_attr="_pump_free_async_tasks",
        )
        if task is None:
            self._auto_refresh_scheduled = False

    async def _run_auto_refresh(self) -> None:
        """Run one guarded refresh and coalesce a trailing timer tick."""
        self._auto_refresh_scheduled = False
        if getattr(self, "_auto_refresh_running", False):
            self._auto_refresh_pending = True
            return
        self._auto_refresh_running = True
        try:
            await self._run_auto_refresh_body()
        finally:
            self._auto_refresh_running = False
            if getattr(self, "_auto_refresh_pending", False):
                self._auto_refresh_pending = False
                self._on_auto_refresh()

    def action_debug_leak_snapshot(self) -> None:
        """One-shot leak snapshot keybind gated by ``SASE_ACE_DEBUG_LEAKS=1``.

        Logs the snapshot and surfaces the headline counts via the
        Textual notification toast so the snapshot is visible without
        digging through the log file.
        """
        if not debug_leaks_enabled():
            return
        snapshot = log_leak_snapshot(self, source="keybind")
        message = (
            f"artifact_cache={snapshot['artifact_page_cache']} "
            f"watches={snapshot['fs_watcher_watches']} "
            f"dismissed={snapshot['dismissed_agent_objects']} "
            f"agents={snapshot['agents_with_children']} "
            f"tasks={snapshot['pending_asyncio_tasks']} "
            f"fds={snapshot['open_fds']}"
        )
        try:
            self.notify(message, title="leak snapshot", timeout=10)  # type: ignore[attr-defined]
        except Exception:
            pass
