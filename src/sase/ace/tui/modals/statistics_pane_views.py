"""Rich renderables for the Admin Center Statistics pane views."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from rich import box
from rich.columns import Columns
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from sase.ace.tui.memory_project_chip import memory_project_chip
from sase.core.time import format_local, get_timezone
from sase.project_accents import project_accent
from sase.stats.loader import StatisticsViewData
from sase.stats.registry import VIEW_LEGENDS, StatisticsView
from sase.stats.render.primitives import format_duration, percent, share_bar
from .statistics_pane_perf import StatisticsPerfRenderingMixin
from .statistics_pane_projects import StatisticsProjectsRenderingMixin
from .statistics_pane_runners import StatisticsRunnersRenderingMixin
from .statistics_pane_macros import StatisticsMacrosRenderingMixin
from .statistics_pane_usage import StatisticsUsageRenderingMixin

_ACCENT = "#FF87D7"
_CYAN = "#87D7FF"
_GOLD = "#FFD700"
_GREEN = "#5FD75F"


def _bucket_span_label(seconds: int) -> str:
    """Describe a grouped Overview bucket's width, e.g. ``"7-day"``."""
    if seconds % 86_400 == 0:
        days = seconds // 86_400
        return f"{days}-day"
    hours = max(1, seconds // 3_600)
    return f"{hours}-hour"


class StatisticsViewsRenderingMixin(
    StatisticsPerfRenderingMixin,
    StatisticsMacrosRenderingMixin,
    StatisticsProjectsRenderingMixin,
    StatisticsRunnersRenderingMixin,
    StatisticsUsageRenderingMixin,
):
    """Build view-specific Rich renderables without performing any I/O."""

    _view: StatisticsView
    _project_filter: str | None
    size: Any

    def _view_renderable(self, result: StatisticsViewData) -> Any:
        if self._view == "footprint":
            from .statistics_pane_footprint import footprint_renderable

            return footprint_renderable(self, result)
        if self._view == "projects":
            return self._projects_renderable(result)
        if self._view == "usage":
            return self._usage_renderable(result)
        views = result.views
        if views is None:
            return Text("Loading statistics", style="dim italic")
        renderable: Any
        if self._view == "overview":
            renderable = self._overview_renderable(views.overview)
        elif self._view == "runners":
            renderable = self._runners_renderable(result)
        elif self._view == "providers":
            renderable = self._providers_renderable(views.providers)
        elif self._view == "activity":
            renderable = self._activity_renderable(views.activity, result)
        elif self._view == "macros":
            return self._macros_renderable(result)
        elif self._view == "plans_questions":
            renderable = self._plans_questions_renderable(
                views.plans_questions,
                requested_start_ts=result.selected_range.start_ts,
            )
        elif self._view == "perf":
            renderable = self._perf_renderable(result)
        else:
            renderable = Text("Unknown statistics view", style="dim italic")
        return Group(renderable, self._legend_note(self._view))

    @staticmethod
    def _legend_note(view: StatisticsView) -> Text:
        """Render one dim, newline-free metric definition line for ``view``."""
        note = Text(style="dim")
        for index, entry in enumerate(VIEW_LEGENDS[view]):
            if index:
                note.append("  ·  ")
            note.append(entry.term, style="bold dim")
            note.append(f" = {entry.meaning}")
        return note

    @staticmethod
    def _project_cell(
        project_key: str,
        project_label: str,
        *,
        bold: bool = True,
    ) -> Text:
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append("■ ", style=project_accent(project_key, among=(project_key,)))
        text.append(project_label, style="bold" if bold else None)
        return text

    @staticmethod
    def _format_timestamp(timestamp: float) -> str:
        if timestamp <= 0:
            return "—"
        return format_local(timestamp, "%b %d %H:%M")

    def _overview_renderable(self, overview: Any) -> Group:
        buckets = Table(box=box.SIMPLE, expand=True, show_header=True)
        buckets.add_column("Bucket", style="bold")
        buckets.add_column("Runs", justify="right", style=_CYAN)
        buckets.add_column("Scale", ratio=1)
        maximum = max((bucket.runs for bucket in overview.buckets), default=0)
        for bucket in overview.buckets:
            buckets.add_row(
                bucket.label,
                str(bucket.runs),
                share_bar(bucket.runs, maximum),
            )
        providers = self._count_table(
            "Provider", overview.top_providers, include_share=True
        )
        skills = Table(box=box.SIMPLE, expand=True)
        skills.add_column("Skill", style="bold")
        skills.add_column("Uses", justify="right", style=_CYAN)
        skills.add_column("Agents", justify="right")
        for row in overview.top_skills:
            skills.add_row(row.label, str(row.count), str(row.distinct_agents))
        projects = Table(box=box.SIMPLE, expand=True)
        projects.add_column("Project", style="bold", ratio=1)
        projects.add_column("Runs", justify="right", style=_CYAN)
        projects.add_column("Success", justify="right", style=_GREEN)
        for row in overview.top_projects:
            projects.add_row(
                self._project_cell(row.project_key, row.project_label),
                str(row.runs),
                percent(row.success_rate),
            )
        mini_table_width = max(24, (max(60, int(self.size.width or 100)) - 4) // 3)
        buckets_title = "Runs over time"
        if overview.bucket_group_seconds is not None:
            span = _bucket_span_label(overview.bucket_group_seconds)
            buckets_title = f"{buckets_title} · {span} buckets"
        return Group(
            Panel(buckets, title=buckets_title, border_style=_ACCENT),
            Columns(
                (
                    Panel(providers, title="Top providers", border_style=_CYAN),
                    Panel(skills, title="Top skills", border_style=_GOLD),
                    Panel(projects, title="Top projects", border_style=_GREEN),
                ),
                equal=True,
                expand=True,
                width=mini_table_width,
            ),
        )

    def _providers_renderable(self, providers: Any) -> Panel:
        table = Table(box=box.SIMPLE, expand=True)
        table.add_column("Provider", style="bold")
        table.add_column("Model")
        table.add_column("Effort")
        table.add_column("Runs", justify="right", style=_CYAN)
        table.add_column("Share", justify="right")
        table.add_column("Success", justify="right", style=_GREEN)
        table.add_column("Avg runtime", justify="right")
        for row in providers.rows:
            table.add_row(
                row.provider,
                row.model,
                row.effort,
                str(row.runs),
                percent(row.share),
                percent(row.success_rate),
                "—"
                if row.mean_runtime_seconds is None
                else format_duration(row.mean_runtime_seconds),
            )
        return Panel(table, title="Provider → model → effort", border_style=_ACCENT)

    def _activity_renderable(
        self, activity: Any, result: StatisticsViewData
    ) -> Columns:
        skills = self._activity_table("Skill", activity.skills)
        memories = self._activity_table("Memory", activity.memories, result)
        workspaces = Table(box=box.SIMPLE, expand=True)
        workspaces.add_column("Workspace", style="bold")
        workspaces.add_column("Runs", justify="right", style=_CYAN)
        for row in activity.workspaces:
            workspaces.add_row(
                f"{row.project_label} · {row.workspace_num}",
                str(row.runs),
            )
        return Columns(
            (
                Panel(skills, title="Top skills", border_style=_ACCENT),
                Panel(memories, title="Top memories", border_style=_CYAN),
                Panel(workspaces, title="Top workspaces", border_style=_GOLD),
            ),
            equal=True,
            expand=True,
        )

    def _plans_questions_renderable(
        self, view: Any, *, requested_start_ts: int
    ) -> Group:
        plans_summary = Text(
            f"Proposed  {view.plans_proposed}  ·  Approved  {view.plans_approved}  ·  "
            f"Rejected  {view.plans_rejected}  ·  Feedback  {view.plans_feedback}  ·  "
            f"Pending  {view.plans_pending}"
        )
        tiers = self._count_table("Tier", view.plan_tiers)
        phases = self._distribution_table("Phases", view.phases_per_epic)
        questions_summary = Text(
            f"Sessions  {view.question_sessions}  ·  Asking agents  {view.asking_agents}"
        )
        questions_summary.append(f"  ·  Questions  {view.questions}")
        question_sizes = self._distribution_table(
            "Questions", view.questions_per_session
        )
        columns = Columns(
            (
                Panel(
                    Group(
                        plans_summary,
                        tiers,
                        Text(
                            f"Mean phases per epic: {view.mean_phases_per_epic:.2f}",
                            style="dim",
                        ),
                        phases,
                    ),
                    title="Plans",
                    border_style=_ACCENT,
                ),
                Panel(
                    Group(
                        questions_summary,
                        Text(
                            "Mean questions per session"
                            f": {view.mean_questions_per_session:.2f}",
                            style="dim",
                        ),
                        question_sizes,
                    ),
                    title="Questions",
                    border_style=_CYAN,
                ),
            ),
            equal=True,
            expand=True,
        )
        if (
            view.coverage_start_ts is None
            or requested_start_ts >= view.coverage_start_ts
        ):
            return Group(columns)
        coverage_start = datetime.fromtimestamp(view.coverage_start_ts, get_timezone())
        coverage_note = Text(
            "Plan/question data begins "
            f"{coverage_start:%b} {coverage_start.day}, {coverage_start.year}",
            style=_GOLD,
        )
        return Group(coverage_note, columns)

    @staticmethod
    def _count_table(
        label: str,
        rows: Any,
        *,
        include_share: bool = False,
    ) -> Table:
        table = Table(box=box.SIMPLE, expand=True)
        table.add_column(label, style="bold", ratio=1)
        table.add_column("Count", justify="right", style=_CYAN)
        if include_share:
            table.add_column("Share", justify="right")
            table.add_column("Scale")
        for row in rows:
            values = [row.label, str(row.count)]
            if include_share:
                share = row.share or 0.0
                values.extend(
                    [
                        percent(share),
                        share_bar(share, 1.0),
                    ]
                )
            table.add_row(*values)
        return table

    @staticmethod
    def _activity_table(
        label: str, rows: Any, result: StatisticsViewData | None = None
    ) -> Table:
        table = Table(box=box.SIMPLE, expand=True)
        table.add_column(label, style="bold", ratio=1)
        table.add_column("Count", justify="right", style=_CYAN)
        table.add_column("Agents", justify="right")
        for row in rows:
            name = Text(row.label)
            if result is not None and row.owner and row.owner != result.project_filter:
                chip = memory_project_chip(
                    row.owner, snapshot=result.project_display_snapshot
                )
                name = Text.assemble(chip, " ", name)
            table.add_row(name, str(row.count), str(row.distinct_agents))
        return table

    @staticmethod
    def _distribution_table(label: str, rows: Any) -> Table:
        table = Table(box=box.SIMPLE, expand=True)
        table.add_column(label, style="bold")
        table.add_column("Count", justify="right", style=_CYAN)
        table.add_column("Scale", ratio=1)
        maximum = max((row.count for row in rows), default=0)
        for row in rows:
            table.add_row(
                row.label,
                str(row.count),
                share_bar(row.count, maximum),
            )
        return table


__all__ = ["StatisticsViewsRenderingMixin"]
