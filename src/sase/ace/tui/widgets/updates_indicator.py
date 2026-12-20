"""Persistent updates-available indicator widget for sase's TUI."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Any

from rich.text import Text

from sase.ace._update_attempts_model import UpdateFailure
from sase.ace.tui.proc_gear_chips import update_gear_chip
from sase.ace.tui.update_gear import (
    PendingUpdateRestart,
    UpdateGearState,
    failure_tooltip,
    resolve_update_gear,
    restart_pending_tooltip,
)

from .top_bar_group import TopBarGroup
from .update_accents import (
    AGENT_CLI_ACCENT as _AGENT_CLI_ACCENT,
    UPDATE_GLYPH as _UPDATE_GLYPH,
    UPDATES_ACCENT as _UPDATES_ACCENT,
    UPDATES_SURFACE as _UPDATES_SURFACE,
    build_core_tag as _build_core_tag,
)


class UpdatesAvailableIndicator(TopBarGroup):
    """Top-bar badge showing known SASE and agent-CLI updates.

    Renders as ``updates: ⬆ N`` with the top bar's only deep chip (moss
    surface, lime ink). The SASE/plugin segment always uses the identity
    style; a pending sase-core Rust rebuild appends the inset ``core`` tag;
    the agent-CLI segment shares the moss surface with sage ink. Each
    segment carries its own padding so it reads as its own part of the
    chip. The gear inset leads the badge in one of three states (green
    updating, yellow restart queued, red last update failed) with
    precedence green > yellow > red. Clicking opens the Admin Center's
    Updates tab, the Procs tab on the running update while one runs, the
    Procs tab on the first restart blocker while a restart is queued, or
    the failure report while a recorded failure shows.
    """

    GROUP_LABEL = "updates"
    CLICK_ACTION = "open_updates_panel"

    def __init__(self, **kwargs: Any) -> None:
        clock = kwargs.pop("clock", None)
        super().__init__(**kwargs)
        self._count = 0
        self._agent_cli_count = 0
        self._manual_agent_cli_count = 0
        self._core = False
        self._running_runs: tuple[Any, ...] = ()
        self._running_labels: tuple[str, ...] = ()
        self._pending_restart: PendingUpdateRestart | None = None
        self._last_failure: UpdateFailure | None = None
        self._clock: Callable[[], float] = clock or time.time
        from sase.ace.tui.update_stopwatch import UpdateStopwatch

        self._stopwatch = UpdateStopwatch()
        self._stopwatch_view: Any | None = None
        self._stopwatch_timer: Any | None = None
        self._refresh_state()

    @property
    def count(self) -> int:
        """Aggregate number of available updates currently shown."""
        return self._count + self._agent_cli_count

    @property
    def sase_count(self) -> int:
        """Number of SASE/core/plugin updates currently shown."""
        return self._count

    @property
    def core(self) -> bool:
        """Whether the current badge signals a pending core rebuild."""
        return self._core

    @property
    def agent_cli_count(self) -> int:
        """Number of available agent-CLI updates currently shown."""
        return self._agent_cli_count

    @property
    def manual_agent_cli_count(self) -> int:
        """Number of shown agent-CLI updates requiring manual action."""
        return self._manual_agent_cli_count

    @property
    def running_count(self) -> int:
        """Number of running update procs currently shown."""
        return len(self._running_runs)

    @property
    def gear_state(self) -> UpdateGearState | None:
        """Return the single visible gear following green > yellow > red."""
        return resolve_update_gear(
            updating=bool(self._running_runs),
            restart_pending=self._pending_restart is not None,
            failed=self._last_failure is not None,
        )

    def set_available(
        self,
        count: int,
        *,
        core: bool = False,
        agent_cli_count: int = 0,
        manual_agent_cli_count: int = 0,
    ) -> None:
        """Update the segmented badge state, hiding it when both counts are zero."""
        count = max(0, count)
        agent_cli_count = max(0, agent_cli_count)
        manual_agent_cli_count = min(
            agent_cli_count,
            max(0, manual_agent_cli_count),
        )
        core = bool(core and count > 0)
        if (
            self._count == count
            and self._agent_cli_count == agent_cli_count
            and self._manual_agent_cli_count == manual_agent_cli_count
            and self._core == core
        ):
            return
        self._count = count
        self._agent_cli_count = agent_cli_count
        self._manual_agent_cli_count = manual_agent_cli_count
        self._core = core
        self._refresh_state()

    def set_running(self, runs: Sequence[Any]) -> None:
        """Update the running-update gear from proc-observer rows."""
        next_runs = tuple(runs)
        if next_runs == self._running_runs:
            return
        was_idle = not self._running_runs
        will_idle = not next_runs
        self._running_runs = next_runs
        self._running_labels = tuple(
            getattr(item, "label", str(item)) for item in next_runs
        )
        if will_idle and not was_idle:
            try:
                self._stopwatch.set_history(None)
            except Exception:
                pass
        self._refresh_state()

    def set_run_history(self, history: Any | None) -> None:
        """Deliver loaded history to the stopwatch and repaint."""
        try:
            self._stopwatch.set_history(history)
        except Exception:
            return
        self._refresh_state()

    def set_restart_pending(self, pending: PendingUpdateRestart | None) -> None:
        """Update the restart-queued gear state, ignoring equal values."""
        if pending == self._pending_restart:
            return
        self._pending_restart = pending
        self._refresh_state()

    def set_last_failure(self, failure: UpdateFailure | None) -> None:
        """Update the recorded-failure gear state, ignoring equal values."""
        if failure == self._last_failure:
            return
        self._last_failure = failure
        self._refresh_state()

    def _clock_now(self) -> float:
        try:
            return float(self._clock())
        except Exception:
            return time.time()

    def _refresh_state(self) -> None:
        """Refresh body and tooltip from the independent available/running inputs.

        Observe the empty run set too, or the next update inherits the old episode.
        """
        now = self._clock_now()
        view: Any | None = None
        try:
            self._stopwatch.observe(self._running_runs, now)
        except Exception:
            pass
        if self.gear_state == "updating":
            try:
                view = self._stopwatch.view(now)
            except Exception:
                view = None
        self._stopwatch_view = view
        self._set_body(
            self._build_content(
                self._count,
                core=self._core,
                agent_cli_count=self._agent_cli_count,
                gear=self.gear_state,
                stopwatch_view=view,
            )
        )
        tooltip = self._build_tooltip(
            self._count,
            core=self._core,
            agent_cli_count=self._agent_cli_count,
            manual_agent_cli_count=self._manual_agent_cli_count,
            running_labels=self._running_labels,
            pending_restart=self._pending_restart,
            failure=self._last_failure,
            stopwatch_view=view,
        )
        if self.tooltip != tooltip:
            self.tooltip = tooltip
        self._sync_stopwatch_timer()

    def _sync_stopwatch_timer(self) -> None:
        """Start the 0.5s repaint while updating, else stop it."""
        want = self.gear_state == "updating"
        if not want:
            self._stop_stopwatch_timer()
            return
        try:
            mounted = bool(self.is_mounted)
        except Exception:
            mounted = False
        if not mounted:
            return
        if self._stopwatch_timer is not None:
            return
        try:
            from sase.ace._update_runs_model import TICK_SECONDS
        except Exception:
            TICK_SECONDS = 0.5
        try:
            self._stopwatch_timer = self.set_interval(
                TICK_SECONDS, self._on_stopwatch_tick
            )
        except Exception:
            self._stopwatch_timer = None

    def _stop_stopwatch_timer(self) -> None:
        timer, self._stopwatch_timer = self._stopwatch_timer, None
        if timer is None:
            return
        try:
            timer.stop()
        except Exception:
            pass

    def _on_stopwatch_tick(self) -> None:
        """Thin synchronous repaint; delayed ticks catch up from timestamps."""
        try:
            self._refresh_state()
        except Exception:
            pass

    def on_mount(self) -> None:
        """Start the tick when mounting with runs already set."""
        try:
            self._sync_stopwatch_timer()
        except Exception:
            pass

    def on_unmount(self) -> None:
        """Stop the tick when the badge tears down."""
        try:
            self._stop_stopwatch_timer()
        except Exception:
            pass

    async def on_click(self, event: object | None = None) -> None:
        """Open the gear target in Procs while a gear shows, else Updates.

        Textual dispatches ``on_click`` for every class in the MRO that
        defines it, so calling ``super().on_click()`` would run the base
        group handler a second time. Prevent the default instead and run
        exactly one action here.
        """
        prevent = getattr(event, "prevent_default", None)
        if callable(prevent):
            try:
                prevent()
            except Exception:
                pass
        stop = getattr(event, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception:
                pass
        gear = self.gear_state
        if gear == "updating":
            await self.app.run_action("open_update_procs")
            return
        if gear == "restart_pending":
            await self.app.run_action("open_restart_blockers")
            return
        if gear == "failed":
            await self.app.run_action("open_update_failure")
            return
        if self.CLICK_ACTION is None:
            return
        await self.app.run_action(self.CLICK_ACTION)

    @staticmethod
    def _build_content(
        count: int,
        *,
        core: bool = False,
        agent_cli_count: int = 0,
        gear: UpdateGearState | None = None,
        stopwatch_view: Any | None = None,
    ) -> Text:
        """Build the deep-chip body: gear inset, identity segment, core tag, CLI segment."""
        text = Text()
        if gear is not None:
            text.append_text(update_gear_chip(gear))
        if gear == "updating" and stopwatch_view is not None:
            try:
                from sase.ace.tui.update_stopwatch import build_clock_pill

                text.append_text(build_clock_pill(stopwatch_view))
            except Exception:
                pass
        if count > 0:
            text.append(
                f" {_UPDATE_GLYPH} {count} ",
                style=f"bold {_UPDATES_ACCENT} on {_UPDATES_SURFACE}",
            )
            if core:
                text.append_text(_build_core_tag())
        if agent_cli_count > 0:
            text.append(
                f" CLI {_UPDATE_GLYPH} {agent_cli_count} ",
                style=f"bold {_AGENT_CLI_ACCENT} on {_UPDATES_SURFACE}",
            )
        return text

    @staticmethod
    def _build_tooltip(
        count: int,
        *,
        core: bool = False,
        agent_cli_count: int = 0,
        manual_agent_cli_count: int = 0,
        running_labels: Sequence[str] = (),
        pending_restart: PendingUpdateRestart | None = None,
        failure: UpdateFailure | None = None,
        stopwatch_view: Any | None = None,
    ) -> str:
        """Build the hover tooltip with separate, truthful domain counts."""
        labels = tuple(running_labels)
        if labels:
            if len(labels) == 1:
                first = f"Update in progress: {labels[0]}"
            else:
                first = f"{len(labels)} updates in progress: {', '.join(labels)}"
            lines = [first]
            if stopwatch_view is not None:
                try:
                    from sase.ace.tui.update_stopwatch import (
                        stopwatch_tooltip_lines,
                    )

                    running_line, state_line = stopwatch_tooltip_lines(stopwatch_view)
                    lines.append(running_line)
                    lines.append(state_line)
                except Exception:
                    pass
            lines.append("Click to watch it in the Procs tab.")
            tooltip = "\n".join(lines)
            availability = UpdatesAvailableIndicator._availability_detail(
                count,
                core=core,
                agent_cli_count=agent_cli_count,
                manual_agent_cli_count=manual_agent_cli_count,
            )
            if availability:
                tooltip += f" {availability}"
            return tooltip
        if pending_restart is not None:
            tooltip = restart_pending_tooltip(pending_restart, failure=failure)
            availability = UpdatesAvailableIndicator._availability_detail(
                count,
                core=core,
                agent_cli_count=agent_cli_count,
                manual_agent_cli_count=manual_agent_cli_count,
            )
            if availability:
                tooltip += f" {availability}"
            return tooltip
        if failure is not None:
            tooltip = failure_tooltip(failure)
            availability = UpdatesAvailableIndicator._availability_detail(
                count,
                core=core,
                agent_cli_count=agent_cli_count,
                manual_agent_cli_count=manual_agent_cli_count,
            )
            if availability:
                tooltip += f" {availability}"
            return tooltip
        if count <= 0 and agent_cli_count <= 0:
            return "No updates available"
        domains: list[str] = []
        if count > 0:
            noun = "update" if count == 1 else "updates"
            domains.append(f"{count} SASE/core/plugin {noun}")
        if agent_cli_count > 0:
            noun = "update" if agent_cli_count == 1 else "updates"
            domains.append(f"{agent_cli_count} agent CLI {noun}")
        detail = " and ".join(domains) + " available."
        if core:
            detail += (
                " Includes sase-core "
                "(Rust rebuild, expect a slower update). Click to open Updates, "
                "or press ,U to update the eligible set from the latest "
                "completed background check."
            )
        else:
            detail += (
                " Click to open Updates, or press ,U to update the eligible set "
                "from the latest completed background check."
            )
        if manual_agent_cli_count > 0:
            noun = "update" if manual_agent_cli_count == 1 else "updates"
            detail += (
                f" {manual_agent_cli_count} agent CLI {noun} require"
                f"{'s' if manual_agent_cli_count == 1 else ''} manual action."
            )
        return detail

    @staticmethod
    def _availability_detail(
        count: int,
        *,
        core: bool = False,
        agent_cli_count: int = 0,
        manual_agent_cli_count: int = 0,
    ) -> str:
        """Return the availability sentence without Updates-tab guidance."""
        if count <= 0 and agent_cli_count <= 0:
            return ""
        domains: list[str] = []
        if count > 0:
            noun = "update" if count == 1 else "updates"
            domains.append(f"{count} SASE/core/plugin {noun}")
        if agent_cli_count > 0:
            noun = "update" if agent_cli_count == 1 else "updates"
            domains.append(f"{agent_cli_count} agent CLI {noun}")
        detail = " and ".join(domains) + " available."
        if core:
            detail += " Includes sase-core (Rust rebuild, expect a slower update)."
        if manual_agent_cli_count > 0:
            noun = "update" if manual_agent_cli_count == 1 else "updates"
            detail += (
                f" {manual_agent_cli_count} agent CLI {noun} require"
                f"{'s' if manual_agent_cli_count == 1 else ''} manual action."
            )
        return detail
