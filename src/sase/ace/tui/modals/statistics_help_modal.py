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

from sase.ace.tui.keymaps import (
    StatisticsPaneKeymaps,
    key_display_name,
    statistics_help_bindings,
)
from sase.ace.tui.keymaps.key_validation import is_unbound_key
from sase.ace.tui.keymaps.metadata import _STATISTICS_BINDING_META
from sase.core.time import format_local
from sase.stats.ranges import StatsRange

from sase.stats.registry import (
    DEFAULT_USAGE_GROUP_BY,
    STATISTICS_VIEW_BY_ID,
    VIEW_DESCRIPTIONS,
    VIEW_LABELS,
    VIEW_LEGENDS,
    VIEW_ORDER,
    MacrosGroupBy,
    PerfGroupBy,
    ProjectsGroupBy,
    StatisticsView,
    UsageGroupBy,
    statistics_group_label,
    statistics_view_supports_grouping,
)
from .statistics_view_picker_model import (
    STATISTICS_VIEW_DIGIT_MAP,
    resolve_picker_repeat_key,
)

_ACCENT = "#FF87D7"
_CYAN = "#87D7FF"
_GOLD = "#FFD700"
_GREEN = "#5FD75F"


class StatisticsHelpModal(ModalScreen[None]):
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
        title.append("Statistics Help", style=f"bold {_ACCENT}")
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
        return Panel(body, title=title, border_style=_ACCENT, padding=(0, 1))

    def _views_text(self) -> Text:
        text = Text()
        for index, view in enumerate(VIEW_ORDER):
            if index:
                text.append("\n")
            marker = "●" if view == self._current_view else "○"
            marker_style = f"bold {_ACCENT}" if view == self._current_view else "dim"
            digit = STATISTICS_VIEW_DIGIT_MAP.get(view)
            glyph = STATISTICS_VIEW_BY_ID[view].glyph
            shortcut_prefix = f"{digit} " if digit else "  "
            text.append(f"{marker} {shortcut_prefix}{glyph} ", style=marker_style)
            text.append(VIEW_LABELS[view], style="bold")
            if view == self._current_view:
                text.append(" (current)", style=marker_style)
            text.append(f" — {VIEW_DESCRIPTIONS[view]}", style="dim")
        return text

    def _controls_text(self) -> Text:
        bindings = statistics_help_bindings(self._keymaps)
        text = Text()
        visible_count = 0
        for (action, description), (key, _) in zip(
            _STATISTICS_BINDING_META, bindings, strict=True
        ):
            if not key:
                continue
            if action in {
                "cycle_actor",
                "find_feature",
                "copy_feature_id",
                "keep_feature",
                "later_feature",
                "cut_feature",
                "undo_feature_decision",
                "finish_footprint_review",
            } and (self._current_view != "footprint"):
                continue
            if action in {"next_row", "prev_row"} and self._current_view not in {
                "footprint",
                "usage",
            }:
                continue
            if action == "open_row" and not (
                (
                    self._current_view == "footprint"
                    and self._footprint_lens == "map"
                    and self._footprint_area is None
                )
                or (
                    self._current_view == "usage"
                    and self._usage_drilldown_provider is None
                )
            ):
                continue
            if action == "drill_up" and not (
                (self._current_view == "footprint" and self._footprint_area is not None)
                or (
                    self._current_view == "usage"
                    and self._usage_drilldown_provider is not None
                )
            ):
                continue
            if action == "cycle_group" and (
                not statistics_view_supports_grouping(self._current_view)
                or (
                    self._current_view == "usage"
                    and self._usage_drilldown_provider is not None
                )
            ):
                continue
            if (
                action in {"cycle_project_filter", "cycle_project_filter_reverse"}
                and self._current_view == "footprint"
            ):
                continue
            if (
                action in {"focus_macro", "clear_macro_focus"}
                and self._current_view != "macros"
            ):
                continue
            if visible_count:
                text.append("\n")
            display_key = key
            display_desc = description
            if self._current_view == "usage":
                if action == "next_row":
                    display_desc = "Next Row"
                elif action == "prev_row":
                    display_desc = "Previous Row"
                    if "k" not in key.split(" / "):
                        display_key = f"{key} / k"
                elif action == "open_row":
                    display_desc = "Open Provider"
                elif action == "drill_up":
                    display_desc = "Back to Overview"
            text.append(f" {display_key} ", style=f"bold reverse {_ACCENT}")
            text.append(f" {display_desc}", style="bold")
            text.append(f" — {self._control_value(action)}", style="dim")
            visible_count += 1
        return text

    def _control_value(self, action: str) -> str:
        if action in {"prev_view", "next_view"}:
            return f"current view: {VIEW_LABELS[self._current_view]}"
        if action == "select_view":
            key = key_display_name(self._keymaps.select_view)
            digits = tuple(
                digit
                for view in VIEW_ORDER
                if (digit := STATISTICS_VIEW_DIGIT_MAP.get(view))
            )
            if len(digits) > 1:
                digit_phrase = f"digits {digits[0]}-{digits[-1]} jump when empty; "
            elif digits:
                digit_phrase = f"digit {digits[0]} jumps when empty; "
            else:
                digit_phrase = ""
            return (
                f"press {key} to open picker; type to filter by name or metric "
                f"(e.g. usage for the 10th view); "
                f"{digit_phrase}"
                f"Enter selects, Esc cancels; current view: {VIEW_LABELS[self._current_view]}"
            )
        if action == "jump_to_entry":
            key = key_display_name(self._keymaps.jump_to_entry)
            opener = key_display_name(self._keymaps.select_view)
            open_phrase = (
                f"press {key} to open picker like {opener}"
                if opener
                else f"press {key} to open picker"
            )
            repeat_key = resolve_picker_repeat_key(self._keymaps.jump_to_entry)
            if repeat_key is not None:
                return (
                    f"{open_phrase}; "
                    f"empty {repeat_key} returns to Last when available; Esc cancels"
                )
            return (
                f"{open_phrase}; "
                "type to filter or press Enter for Last when available; Esc cancels"
            )
        if action in {"cycle_range", "cycle_range_reverse"}:
            return (
                f"{self._selected_range.display_label} · {self._selected_range.label}"
            )
        if action == "custom_range":
            return "enter a relative, calendar, or exact date range"
        if action == "cycle_group":
            if self._current_view == "macros":
                return f"Macros · {self._macros_group_label()}"
            if self._current_view == "perf":
                return f"Perf · {self._perf_group_label()}"
            if self._current_view == "footprint":
                return (
                    "Footprint · "
                    f"{statistics_group_label('footprint', self._footprint_lens)}"
                )
            if self._current_view == "usage":
                return f"Usage · {self._usage_group_label()}"
            return f"Projects · {self._projects_group_label()}"
        if action == "cycle_actor":
            return f"current actor: {self._footprint_actor}"
        if action == "next_row":
            if self._current_view == "usage":
                return "move down in the Usage provider or window list"
            return "move down in the Footprint list"
        if action == "prev_row":
            if self._current_view == "usage":
                return "move up in the Usage provider or window list (k also moves up)"
            return "move up in the Footprint list"
        if action == "open_row":
            if self._current_view == "usage":
                return "drill into the selected provider"
            return "open the selected map area"
        if action == "drill_up":
            if self._current_view == "usage":
                return "return from provider drilldown to Usage overview"
            return "return from the selected area to the map"
        if action == "find_feature":
            return "find any catalog feature and drill to its area"
        if action == "copy_feature_id":
            return "copy the selected feature ID (or area name)"
        if action == "keep_feature":
            return "choose a reason and keep the selected feature"
        if action == "later_feature":
            return "snooze the selected feature for 30 days"
        if action == "cut_feature":
            return "mark the selected feature for an agent review plan"
        if action == "undo_feature_decision":
            return "clear the selected feature's local review decision"
        if action == "finish_footprint_review":
            return "confirm and launch #footprint_review for marked decisions"
        if action == "cycle_project_filter":
            return f"next ranked project (seeded); current: {self._project_label}"
        if action == "cycle_project_filter_reverse":
            return f"previous ranked project (seeded); current: {self._project_label}"
        if action == "focus_macro":
            return f"choose from loaded macros; current: {self._macro_focus_label}"
        if action == "clear_macro_focus":
            return f"return to All macros; current: {self._macro_focus_label}"
        if action in {"scroll_down", "scroll_up"}:
            return "move the Statistics body by half of its visible height"
        if action == "refresh":
            return "reload now; auto-refreshes every 30 seconds while visible"
        if action == "help":
            return "this contextual guide"
        return ""

    def _projects_group_label(self) -> str:
        return statistics_group_label("projects", self._projects_group_by)

    def _macros_group_label(self) -> str:
        return statistics_group_label("macros", self._macros_group_by)

    def _perf_group_label(self) -> str:
        return statistics_group_label("perf", self._perf_group_by)

    def _usage_group_label(self) -> str:
        return statistics_group_label("usage", self._usage_group_by)

    def _footprint_methodology_text(self) -> Text:
        text = Text()
        text.append("Map", style=f"bold {_CYAN}")
        text.append(
            " — every catalog area; recency bars, no recorded use, and not measured "
            "are separate states. "
            f"{key_display_name(self._keymaps.open_row)} opens an area; "
            f"{key_display_name(self._keymaps.drill_up)} returns to the map.\n",
            style="dim",
        )
        text.append("Lens", style=f"bold {_CYAN}")
        text.append(
            " — g cycles the map, cold, fading, agent-only, dead paths, friction, "
            "hot, coverage, and decisions rows.\n",
            style="dim",
        )
        text.append("Actor", style=f"bold {_CYAN}")
        text.append(
            " — a cycles you, agents, automation, and everyone.\n",
            style="dim",
        )
        text.append("Preview", style=f"bold {_CYAN}")
        text.append(
            " — candidate counts remain provisional until the active-day gate is met; "
            "the view never treats missing coverage as zero use.\n",
            style="dim",
        )
        text.append("Card", style=f"bold {_CYAN}")
        text.append(
            " — the evidence card beside (wide) or below (narrow) the list "
            "follows the highlight; the area summary shows map areas.\n",
            style="dim",
        )
        text.append("Finder", style=f"bold {_CYAN}")
        text.append(
            f" — {key_display_name(self._keymaps.find_feature)} filters every "
            "catalog feature and drills to its area; "
            f"{key_display_name(self._keymaps.copy_feature_id)} copies the ID.",
            style="dim",
        )
        return text

    def _glossary_text(self) -> Text:
        text = Text()
        for view_index, view in enumerate(VIEW_ORDER):
            if view_index:
                text.append("\n")
            text.append(f"{VIEW_LABELS[view]}: ", style=f"bold {_CYAN}")
            for legend_index, legend in enumerate(VIEW_LEGENDS[view]):
                if legend_index:
                    text.append(" · ", style="dim")
                text.append(legend.term, style="bold")
                text.append(f" = {legend.meaning}", style="dim")
        return text

    def _freshness_text(self) -> Text:
        text = Text()
        text.append("Source", style="bold")
        text.append(
            " — Overview, Runners, Providers, Activity, Macros, and Plans & "
            "Questions query durable agent-run records through the Rust "
            "statistics bindings. Projects reports default-branch output, "
            "committed plans, lifetime code, and this machine's runs. Perf "
            "combines TUI logs with the telemetry metric store. Footprint reads "
            "the separate local usage ledger. Usage reads forward-only allowance "
            "history in ~/.sase/provider_usage_history.sqlite merged with the live "
            "provider usage snapshot without probing providers.\n",
            style="dim",
        )
        text.append("Range", style=f"bold {_GOLD}")
        text.append(f" — {self._selected_range.label}.\n", style="dim")
        text.append("Refresh", style=f"bold {_GREEN}")
        text.append(
            " — automatically every 30 seconds while Statistics is visible; "
            "the refresh control reloads immediately.\n",
            style="dim",
        )
        text.append("Last loaded", style="bold")
        if self._generated_at is None:
            text.append(" — not yet loaded.", style="dim italic")
        else:
            loaded = format_local(
                self._generated_at,
                "%Y-%m-%d %H:%M:%S %Z",
            )
            text.append(f" — {loaded}.", style="dim")
        return text

    def _runner_methodology_text(self) -> Text:
        """Explain the runner contract and present-day capacity caveat."""
        rows = (
            (
                "Eligibility",
                "A standalone agent or a live parallel session member each hold "
                "one runner slot; a serial session — root, live serial child, "
                "monitor, or post-handoff follow-up — holds one slot for as "
                "long as any of its turns is live. Non-agent workflow steps "
                "do not.",
            ),
            (
                "Overlap",
                "Carry-in agents and live agents are included only where they overlap "
                "the selected window, and are clipped to its start and end.",
            ),
            (
                "Slot yields",
                "Question waits that release a runner slot are excluded; plan-review "
                "waits remain occupied.",
            ),
            (
                "Zero occupancy",
                "Idle wall time with no eligible runner is retained in the exact "
                "distribution.",
            ),
            (
                "Average",
                "Concurrency is time-weighted: runner-seconds divided by analyzed "
                "wall-clock seconds, never an average of slice averages.",
            ),
            (
                "All time",
                "Coverage begins at the earliest valid recorded runner segment rather "
                "than the Unix epoch.",
            ),
            (
                "Project scope",
                f"{self._project_label}; the filter is applied before concurrency is "
                "combined.",
            ),
            (
                "Skipped data",
                "Malformed rows, invalid bounds, lanes without trustworthy ends, and "
                "user-hidden rows are reported and omitted without discarding the "
                "remaining valid snapshot.",
            ),
            (
                "Current limit",
                "The displayed max_running_agents value is today's effective global "
                "reference (including a live temporary override), not a historical "
                "limit or project-specific capacity.",
            ),
        )
        text = Text()
        for index, (term, meaning) in enumerate(rows):
            if index:
                text.append("\n")
            text.append(f"{term} — ", style=f"bold {_CYAN}")
            text.append(meaning, style="dim")
        return text

    def _perf_methodology_text(self) -> Text:
        """Explain percentile method, thresholds, global scope, and coverage."""
        rows = (
            (
                "Percentiles (logs)",
                "Startup and stall medians, and Launch p95: Nearest-rank on the "
                "sorted sample at index round(q * (n - 1)), clamped to "
                "[0, n - 1]; the same method JKPerfTimer.summary() uses.",
            ),
            (
                "Percentiles (telemetry)",
                "Latency & reliability rows and the Agent/LLM p95 tiles: linear "
                "interpolation between cumulative histogram bucket bounds, not a "
                "nearest-rank sample.",
            ),
            (
                "Latency and errors",
                "Agent and LLM tiles use the configured telemetry.health_thresholds "
                "(p95_latency_* and error_rate_*), matching sase telemetry health.",
            ),
            (
                "Startup and stalls",
                "Documented module constants: startup is ok below 2s and warn "
                "below 5s; stalls are ok at zero, warn on any hitch, and critical "
                "on any stall.",
            ),
            (
                "Global",
                "Perf is not project-scoped. Telemetry histograms are labeled by "
                "provider, workflow, or hook type, never by project, and TUI perf "
                "logs carry no project. The project chip stays visible but is not "
                "applied.",
            ),
            (
                "Counts",
                "Perf counts come from the telemetry store and the TUI logs, not "
                "the artifact index, so they are not comparable with the run "
                "counts on Overview, Projects, or Macros.",
            ),
            (
                "Retention",
                "The telemetry store rolls raw samples up after 48 hours and the "
                "JSONL logs are byte-bounded, so All time means as far back as the "
                "retained data goes.",
            ),
            (
                "Probes",
                "SASE_TUI_PERF records per-keystroke j/k timings and "
                "SASE_TUI_TRACE records hot-path spans. SASE_TUI_HEAP records "
                "top tracemalloc allocation sites. The view reports those env "
                "vars as on or off and does not parse the probe files.",
            ),
        )
        text = Text()
        for index, (term, meaning) in enumerate(rows):
            if index:
                text.append("\n")
            text.append(f"{term} — ", style=f"bold {_CYAN}")
            text.append(meaning, style="dim")
        return text

    def _usage_methodology_text(self) -> Text:
        """Explain Usage allowance history, independent windows, and navigation."""
        rows = (
            (
                "Source",
                "Forward-only allowance samples in "
                "~/.sase/provider_usage_history.sqlite merged with the live "
                "usage snapshot; strictly offline and read-only.",
            ),
            (
                "Y-axis & badges",
                "Charts plot peak % used per bin from 0% floor to 100% cap "
                "(critical bins highlight red); Tightest Now and Low badges "
                "report % left.",
            ),
            (
                "Independent windows",
                "Overlapping windows (weekly, 5h session, model-family) remain "
                "independent percentages and are never summed or averaged.",
            ),
            (
                "Lenses & Drilldown",
                "Press g on Overview to cycle Weekly Windows, Session Windows, "
                "and All Windows; j/k move rows, Enter opens provider Drilldown "
                "(with local machine activity correlation), and Backspace "
                "returns to Overview.",
            ),
            (
                "Global scope",
                "Usage is subscription-level, not project-scoped. The Project "
                "chip stays visible as not applied while preserving your "
                "filter for other views.",
            ),
        )
        text = Text()
        for index, (term, meaning) in enumerate(rows):
            if index:
                text.append("\n")
            text.append(f"{term} — ", style=f"bold {_CYAN}")
            text.append(meaning, style="dim")
        return text

    def _macro_methodology_text(self) -> Text:
        """Explain the launch-boundary macro counting contract."""
        rows = (
            (
                "Source",
                "Counts come from the launch-boundary macros.json written before "
                "prompt expansion.",
            ),
            (
                "Excluded",
                "Workflow step-template references are excluded.",
            ),
            (
                "Runs vs Refs",
                "A run counts once per macro name; Refs counts argument variants "
                "separately.",
            ),
            (
                "Partners",
                "Partners are other macros referenced in the same run.",
            ),
            (
                "Swarms",
                "A swarm origin is attributed to every agent the swarm launched; "
                "attribution is forward-only, so runs launched before this release "
                "are not backfilled.",
            ),
            (
                "Project scope",
                f"{self._project_label}; the project filter is applied before "
                "aggregation.",
            ),
            (
                "History",
                "Historical rows appear after the artifact index has been rebuilt "
                "at its current schema.",
            ),
        )
        text = Text()
        for index, (term, meaning) in enumerate(rows):
            if index:
                text.append("\n")
            text.append(f"{term} — ", style=f"bold {_CYAN}")
            text.append(meaning, style="dim")
        return text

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
