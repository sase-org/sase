"""Rendering, width accounting, and queue-breakdown fit for the info panel."""

from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.text import Text

from ._agent_info_panel_text import AgentInfoPanelText, QueueBreakdownMode

if TYPE_CHECKING:
    from sase.core.runner_slots import CapacityQueueLane


class AgentInfoPanelRender(AgentInfoPanelText):
    """Publish the panel text and track the widths its host row fits around."""

    @property
    def content_width(self) -> int:
        """Return the cell width of the last rendered panel content.

        The hosting status row uses this to compute the cells free for the
        launch-context cluster.
        """

        return self._content_width

    @property
    def has_queue_breakdown(self) -> bool:
        """Return whether the rendered queued count can split by budget."""
        return self._queued_click_span is not None and bool(self._queue_breakdowns)

    @property
    def full_content_width(self) -> int:
        """Return the panel width with the full breakdown and widest countdown.

        This does not depend on the breakdown showing now or on the seconds
        left, so a fit based on it cannot flip back and forth.
        """
        width = self._content_width + self._breakdown_growth("full")
        if self._countdown_text_span is not None:
            current = len(f"{self._countdown}s")
            width += max(0, len(f"{self._interval}s") - current)
        return width

    @property
    def folded_queue_end(self) -> int:
        """Return the cells needed to show the queued count's folded breakdown."""
        return self._queued_token_end + self._breakdown_growth("folded")

    def _breakdown_growth(self, mode: QueueBreakdownMode) -> int:
        """Return the cells gained by drawing *mode* instead of the current one."""
        return self._breakdown_cells(mode) - self._breakdown_cells(
            self._queue_breakdown_mode
        )

    def _breakdown_cells(self, mode: QueueBreakdownMode) -> int:
        breakdown = self._queue_breakdowns.get(mode)
        return 0 if breakdown is None else breakdown.cell_len

    def set_queue_breakdown_mode(self, mode: QueueBreakdownMode) -> bool:
        """Draw the breakdown at *mode*, returning whether it changed."""
        if mode == self._queue_breakdown_mode:
            return False
        self._queue_breakdown_mode = mode
        self._render_panel_text(layout=False, refit=False)
        return True

    def _set_queue_lanes(self, lanes: "tuple[CapacityQueueLane, ...]") -> None:
        """Cache each breakdown so renders and countdown ticks never regroup."""
        self._queue_lanes = lanes
        self._queue_breakdowns = {}
        if any(lane.label is not None for lane in lanes):
            from ._queue_lanes import (
                QUEUE_LANES_FOLDED,
                QUEUE_LANES_NAMED,
                queue_breakdown_text,
            )

            self._queue_breakdowns = {
                "full": queue_breakdown_text(lanes, named=QUEUE_LANES_NAMED),
                "folded": queue_breakdown_text(lanes, named=QUEUE_LANES_FOLDED),
            }

    def _request_host_fit(self) -> None:
        """Refit the host status row around the text just published."""

        parent = self.parent
        fit = getattr(parent, "fit_launch_context_bar", None)
        if callable(fit):
            fit()

    def update_countdown_only(self, countdown: int, interval: int) -> None:
        """Refresh countdown without rebuilding stable panel content.

        Returns early when the rendered countdown text is unchanged.
        Otherwise patches the cached stable Rich text and emits a
        ``layout=False`` repaint, since the info panel is always one line and
        its size cannot change.
        """
        if self._countdown == countdown and self._interval == interval:
            return
        needs_countdown = interval > 0
        had_countdown = self._interval > 0
        self._countdown = countdown
        self._interval = interval
        if not needs_countdown or not had_countdown:
            self._render_panel_text(layout=False)
            return
        template = self._countdown_render_template
        if template is None:
            self._render_panel_text(layout=False)
            return
        prefix, suffix = template
        text = prefix.copy()
        text.append(f"{self._countdown}s", style="bold #FFD700")
        text.append_text(suffix.copy())
        self._publish_text(text, layout=False)
        self._request_host_fit()

    def _render_panel_text(self, *, layout: bool, refit: bool = True) -> None:
        """Push the current display text to the Static base.

        The info panel is always one line tall, so callers should pass
        ``layout=False`` whenever they know the rebuild cannot change the
        widget's height (e.g. countdown ticks). A ``TypeError`` from older
        Textual versions that lack the ``layout`` kwarg falls back to the
        default behavior.
        """
        text = self._build_display_text()
        span = self._countdown_text_span
        self._countdown_render_template = (
            (text[: span[0]], text[span[1] :]) if span is not None else None
        )
        self._publish_text(text, layout=layout)
        if refit:
            self._request_host_fit()

    def _publish_text(self, text: Text, *, layout: bool) -> None:
        """Show *text* and record its width.

        Publish before asking the host row to refit: the refit can redraw this
        panel, and a later update would overwrite that redraw.
        """
        self._content_width = cell_len(text.plain)
        try:
            self.update(text, layout=layout)
        except TypeError:
            self.update(text)

    def _update_display(self) -> None:
        """Refresh the displayed text after a stable-state change."""
        self._render_panel_text(layout=False)
