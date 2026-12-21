"""Contextual, state-aware help for the Admin Center Statistics tab."""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingsMap
from textual.containers import Container, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from sase.ace.tui.keymaps import StatisticsPaneKeymaps, key_display_name
from sase.ace.tui.keymaps.key_validation import is_unbound_key
from sase.stats.ranges import StatsRange
from sase.stats.registry import (
    DEFAULT_USAGE_GROUP_BY,
    VIEW_LABELS,
    MacrosGroupBy,
    PerfGroupBy,
    ProjectsGroupBy,
    StatisticsView,
    UsageGroupBy,
)

from ._statistics_help_modal_content import StatisticsHelpContentMixin
from ._statistics_help_modal_methodology import StatisticsHelpMethodologyMixin
from ._statistics_help_modal_shared import ACCENT


class StatisticsHelpModal(
    StatisticsHelpContentMixin, StatisticsHelpMethodologyMixin, ModalScreen[None]
):
    """Explain Statistics views, controls, metrics, and data freshness."""

    BINDINGS = [
        ("escape", "close", "Close"),
        ("q", "close", "Close"),
        ("j", "scroll_line_down", "Down"),
        ("k", "scroll_line_up", "Up"),
        ("ctrl+d", "scroll_down", "Scroll down"),
        ("ctrl+u", "scroll_up", "Scroll up"),
        ("g", "scroll_top", "Top"),
        ("G", "scroll_bottom", "Bottom"),
    ]

    def __init__(
        self,
        *,
        current_view: StatisticsView,
        selected_range: StatsRange,
        projects_group_by: ProjectsGroupBy,
        macros_group_by: MacrosGroupBy,
        perf_group_by: PerfGroupBy = "subsystem",
        footprint_lens: str = "map",
        footprint_actor: str = "you",
        footprint_area: str | None = None,
        usage_group_by: UsageGroupBy = DEFAULT_USAGE_GROUP_BY,
        usage_drilldown_provider: str | None = None,
        project_label: str,
        macro_focus_label: str = "All macros",
        generated_at: float | None,
        keymaps: StatisticsPaneKeymaps,
    ) -> None:
        super().__init__()
        self._current_view = current_view
        self._selected_range = selected_range
        self._projects_group_by = projects_group_by
        self._macros_group_by = macros_group_by
        self._perf_group_by = perf_group_by
        self._footprint_lens = footprint_lens
        self._footprint_actor = footprint_actor
        self._footprint_area = footprint_area
        self._usage_group_by = usage_group_by
        self._usage_drilldown_provider = usage_drilldown_provider
        self._project_label = project_label
        self._macro_focus_label = macro_focus_label
        self._generated_at = generated_at
        self._keymaps = keymaps
        close_bindings: list[Binding | tuple[str, str, str]] = []
        if not is_unbound_key(self._keymaps.help):
            close_bindings.append(
                Binding(
                    self._keymaps.help,
                    "close",
                    "Close",
                    show=False,
                    priority=True,
                )
            )
        self._bindings = BindingsMap([*close_bindings, *self.BINDINGS])

    def compose(self) -> ComposeResult:
        close_keys: list[str] = []
        for candidate in (key_display_name(self._keymaps.help), "q", "Esc"):
            if candidate and candidate not in close_keys:
                close_keys.append(candidate)
        close_hint = "/".join(close_keys)
        with Container(id="statistics-help-container"):
            yield Static(self._title(), id="statistics-help-title")
            with VerticalScroll(id="statistics-help-scroll"):
                yield Static(self._content(), id="statistics-help-content")
            yield Static(
                f"j/k scroll · Ctrl+D/U page · g/G top/bottom · {close_hint} close",
                id="statistics-help-footer",
            )

    def _title(self) -> Text:
        title = Text(justify="center")
        title.append("Statistics Help", style=f"bold {ACCENT}")
        title.append(f"  ·  {VIEW_LABELS[self._current_view]}", style="bold")
        return title

    def _content(self) -> RenderableType:
        sections: list[RenderableType] = [
            self._section("Views", self._views_text()),
            Text(""),
            self._section("Controls", self._controls_text()),
            Text(""),
            self._section("Metric glossary", self._glossary_text()),
            Text(""),
            self._section("Runner methodology", self._runner_methodology_text()),
            Text(""),
            self._section("Macro methodology", self._macro_methodology_text()),
            Text(""),
            self._section("Perf methodology", self._perf_methodology_text()),
            Text(""),
            self._section("Usage methodology", self._usage_methodology_text()),
            Text(""),
            self._section("Data & freshness", self._freshness_text()),
        ]
        if self._current_view == "footprint":
            sections[2:2] = [
                self._section("Footprint", self._footprint_methodology_text()),
                Text(""),
            ]
        return Group(*sections)

    @staticmethod
    def _section(title: str, body: Text) -> Panel:
        return Panel(body, title=title, border_style=ACCENT, padding=(0, 1))

    def _scroll(self) -> VerticalScroll:
        return self.query_one("#statistics-help-scroll", VerticalScroll)

    def action_close(self) -> None:
        self.dismiss(None)

    def action_scroll_line_down(self) -> None:
        self._scroll().scroll_relative(y=1, animate=False)

    def action_scroll_line_up(self) -> None:
        self._scroll().scroll_relative(y=-1, animate=False)

    def action_scroll_down(self) -> None:
        scroll = self._scroll()
        scroll.scroll_relative(
            y=max(1, scroll.scrollable_content_region.height // 2),
            animate=False,
        )

    def action_scroll_up(self) -> None:
        scroll = self._scroll()
        scroll.scroll_relative(
            y=-max(1, scroll.scrollable_content_region.height // 2),
            animate=False,
        )

    def action_scroll_top(self) -> None:
        self._scroll().scroll_home(animate=False)

    def action_scroll_bottom(self) -> None:
        self._scroll().scroll_end(animate=False)


__all__ = ["StatisticsHelpModal"]
