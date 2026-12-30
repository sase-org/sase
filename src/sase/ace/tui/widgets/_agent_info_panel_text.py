"""State fields and Rich text building for the agent info panel."""

from typing import TYPE_CHECKING, Any, Literal

from rich.cells import cell_len
from rich.text import Text
from textual.widgets import Static

from sase.bead.stranded_presentation import STRANDED_GLYPH, STRANDED_LEAF_STYLE

from ..agent_count_chip import (
    AGENT_COUNT_CHIP_MONITORING_STYLE,
    AGENT_COUNT_CHIP_QUEUED_STYLE,
)
from ..keymaps import key_display_name, leader_key_display, load_keymap_registry
from ..keymaps.key_validation import is_unbound_key
from .decks.layout import SidebarMode

if TYPE_CHECKING:
    from sase.core.runner_slots import CapacityQueueLane

_ELEMENT_SEPARATOR = " · "

QueueBreakdownMode = Literal["full", "folded", "hidden"]


class AgentInfoPanelText(Static):
    """Hold the panel's state and build its one-line text from it."""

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
