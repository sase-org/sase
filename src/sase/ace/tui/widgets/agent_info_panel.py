"""Agent info panel widget for sase's TUI."""

from typing import TYPE_CHECKING, Any, Literal

from rich.cells import cell_len
from rich.text import Text
from textual.events import Click
from textual.message import Message
from textual.widgets import Static

from sase.bead.stranded_presentation import STRANDED_GLYPH, STRANDED_LEAF_STYLE

from ..agent_count_chip import (
    AGENT_COUNT_CHIP_MONITORING_STYLE,
    AGENT_COUNT_CHIP_QUEUED_STYLE,
)
from ..keymaps import (
    KeymapRegistry,
    key_display_name,
    leader_key_display,
    load_keymap_registry,
)
from ..keymaps.key_validation import is_unbound_key
from .._app_watchers_footprint import note_picker_command
from .decks.layout import SidebarMode

if TYPE_CHECKING:
    from sase.core.runner_slots import CapacityQueueLane

_ELEMENT_SEPARATOR = " · "

QueueBreakdownMode = Literal["full", "folded", "hidden"]


class AgentInfoPanel(Static):
    """Top bar showing agent metrics and refresh countdown."""

    class FilterClicked(Message):
        """The rendered filter-query segment was clicked; open the editor."""

    class SidebarChipClicked(Message):
        """A sidebar chip was clicked: expand the rail or restore the zoom."""

    _TOTAL_COUNT_STYLE = "bold #FFFFFF"
    _NAMED_PROC_BADGE_STYLE = "bold #5FD7FF"

    def __init__(self, **kwargs: Any) -> None:
        """Initialize the info panel."""
        super().__init__(**kwargs)
        self._position = 0
        self._total = 0
        self._unread_count = 0
        self._asking_count = 0
        self._starting_count = 0
        self._running_count = 0
        self._monitoring_count = 0
        self._waiting_count = 0
        self._failed_count = 0
        self._read_count = 0
        self._stranded_count = 0
        self._sase_agent_count = 0
        self._named_proc_count = 0
        self._runner_queue_count = 0
        self._queue_lanes: tuple[CapacityQueueLane, ...] = ()
        self._queue_breakdowns: dict[QueueBreakdownMode, Text] = {}
        self._queue_breakdown_mode: QueueBreakdownMode = "full"
        self._queued_click_span: tuple[int, int] | None = None
        self._queued_token_end = 0
        self._countdown = 0
        self._interval = 0
        self._sidebar_mode: SidebarMode = SidebarMode.EXPANDED
        self._grouping_mode: str = ""
        self._panel_layout_label: str = ""
        self._search_query: str = ""
        self._search_query_seeded: bool = False
        self._search_query_rich: Text | None = None
        self._search_query_match_count: tuple[int, int] | None = None
        self._roster_loading: bool = False
        self._search_query_click_span: tuple[int, int] | None = None
        self._sidebar_chip_click_span: tuple[int, int] | None = None
        self._countdown_text_span: tuple[int, int] | None = None
        self._countdown_render_template: tuple[Text, Text] | None = None
        self._loading: bool = False
        self._archive_info: dict[str, Any] | None = None
        self._content_width = 0
        self._registry = load_keymap_registry({})

    def set_keymap_registry(self, registry: KeymapRegistry) -> None:
        """Override the keymap registry and refresh display."""
        self._registry = registry
        self._update_display()

    def on_resize(self) -> None:
        """Rebuild width-sensitive Archive chrome after layout settles."""
        if self._archive_info is not None:
            self._update_display()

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

    def set_loading(self, loading: bool) -> None:
        """Show or hide the startup-loading ellipsis.

        While True, the count line renders ``Agents: …`` (dim italic) to
        signal that agent data has not yet loaded, rather than falsely
        claiming the list is empty.
        """
        if self._loading != loading:
            self._loading = loading
            self._update_display()

    def update_position(self, position: int, total: int) -> None:
        """Store the current position for compatibility with existing callers.

        Args:
            position: Current position (1-based for display).
            total: Total number of agents.
        """
        self._position = position
        self._total = total
        self._update_display()

    def update_agent_counts(
        self,
        unread: int,
        asking: int,
        running: int,
        waiting: int,
        failed: int,
        read: int,
        total: int,
        *,
        starting: int = 0,
        monitoring: int = 0,
        named_procs: int = 0,
        stranded_count: int = 0,
    ) -> None:
        """Compatibility adapter for the headline and concrete metric strip.

        Args:
            unread: Visible unread completed agent count.
            asking: Visible agent count paused for human input.
            starting: Visible pre-run agent count.
            running: Visible active agent count, excluding waiting and
                monitoring agents.
            monitoring: Visible agent count only waiting on a live monitor.
            waiting: Visible waiting agent count.
            failed: Visible failed agent count.
            read: Visible completed agent count that has already been read.
            total: sase-agent count rendered as the leading headline value.
        """
        self._unread_count = unread
        self._asking_count = asking
        self._starting_count = starting
        self._running_count = running
        self._monitoring_count = monitoring
        self._waiting_count = waiting
        self._failed_count = failed
        self._read_count = read
        self._sase_agent_count = total
        self._named_proc_count = named_procs
        self._stranded_count = stranded_count
        self._update_display()

    def update_countdown(self, countdown: int, interval: int) -> None:
        """Update the countdown display.

        Args:
            countdown: Seconds remaining until refresh.
            interval: Total refresh interval in seconds.
        """
        self._countdown = countdown
        self._interval = interval
        self._update_display()

    def update_runner_queue_count(
        self,
        queue_count: int,
        queue_lanes: "tuple[CapacityQueueLane, ...]" = (),
    ) -> None:
        """Update the cached runner-capacity queue count and its budget split."""
        self._runner_queue_count = queue_count
        self._set_queue_lanes(queue_lanes)
        self._update_display()

    def update_panel_layout(self, label: str) -> None:
        """Update the panel-layout chip (``panels: merged`` / ``all tabs``).

        An empty label hides the chip, which keeps split views and the
        flag-off info row byte-identical.
        """
        self._panel_layout_label = label
        self._update_display()

    def update_grouping_mode(self, label: str) -> None:
        """Update the active grouping-strategy label.

        Args:
            label: Human-readable label for the active grouping strategy
                (``"by project"``, ``"by date"``, ``"by status"``).  The
                badge is always rendered, so an empty string is treated
                as ``"by project"``.
        """
        self._grouping_mode = label
        self._update_display()

    def update_search_query(
        self,
        query: str,
        *,
        seeded: bool = False,
        rich: Text | None = None,
        match_count: tuple[int, int] | None = None,
        roster_loading: bool = False,
    ) -> None:
        """Update the search query filter display.

        Args:
            query: The current search query string. Empty string hides the filter.
            seeded: When True, the query is the unedited current-project seed
                and a dim ``seeded`` tag is shown beside it.
            rich: Pre-rendered, syntax-highlighted canonical query (the
                unified ``agents-live`` dialect, sase-zf.4). When given, it
                replaces the plain gold rendering of *query* and the segment
                becomes clickable (see :class:`FilterClicked`).
            match_count: Optional ``(matched, loaded)`` pair rendered beside
                *rich*.
            roster_loading: When True, the applied roster is knowingly less
                than the visible inbox for the current query and a
                completing load is pending.
        """
        self._search_query = query
        self._search_query_seeded = seeded
        self._search_query_rich = rich
        self._search_query_match_count = match_count
        self._roster_loading = roster_loading
        self._update_display()

    def set_archive_info(
        self,
        *,
        active: bool,
        query: str = "in:archive",
        grouping: str = "day",
        count: int = 0,
        indexed_rows: int = 0,
        status: str = "cold",
        refreshing: bool = False,
    ) -> None:
        """Show the Archive summary in the shared Agents info row."""
        self._archive_info = (
            {
                "query": query,
                "grouping": grouping,
                "count": count,
                "indexed_rows": indexed_rows,
                "status": status,
                "refreshing": refreshing,
            }
            if active
            else None
        )
        self._update_display()

    def update_state(
        self,
        *,
        position: int,
        total: int,
        unread: int,
        asking: int,
        running: int,
        waiting: int,
        failed: int,
        read: int,
        sase_agent_count: int,
        starting: int,
        monitoring: int = 0,
        named_proc_count: int = 0,
        stranded_count: int = 0,
        countdown: int,
        interval: int,
        grouping_mode: str,
        search_query: str,
        search_query_seeded: bool = False,
        search_query_rich: Text | None = None,
        search_query_match_count: tuple[int, int] | None = None,
        roster_loading: bool = False,
        runner_queue_count: int = 0,
        queue_lanes: "tuple[CapacityQueueLane, ...]" = (),
        sidebar_mode: SidebarMode | str = SidebarMode.EXPANDED,
        panel_layout: str = "",
    ) -> None:
        """Batch all logical info-panel state into one render.

        Stable state (counts, position, modes, query) controls whether the
        whole Rich ``Text`` is rebuilt. Countdown ticks alone are routed
        through :meth:`update_countdown_only`, which avoids reinvalidating
        the stable cache and requests a no-layout repaint.
        """
        if isinstance(sidebar_mode, str):
            try:
                sidebar_mode = SidebarMode(sidebar_mode)
            except ValueError:
                sidebar_mode = SidebarMode.EXPANDED
        new_stable = (
            position,
            total,
            unread,
            asking,
            starting,
            running,
            monitoring,
            waiting,
            failed,
            read,
            sase_agent_count,
            named_proc_count,
            stranded_count,
            runner_queue_count,
            queue_lanes,
            grouping_mode,
            search_query,
            search_query_seeded,
            search_query_rich.plain if search_query_rich is not None else None,
            search_query_match_count,
            roster_loading,
            sidebar_mode.value,
            panel_layout,
        )
        old_stable = (
            self._position,
            self._total,
            self._unread_count,
            self._asking_count,
            self._starting_count,
            self._running_count,
            self._monitoring_count,
            self._waiting_count,
            self._failed_count,
            self._read_count,
            self._sase_agent_count,
            self._named_proc_count,
            self._stranded_count,
            self._runner_queue_count,
            self._queue_lanes,
            self._grouping_mode,
            self._search_query,
            self._search_query_seeded,
            (
                self._search_query_rich.plain
                if self._search_query_rich is not None
                else None
            ),
            self._search_query_match_count,
            self._roster_loading,
            self._sidebar_mode.value,
            self._panel_layout_label,
        )
        if new_stable == old_stable:
            self.update_countdown_only(countdown, interval)
            return
        self._search_query_rich = search_query_rich
        self._search_query_match_count = search_query_match_count
        (
            self._position,
            self._total,
            self._unread_count,
            self._asking_count,
            self._starting_count,
            self._running_count,
            self._monitoring_count,
            self._waiting_count,
            self._failed_count,
            self._read_count,
            self._sase_agent_count,
            self._named_proc_count,
            self._stranded_count,
            self._runner_queue_count,
            _,
            self._grouping_mode,
            self._search_query,
            self._search_query_seeded,
            _,
            _,
            self._roster_loading,
            _sidebar_mode_value,
            self._panel_layout_label,
        ) = new_stable
        self._set_queue_lanes(queue_lanes)
        self._sidebar_mode = SidebarMode(_sidebar_mode_value)
        self._countdown = countdown
        self._interval = interval
        self._update_display()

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

    _GROUPING_MODE_STYLES: dict[str, str] = {
        "by project": "bold #5FAFFF",
        "by date": "bold #87D7FF",
        "by status": "bold #FFAF87",
    }

    _COUNT_STYLES: dict[str, str] = {
        "asking": "bold #FFAF00",
        "starting": "bold #1a1a1a on #87D7FF",
        "running": "bold #00D7AF",
        "waiting": "bold #AF87FF",
        "failed": "bold #FF5F5F",
        "unread": "bold #1a1a1a on #FFD700",
        "read": "bold #5FD7FF",
    }

    _COUNT_LABELS: dict[str, str] = {
        "asking": "stopped",
        "read": "done",
    }

    def _metric_counts(self) -> list[tuple[str, int]]:
        return [
            ("asking", self._asking_count),
            ("starting", self._starting_count),
            ("waiting", self._waiting_count),
            ("failed", self._failed_count),
            ("unread", self._unread_count),
            ("read", self._read_count),
        ]

    def _append_separator(self, text: Text) -> None:
        """Append the dim dot separating top-level row elements."""
        text.append(_ELEMENT_SEPARATOR, style="dim")

    def _append_edit_query_hint(self, text: Text) -> None:
        """Append the key hint that edits the filter query."""
        edit_key = self._registry.app.edit_query
        if is_unbound_key(edit_key):
            return
        text.append(f" ({key_display_name(edit_key)})", style="dim")

    def _append_status_strip(self, text: Text) -> None:
        """Append the consolidated visible status strip."""
        text.append(" [", style="dim")
        text.append(str(self._running_count), style=self._COUNT_STYLES["running"])
        text.append(" running", style="dim")
        metrics = [(label, count) for label, count in self._metric_counts() if count]

        if self._monitoring_count > 0:
            text.append(" · ", style="dim")
            text.append(
                str(self._monitoring_count),
                style=AGENT_COUNT_CHIP_MONITORING_STYLE,
            )
            text.append(" monitoring", style="dim")

        if self._runner_queue_count > 0:
            text.append(" · ", style="dim")
            queued_start = text.cell_len
            text.append(
                str(self._runner_queue_count),
                style=AGENT_COUNT_CHIP_QUEUED_STYLE,
            )
            text.append(" queued", style="dim")
            breakdown = self._queue_breakdowns.get(self._queue_breakdown_mode)
            if breakdown is not None:
                text.append_text(breakdown)
            self._queued_click_span = (queued_start, text.cell_len)
            # The strip's closing bracket wraps together with the segment.
            self._queued_token_end = text.cell_len + (0 if metrics else 1)

        for label, count in metrics:
            text.append(" · ", style="dim")
            count_style = self._COUNT_STYLES[label]
            text.append(f"{count}", style=count_style)
            suffix = f" {self._COUNT_LABELS.get(label, label)}"
            label_style = count_style if label in {"starting", "unread"} else "dim"
            text.append(suffix, style=label_style)
        text.append("]", style="dim")
        if self._stranded_count > 0:
            text.append(_ELEMENT_SEPARATOR, style="dim")
            text.append(STRANDED_GLYPH, style=STRANDED_LEAF_STYLE)
            text.append(f" {self._stranded_count}", style="bold #FFFFFF")
            text.append(" stranded", style="dim")

    def _append_named_proc_badge(self, text: Text) -> None:
        if self._named_proc_count <= 0:
            return
        text.append(" ")
        text.append(f"⚙{self._named_proc_count}", style=self._NAMED_PROC_BADGE_STYLE)

    def _build_display_text(self) -> Text:
        """Build the full Rich ``Text`` for the current panel state."""
        text = Text()
        self._search_query_click_span = None
        self._sidebar_chip_click_span = None
        self._queued_click_span = None
        self._countdown_text_span = None
        if self._archive_info is not None:
            info = self._archive_info
            text.append("Archive", style="bold #d7af5f")
            count = int(info.get("count", 0) or 0)
            text.append(f" · {count} runs", style="bold #FFFFFF")
            text.append(f" · {info.get('grouping', 'day')}", style="dim")
            query = str(info.get("query", "in:archive") or "in:archive")
            text.append(" · ", style="dim")
            text.append("filter: ", style="dim italic")
            start = text.cell_len
            text.append(query, style="bold #FFD700")
            self._search_query_click_span = (start, text.cell_len)
            status = str(info.get("status", "cold"))
            suffix = "refreshing" if info.get("refreshing") else status
            text.append(
                f" · {suffix} {int(info.get('indexed_rows', 0) or 0)} indexed",
                style="dim",
            )
            try:
                shortcut = leader_key_display(self._registry, "toggle_agents_archive")
            except Exception:
                shortcut = ",a"
            width = int(getattr(getattr(self, "size", None), "width", 0) or 0)
            remaining = width - text.cell_len - cell_len(f"{shortcut} Inbox")
            if remaining > 1:
                text.append(" " * remaining)
            else:
                text.append("  ")
            text.append(shortcut, style="bold #FFD700")
            text.append(" Inbox", style="dim")
            return text
        if self._loading:
            text.append("Agents", style="bold #87D7FF")
            text.append(": ", style="bold #87D7FF")
            text.append("…", style="dim italic")
            return text
        text.append(f"{self._sase_agent_count}", style=self._TOTAL_COUNT_STYLE)
        if self._named_proc_count:
            text.append(" agents", style="dim")
        self._append_status_strip(text)
        self._append_named_proc_badge(text)
        self._search_query_click_span = None
        self._sidebar_chip_click_span = None
        if self._search_query_rich is not None:
            self._append_separator(text)
            text.append("filter: ", style="dim italic")
            click_start = text.cell_len
            text.append_text(self._search_query_rich)
            if self._search_query_seeded:
                text.append(" seeded", style="dim")
            if self._search_query_match_count is not None:
                matched, loaded = self._search_query_match_count
                text.append(f" [{matched}/{loaded}]", style="dim")
            self._search_query_click_span = (click_start, text.cell_len)
            self._append_edit_query_hint(text)
        elif self._search_query:
            self._append_separator(text)
            text.append("filter: ", style="dim italic")
            text.append(self._search_query, style="bold #FFD700")
            if self._search_query_seeded:
                text.append(" seeded", style="dim")
            self._append_edit_query_hint(text)
        if self._roster_loading and self._search_query:
            text.append(
                "  filtered on partial history; loading full history...",
                style="dim italic",
            )
        elif self._roster_loading:
            self._append_separator(text)
            text.append("⟳ loading agents...", style="dim italic")
        if self._sidebar_mode is SidebarMode.HIDDEN:
            self._append_separator(text)
            chip_start = text.cell_len
            text.append("ZOOM", style="bold #1a1a1a on #FFD700")
            zoom_key = self._registry.app.zoom_panel
            if not is_unbound_key(zoom_key):
                text.append(f" {key_display_name(zoom_key)}", style="dim")
            text.append(" restore", style="dim")
            self._sidebar_chip_click_span = (chip_start, text.cell_len)
            text.append(_ELEMENT_SEPARATOR, style="dim")
            text.append("node ", style="dim")
            text.append(
                f"{self._position}/{self._total}", style=self._TOTAL_COUNT_STYLE
            )
        elif self._sidebar_mode is SidebarMode.RAIL:
            self._append_separator(text)
            chip_start = text.cell_len
            text.append("nodes ", style="dim")
            text.append(
                f"{self._position}/{self._total}", style=self._TOTAL_COUNT_STYLE
            )
            collapse_key = self._registry.app.toggle_node_panel
            if not is_unbound_key(collapse_key):
                text.append(_ELEMENT_SEPARATOR, style="dim")
                text.append(key_display_name(collapse_key), style="dim")
            self._sidebar_chip_click_span = (chip_start, text.cell_len)
        grouping_label = self._grouping_mode or "by project"
        self._append_separator(text)
        text.append("group: ", style="dim")
        text.append(
            grouping_label,
            style=self._GROUPING_MODE_STYLES.get(grouping_label, "dim"),
        )
        grouping_key = self._registry.app.choose_agent_grouping
        if not is_unbound_key(grouping_key):
            key = key_display_name(grouping_key)
            text.append(f" ({key})", style="dim")
        if self._panel_layout_label:
            self._append_separator(text)
            text.append("panels: ", style="dim")
            text.append(self._panel_layout_label, style="bold #87D7FF")
        if self._interval > 0:
            self._append_separator(text)
            text.append("refresh: ", style="dim")
            countdown_start = len(text.plain)
            text.append(f"{self._countdown}s", style="bold #FFD700")
            self._countdown_text_span = (countdown_start, len(text.plain))
            refresh_key = self._registry.app.agents_refresh
            if not is_unbound_key(refresh_key):
                key = key_display_name(refresh_key)
                text.append(f" ({key})", style="dim")
        return text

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

    def on_click(self, event: Click) -> None:
        """Open the inspector or filter editor, or change the sidebar layout."""
        if self._queued_segment_hit(event):
            event.stop()
            action = getattr(self.app, "action_show_capacity_inspector", None)
            if callable(action):
                action(initial_section="queued")
                note_picker_command(self.app, "leader.capacity_inspector")
            return
        chip_span = self._sidebar_chip_click_span
        if chip_span is not None:
            start, end = chip_span
            if start <= event.x < end:
                event.stop()
                self.post_message(self.SidebarChipClicked())
                return
        span = self._search_query_click_span
        if span is None:
            return
        start, end = span
        if start <= event.x < end:
            event.stop()
            self.post_message(self.FilterClicked())

    def _queued_segment_hit(self, event: Click) -> bool:
        """Return whether a left click landed on the rendered queued count."""
        span = self._queued_click_span
        if span is None or event.button != 1:
            return False
        offset = event.get_content_offset(self)
        return offset is not None and span[0] <= offset.x < span[1]
