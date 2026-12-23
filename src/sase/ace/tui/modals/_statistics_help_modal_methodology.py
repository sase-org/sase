"""Metric and data methodology sections for the Statistics help modal."""

from __future__ import annotations

from rich.text import Text

from sase.ace.tui.keymaps import key_display_name
from sase.core.time import format_local
from sase.stats.registry import VIEW_LABELS, VIEW_LEGENDS, VIEW_ORDER

from ._statistics_help_modal_shared import (
    CYAN,
    GOLD,
    GREEN,
    StatisticsHelpModalState,
)


class StatisticsHelpMethodologyMixin(StatisticsHelpModalState):
    """Render methodology, glossary, and freshness information."""

    def _footprint_methodology_text(self) -> Text:
        text = Text()
        text.append("Map", style=f"bold {CYAN}")
        text.append(
            " — every catalog area; recency bars, no recorded use, and not measured "
            "are separate states. "
            f"{key_display_name(self._keymaps.open_row)} opens an area; "
            f"{key_display_name(self._keymaps.drill_up)} returns to the map.\n",
            style="dim",
        )
        text.append("Lens", style=f"bold {CYAN}")
        text.append(
            " — g cycles the map, cold, fading, agent-only, dead paths, friction, "
            "hot, coverage, and decisions rows.\n",
            style="dim",
        )
        text.append("Actor", style=f"bold {CYAN}")
        text.append(
            " — a cycles you, agents, automation, and everyone.\n",
            style="dim",
        )
        text.append("Preview", style=f"bold {CYAN}")
        text.append(
            " — candidate counts remain provisional until the active-day gate is met; "
            "the view never treats missing coverage as zero use.\n",
            style="dim",
        )
        text.append("Card", style=f"bold {CYAN}")
        text.append(
            " — the evidence card beside (wide) or below (narrow) the list "
            "follows the highlight; the area summary shows map areas.\n",
            style="dim",
        )
        text.append("Finder", style=f"bold {CYAN}")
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
            text.append(f"{VIEW_LABELS[view]}: ", style=f"bold {CYAN}")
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
        text.append("Range", style=f"bold {GOLD}")
        text.append(f" — {self._selected_range.label}.\n", style="dim")
        text.append("Refresh", style=f"bold {GREEN}")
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
            text.append(f"{term} — ", style=f"bold {CYAN}")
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
            text.append(f"{term} — ", style=f"bold {CYAN}")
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
                "Charts & badges",
                "Charts plot the lowest % left in each time column. Past now, a "
                "darker fill forecasts the level to the next reset: green lasts, "
                "amber or red runs out. Red hatching is empty, a dashed line is "
                "a reset, and dots are missing samples. Tightest Now and Low "
                "badges report % left.",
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
            text.append(f"{term} — ", style=f"bold {CYAN}")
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
            text.append(f"{term} — ", style=f"bold {CYAN}")
            text.append(meaning, style="dim")
        return text
