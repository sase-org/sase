"""Agent info panel widget for sase's TUI."""

from typing import TYPE_CHECKING

from rich.text import Text
from textual.events import Click
from textual.message import Message

from .._app_watchers_footprint import note_picker_command
from ..keymaps import KeymapRegistry
from ._agent_info_panel_render import AgentInfoPanelRender
from ._agent_info_panel_text import QueueBreakdownMode
from .decks.layout import SidebarMode

if TYPE_CHECKING:
    from sase.core.runner_slots import CapacityQueueLane

__all__ = ["AgentInfoPanel", "QueueBreakdownMode"]


class AgentInfoPanel(AgentInfoPanelRender):
    """Top bar showing agent metrics and refresh countdown."""

    class FilterClicked(Message):
        """The rendered filter-query segment was clicked; open the editor."""

    class SidebarChipClicked(Message):
        """A sidebar chip was clicked: expand the rail or restore the zoom."""

    def set_keymap_registry(self, registry: KeymapRegistry) -> None:
        """Override the keymap registry and refresh display."""
        self._registry = registry
        self._update_display()

    def on_resize(self) -> None:
        """Rebuild width-sensitive Archive chrome after layout settles."""
        if self._archive_info is not None:
            self._update_display()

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
