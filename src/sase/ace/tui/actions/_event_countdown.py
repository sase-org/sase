"""Countdown timer handlers for sase's TUI."""

from __future__ import annotations

import time

from ._event_base import EventHandlersBase


class EventCountdownMixin(EventHandlersBase):
    """Mixin providing countdown timer callbacks."""

    def _on_countdown_tick(self) -> None:
        """Countdown tick handler called every second."""
        now_mono = time.monotonic()
        # Deferred Tier 2 reconcile: scheduled lazily once input is quiet
        # to keep the ~2.7 s full-history scan out of the startup path
        # (see _maybe_trigger_input_quiet_tier2_reconcile).
        try:
            self._maybe_trigger_input_quiet_tier2_reconcile(  # type: ignore[attr-defined]
                now_mono=now_mono
            )
        except AttributeError:
            pass
        try:
            self._maybe_trigger_tier1_index_revalidate_reconcile(  # type: ignore[attr-defined]
                now_mono=now_mono
            )
        except AttributeError:
            pass
        self._countdown_remaining -= 1
        if self._countdown_remaining < 0:
            self._countdown_remaining = self.refresh_interval
        if self.current_tab == "artifacts":
            self._update_info_panel()  # type: ignore[attr-defined]
        elif self.current_tab == "agents":
            # The cosmetic countdown/runtime repaint and in-flight marker poll
            # are not urgent enough to contend with a j/k burst or prompt
            # typing. In particular, patching every live row on the one-second
            # boundary produces a periodic key-to-paint outlier on populated
            # lists. The next tick catches all three surfaces up once activity
            # is quiet; the logical countdown still advances above.
            if (
                not self._nav_gate.is_navigating(now_mono=now_mono)
                and not self._prompt_input_active()
            ):
                self._update_agents_info_panel()  # type: ignore[attr-defined]
                self._patch_agent_runtime_rows()  # type: ignore[attr-defined]
                schedule_bead_warmup = getattr(
                    self, "_schedule_bead_confirmation_warmup", None
                )
                if callable(schedule_bead_warmup):
                    schedule_bead_warmup(source="runtime_tick")
                self._poll_starting_agent_transitions()  # type: ignore[attr-defined]
                get_panel = getattr(self, "_deck_source_panel", None)
                if callable(get_panel):
                    try:
                        get_panel().maybe_probe_live_reply_drift(now_mono=now_mono)
                    except Exception:
                        pass
                # ToolRun live drift probe (plan §3.5.1): stat-only, at most
                # every 2 s, piggybacks on this tick. Adds no new timer.
                probe = getattr(self, "_maybe_probe_tool_runs_drift", None)
                if callable(probe):
                    try:
                        probe(source="countdown_tick")
                    except Exception:
                        pass
                expire_sticky = getattr(
                    self, "_maybe_expire_sticky_panel_bridges", None
                )
                if callable(expire_sticky):
                    try:
                        expire_sticky(now_mono=now_mono)
                    except Exception:
                        pass
        else:  # axe
            self._update_axe_info_panel()  # type: ignore[attr-defined]
            # Stream live output for an active chop run without waiting for
            # the slower full-fleet refresh interval.
            self._axe_live_tick()  # type: ignore[attr-defined]
        if self.current_tab != "agents":
            # ToolRun live drift probe on every tab (plan sase-1ih): stat-only,
            # at most every 2 s, still behind the navigation and prompt gates.
            # The Agents tab probes through its own branch above.
            try:
                navigating = self._nav_gate.is_navigating(now_mono=now_mono)
            except Exception:
                navigating = False
            try:
                prompt_active = self._prompt_input_active()
            except Exception:
                prompt_active = False
            if not navigating and not prompt_active:
                probe = getattr(self, "_maybe_probe_tool_runs_drift", None)
                if callable(probe):
                    try:
                        probe(source="countdown_tick")
                    except Exception:
                        pass
        # delta-latency: apply queued exact deltas from the 1 s countdown
        # tick, honoring NavigationGate. The 5 s floor stays on broad loads
        # (auto-refresh tick) and never gates this path. While the prompt
        # composer is open only bounded deltas apply; the helper enforces
        # the fast-path row cap. Thin sync scheduling only; the pump-free
        # task does the work off the pump.
        try:
            if getattr(self, "_startup_deferred_loads_released", True):
                pump = getattr(self, "_maybe_pump_queued_agent_deltas_from_tick", None)
                if callable(pump):
                    pump(source="countdown")
        except Exception:
            pass

    def _record_input_event(self) -> None:
        """Record input for delayed background work.

        Called from on_key() for normal bindings and directly from
        priority-binding actions (e.g. tab switching) that bypass on_key().
        """
        now = time.monotonic()
        self._last_input_mono = now
        try:
            from sase.ace.tui.util.gc_telemetry import note_last_input_mono

            note_last_input_mono(now)
        except Exception:
            pass
