"""Catalog of Statistics views, groupings, and metric legends.

TUI modules, the Statistics help modal, and later CLI surfaces all read this
registry. View ids stay stable; ``cli_name`` is the singular noun each view
will use on the command line.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from rich.text import Text

from sase.footprint.constants import ACTOR_SCOPES, LENSES
from sase.stats.perf_query import PerfGroupBy

StatisticsView = Literal[
    "overview",
    "runners",
    "projects",
    "providers",
    "activity",
    "macros",
    "plans_questions",
    "perf",
    "footprint",
    "usage",
]
ProjectsGroupBy = Literal["project", "repo", "language", "model", "patch"]
MacrosGroupBy = Literal["usage", "model", "project", "pairing"]
UsageGroupBy = Literal["weekly", "session", "all"]
_STATISTICS_ACCENT = "#FF87D7"


@dataclass(frozen=True, slots=True)
class MetricLegend:
    """One concise definition displayed beneath a Statistics view."""

    term: str
    meaning: str


@dataclass(frozen=True, slots=True)
class StatisticsGrouping:
    """One grouping strategy a Statistics view can cycle through."""

    id: str
    label: str


@dataclass(frozen=True, slots=True)
class StatisticsViewSpec:
    """Navigation and caption metadata for one Statistics view."""

    id: StatisticsView
    label: str
    description: str
    compact_description: str
    glyph: str
    keywords: tuple[str, ...] = ()
    cli_name: str = ""
    groupings: tuple[StatisticsGrouping, ...] = ()
    legends: tuple[MetricLegend, ...] = ()


PROJECT_REPORT_GROUPINGS: tuple[ProjectsGroupBy, ...] = (
    "project",
    "repo",
    "language",
    "model",
    "patch",
)
PROJECT_REPORT_OPTION_MAP: tuple[tuple[str, str, str], ...] = (
    ("range", "-r", "cycle_range"),
    ("project", "-p", "cycle_project_filter"),
    ("group_by", "-g", "cycle_group"),
)
PROJECT_REPORT_CLI_ONLY_OPTIONS: tuple[str, ...] = ("-D", "-F", "-N", "-f", "-j")
PROJECT_REPORT_LEGENDS: tuple[MetricLegend, ...] = (
    MetricLegend(
        "Commits",
        "default-branch commits in code repos, by committer time in range",
    ),
    MetricLegend(
        "Agent share",
        "commits with an agent footer, divided by commits",
    ),
    MetricLegend(
        "Per day",
        "commits divided by elapsed 24-hour days, starting at the first commit's local day and using a one-day minimum",
    ),
    MetricLegend(
        "Pace",
        "daily commits in the SASE timezone; the zero-baseline sparkline bins long ranges by ISO week, month, quarter, then year, grouping years into N-year averages past the cell cap; peak is the busiest local day",
    ),
    MetricLegend(
        "Plans",
        "plan documents first committed to the plan store, by first-add committer time",
    ),
    MetricLegend(
        "By model",
        "commits and plans credited to a provider/model; rows including ? and ∅ sum to the total",
    ),
    MetricLegend(
        "By repo",
        "each code repo's commits in range, sidecars excluded; ≥ marks a lower bound, from shallow or truncated history or because origin could not confirm the count; a commit in several repos counts once in the total",
    ),
    MetricLegend(
        "?",
        "model not recorded (unpublished page, empty metadata, ambiguous session, or malformed tag)",
    ),
    MetricLegend(
        "∅",
        "no agent footer on the commit, or no proposer on the plan",
    ),
    MetricLegend(
        "Code lines",
        "role-classified source and test lines over the committed tree",
    ),
    MetricLegend("Tests", "test-line share of code lines"),
    MetricLegend("Doc lines", "non-blank documentation lines"),
    MetricLegend(
        "By language",
        "code lines per language, detected from file extension, then shebang, "
        "at each code repo's default-branch tip; repo rows show where they "
        "live; ? = code lines with no detected language; not counted = lines "
        "in files with no recognized language, shown when a repo has many",
    ),
    MetricLegend(
        "Age",
        "time since the first author-date commit across code repos",
    ),
    MetricLegend(
        "Active days",
        "distinct author dates in the SASE timezone",
    ),
    MetricLegend(
        "Runs",
        "agent runs launched on this machine, by launch time",
    ),
    MetricLegend("Success", "completed runs divided by all runs"),
    MetricLegend("Agent time", "summed run durations on this machine"),
    MetricLegend("Patches", "distinct attributed Patches on this machine"),
    MetricLegend(
        "Run commits",
        "commits recorded by runs, to code repos only (patch grouping)",
    ),
    MetricLegend(
        "Coverage",
        "resolved models among agent-tagged commits, plus unavailable sources",
    ),
)

_PROJECT_GROUP_LABELS: dict[str, str] = {
    "project": "By Project",
    "repo": "By Repo",
    "language": "By Language",
    "model": "By Model",
    "patch": "Project → Patch",
}
_PROJECTS_GROUPINGS: tuple[StatisticsGrouping, ...] = tuple(
    StatisticsGrouping(group_id, _PROJECT_GROUP_LABELS[group_id])
    for group_id in PROJECT_REPORT_GROUPINGS
)
_MACROS_GROUPINGS: tuple[StatisticsGrouping, ...] = (
    StatisticsGrouping("usage", "By Usage"),
    StatisticsGrouping("model", "By Model"),
    StatisticsGrouping("project", "By Project"),
    StatisticsGrouping("pairing", "Used With"),
)
_PERF_GROUPINGS: tuple[StatisticsGrouping, ...] = (
    StatisticsGrouping("subsystem", "By Subsystem"),
    StatisticsGrouping("provider", "By Provider"),
    StatisticsGrouping("workflow", "By Workflow"),
)
_FOOTPRINT_LENS_LABELS: dict[str, str] = {
    "map": "Map",
    "cold": "Cold",
    "fading": "Fading",
    "agent-only": "Agent-only",
    "dead-paths": "Dead paths",
    "friction": "Friction",
    "hot": "Hot",
    "coverage": "Coverage",
    "decisions": "Decisions",
}
FOOTPRINT_LENS_ORDER: tuple[str, ...] = LENSES
FOOTPRINT_ACTOR_ORDER: tuple[str, ...] = ACTOR_SCOPES
_FOOTPRINT_GROUPINGS: tuple[StatisticsGrouping, ...] = tuple(
    StatisticsGrouping(lens, _FOOTPRINT_LENS_LABELS[lens])
    for lens in FOOTPRINT_LENS_ORDER
)
DEFAULT_USAGE_GROUP_BY: UsageGroupBy = "weekly"
USAGE_REPORT_GROUPINGS: tuple[UsageGroupBy, ...] = (
    "weekly",
    "session",
    "all",
)
USAGE_GROUP_ORDER: tuple[UsageGroupBy, ...] = USAGE_REPORT_GROUPINGS
_USAGE_GROUP_LABELS: dict[str, str] = {
    "weekly": "Weekly Windows",
    "session": "Session Windows",
    "all": "All Windows",
}
_USAGE_GROUPINGS: tuple[StatisticsGrouping, ...] = tuple(
    StatisticsGrouping(group_id, _USAGE_GROUP_LABELS[group_id])
    for group_id in USAGE_REPORT_GROUPINGS
)
USAGE_REPORT_LEGENDS: tuple[MetricLegend, ...] = (
    MetricLegend(
        "Trend",
        "% left over time, continued past now as a forecast to the next reset; red hatching is empty, a dashed line is a reset, and dots are missing samples",
    ),
    MetricLegend(
        "Left",
        "Tightest Now and Low show % left, with <1% below one percent and 0% when nothing is left",
    ),
    MetricLegend(
        "Burn",
        "allowance used inside the range as a share of one full allowance, so resets can push it past 100%; overlapping windows never merge percentages",
    ),
    MetricLegend(
        "Burn rate",
        "share of the whole allowance used per day at each period's average; ~ marks a rough rate from under 2% of burn",
    ),
    MetricLegend(
        "Outlook",
        "whether what is left lasts until the reset at the recent rate: used up, idle, empty in a given time, or lasts to reset",
    ),
    MetricLegend(
        "Resets",
        "jitter-tolerant resets with 300s tolerance and early resets on drops of 15 points or more",
    ),
    MetricLegend(
        "Coverage",
        "cold start renders live Now values with history start and pre-history markers when samples are missing",
    ),
)


STATISTICS_VIEW_SPECS: tuple[StatisticsViewSpec, ...] = (
    StatisticsViewSpec(
        "overview",
        "Overview",
        (
            "Scan run volume and outcomes, commits, plans, questions, "
            "and trends at a glance."
        ),
        "Scan run outcomes, work totals, and trends.",
        glyph="◆",
        keywords=("home", "summary", "dashboard", "trends"),
        cli_name="overview",
        legends=(
            MetricLegend(
                "Success",
                "Success Rate tile = completed ÷ finished runs; "
                "Top projects column = completed ÷ all runs",
            ),
            MetricLegend("Delta", "run change vs the preceding equal-length window"),
            MetricLegend(
                "Run commits (this machine)",
                "commits recorded by runs on this machine, with distinct "
                "committing agents and committing runs; distinct from "
                "Projects default-branch commits and Patch Run commits",
            ),
            MetricLegend("Tiles", "click to open their detail view"),
        ),
    ),
    StatisticsViewSpec(
        "runners",
        "Runners",
        (
            "Track runner concurrency, occupancy, idle time, peaks, "
            "and today's global limit."
        ),
        "Track occupancy, peaks, idle time, and limits.",
        glyph="≡",
        keywords=("concurrency", "occupancy", "slots", "idle", "peaks", "limits"),
        cli_name="runner",
        legends=(
            MetricLegend(
                "Runner",
                "the live turn holding a sase agent's slot -- root, serial "
                "child, monitor, or follow-up -- plus each live parallel member",
            ),
            MetricLegend(
                "Window",
                "carry-in/live overlap clipped; slot-releasing question waits excluded",
            ),
            MetricLegend("Zero", "wall time with no eligible runner"),
            MetricLegend("Average", "runner-seconds ÷ analyzed wall time"),
            MetricLegend("All time", "begins at earliest valid runner coverage"),
            MetricLegend(
                "Project",
                "filtered before concurrency; first open seeds current",
            ),
            MetricLegend(
                "Skipped",
                "malformed rows, invalid bounds, missing ends, and user-hidden rows omitted",
            ),
            MetricLegend(
                "Current limit",
                "today's global reference, not historical or project capacity",
            ),
        ),
    ),
    StatisticsViewSpec(
        "projects",
        "Projects",
        (
            "Compare what projects produced, which models produced it, "
            "their code, and this machine's runs."
        ),
        "Compare output, models, code, and this machine's runs.",
        glyph="◫",
        keywords=("repos", "commits", "code", "languages", "patches", "pace", "loc"),
        cli_name="project",
        groupings=_PROJECTS_GROUPINGS,
        legends=PROJECT_REPORT_LEGENDS,
    ),
    StatisticsViewSpec(
        "providers",
        "Providers",
        (
            "Compare provider, model, and effort usage, success rates, "
            "and average runtime."
        ),
        "Compare model usage, success, and runtime.",
        glyph="◈",
        keywords=("models", "effort", "runtime", "success"),
        cli_name="provider",
        legends=(
            MetricLegend("Share", "share of all runs"),
            MetricLegend("Success", "completed ÷ all runs"),
            MetricLegend(
                "Avg runtime",
                "mean among runs with a valid finish/stop duration",
            ),
        ),
    ),
    StatisticsViewSpec(
        "activity",
        "Activity",
        "See which skills, memories, and workspaces agents use most.",
        "See top skills, memories, and workspaces.",
        glyph="✦",
        keywords=("skills", "memories", "workspaces"),
        cli_name="activity",
        legends=(
            MetricLegend(
                "Agents",
                "distinct agent names that used the skill or memory",
            ),
        ),
    ),
    StatisticsViewSpec(
        "macros",
        "Macros",
        (
            "Explore Macro adoption, model and project breakdowns, "
            "pairings, and focused details."
        ),
        "Explore Macro usage, pairings, and focus.",
        glyph="#",
        keywords=("x" + "prompts", "workflows", "pairings", "refs", "swarms"),
        cli_name="macro",
        groupings=_MACROS_GROUPINGS,
        legends=(
            MetricLegend("Runs", "runs whose launch prompt referenced the macro"),
            MetricLegend(
                "Refs",
                "references; the same name with different arguments counts twice",
            ),
            MetricLegend("Share", "share of runs that referenced any macro"),
            MetricLegend("Child share", "share of that macro's own runs"),
            MetricLegend("Agents", "distinct agent names"),
            MetricLegend("Used with", "macros referenced by the same run"),
            MetricLegend(
                "Scope",
                "launch-boundary references only; workflow step templates excluded",
            ),
        ),
    ),
    StatisticsViewSpec(
        "plans_questions",
        "Plans & Questions",
        (
            "Review plan decisions, epic structure, and how agents ask "
            "for clarification."
        ),
        "Review plan outcomes, epic shape, and questions.",
        glyph="?",
        keywords=("plans", "questions", "epics", "tales", "pq"),
        cli_name="plan",
        legends=(
            MetricLegend(
                "Project scope",
                "plans and questions honor the filter (first open seeds current); "
                "skills and memories honor it too, shown on the Activity view",
            ),
        ),
    ),
    StatisticsViewSpec(
        "perf",
        "Perf",
        (
            "Assess TUI responsiveness, launch and agent latency, stalls, "
            "and data health."
        ),
        "Assess responsiveness, latency, stalls, and health.",
        glyph="◔",
        keywords=(
            "performance",
            "latency",
            "stalls",
            "hitches",
            "p50",
            "p95",
            "startup",
            "telemetry",
        ),
        cli_name="perf",
        groupings=_PERF_GROUPINGS,
        legends=(
            MetricLegend("p50", "nearest-rank median of the window's samples"),
            MetricLegend(
                "p95",
                "nearest-rank 95th percentile; same method as JKPerfTimer",
            ),
            MetricLegend("Startup", "median visible-ready time; ok < 2s, warn < 5s"),
            MetricLegend("Launch", "p95 total launch time"),
            MetricLegend("Stall", "event-loop or message-pump freeze"),
            MetricLegend(
                "Hitch",
                "freeze ≥ hitch threshold; a stall-level freeze counts as both",
            ),
            MetricLegend(
                "Global",
                "Perf ignores the project filter; its sources have no project labels",
            ),
            MetricLegend(
                "Coverage",
                "how far retained logs and telemetry actually go",
            ),
            MetricLegend(
                "Resolution",
                "raw, 5m, 1h, or mixed — what the store served for this range",
            ),
            MetricLegend(
                "Latency p50/p95",
                "the Latency table and Agent/LLM tiles are interpolated "
                "histogram-bucket estimates, not nearest-rank",
            ),
        ),
    ),
    StatisticsViewSpec(
        "footprint",
        "Footprint",
        "Review feature usage by surface, lens, actor, and coverage.",
        "Review feature usage and coverage.",
        glyph="◎",
        keywords=(
            "features",
            "unused",
            "cold",
            "fading",
            "coverage",
            "lenses",
            "review",
        ),
        cli_name="footprint",
        groupings=_FOOTPRINT_GROUPINGS,
        legends=(
            MetricLegend(
                "Map",
                "the feature catalog grouped by area; recency and coverage stay distinct",
            ),
            MetricLegend(
                "Lens", "a focused view of cold, fading, hot, or uncertain use"
            ),
            MetricLegend("Actor", "you, agents, automation, or everyone"),
            MetricLegend(
                "Preview",
                "candidate counts stay provisional until the active-day gate is met",
            ),
        ),
    ),
    StatisticsViewSpec(
        "usage",
        "Usage",
        (
            "Track subscription allowance windows, burn rates, low incidents, "
            "and resets."
        ),
        "Track allowance windows, burn rates, and resets.",
        glyph="▣",
        keywords=(
            "allowance",
            "quota",
            "limits",
            "windows",
            "capacity",
            "subscription",
            "burn",
            "depletion",
            "resets",
            "remaining",
        ),
        cli_name="usage",
        groupings=_USAGE_GROUPINGS,
        legends=USAGE_REPORT_LEGENDS,
    ),
)
STATISTICS_VIEW_BY_ID: dict[StatisticsView, StatisticsViewSpec] = {
    spec.id: spec for spec in STATISTICS_VIEW_SPECS
}
VIEW_ORDER: tuple[StatisticsView, ...] = tuple(
    spec.id for spec in STATISTICS_VIEW_SPECS
)
VIEW_LABELS: dict[StatisticsView, str] = {
    spec.id: spec.label for spec in STATISTICS_VIEW_SPECS
}
VIEW_DESCRIPTIONS: dict[StatisticsView, str] = {
    spec.id: spec.description for spec in STATISTICS_VIEW_SPECS
}
VIEW_LEGENDS: dict[StatisticsView, tuple[MetricLegend, ...]] = {
    spec.id: spec.legends for spec in STATISTICS_VIEW_SPECS
}

PERF_GROUP_ORDER: tuple[PerfGroupBy, ...] = (
    "subsystem",
    "provider",
    "workflow",
)
PROJECTS_GROUP_ORDER: tuple[ProjectsGroupBy, ...] = PROJECT_REPORT_GROUPINGS
MACROS_GROUP_ORDER: tuple[MacrosGroupBy, ...] = (
    "usage",
    "model",
    "project",
    "pairing",
)


def validated_statistics_view(value: object) -> StatisticsView | None:
    """Return a catalog-backed Statistics view id, if valid.

    A stored ``xprompts`` id is read as ``macros`` unconditionally.
    """
    if isinstance(value, str):
        migrated = "macros" if value == "xprompts" else value
        if migrated in VIEW_ORDER:
            return migrated  # type: ignore[return-value]
    return None


def statistics_view_supports_grouping(view: StatisticsView) -> bool:
    """Return whether ``view`` exposes a configurable grouping strategy."""
    return bool(STATISTICS_VIEW_BY_ID[view].groupings)


def statistics_group_label(view: StatisticsView, grouping: str) -> str:
    """Return the registry label for ``view``'s ``grouping`` id."""
    for group in STATISTICS_VIEW_BY_ID[view].groupings:
        if group.id == grouping:
            return group.label
    return grouping


def statistics_view_description_text(
    spec: StatisticsViewSpec,
    *,
    width: int,
) -> Text:
    """Render the Statistics caption that fits ``width`` terminal cells."""
    full = Text(f"› {spec.description}", style=_STATISTICS_ACCENT)
    if width <= 0 or full.cell_len <= width:
        return full
    return Text(f"› {spec.compact_description}", style=_STATISTICS_ACCENT)


__all__ = [
    "DEFAULT_USAGE_GROUP_BY",
    "FOOTPRINT_ACTOR_ORDER",
    "FOOTPRINT_LENS_ORDER",
    "MACROS_GROUP_ORDER",
    "PERF_GROUP_ORDER",
    "PROJECTS_GROUP_ORDER",
    "PROJECT_REPORT_CLI_ONLY_OPTIONS",
    "PROJECT_REPORT_GROUPINGS",
    "PROJECT_REPORT_LEGENDS",
    "PROJECT_REPORT_OPTION_MAP",
    "USAGE_GROUP_ORDER",
    "USAGE_REPORT_GROUPINGS",
    "USAGE_REPORT_LEGENDS",
    "STATISTICS_VIEW_BY_ID",
    "STATISTICS_VIEW_SPECS",
    "VIEW_DESCRIPTIONS",
    "VIEW_LABELS",
    "VIEW_LEGENDS",
    "VIEW_ORDER",
    "MacrosGroupBy",
    "MetricLegend",
    "PerfGroupBy",
    "ProjectsGroupBy",
    "StatisticsGrouping",
    "StatisticsView",
    "StatisticsViewSpec",
    "UsageGroupBy",
    "statistics_group_label",
    "statistics_view_description_text",
    "statistics_view_supports_grouping",
    "validated_statistics_view",
]
