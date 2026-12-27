"""Per-repo commit breakdown and its card block for the Projects report."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from rich.console import Group, RenderableType
from rich.text import Text

from sase.stats.project.models import ProjectStatsProject, ProjectStatsRepo
from sase.stats.render._repos_shared import repo_sort_key
from sase.stats.render._text import DASH, DIM, commits_total, lower_bound
from sase.stats.render.context import RenderContext
from sase.stats.render.primitives import fine_bar, format_count


@dataclass(frozen=True, slots=True)
class _RepoCommitRow:
    name: str
    kind: str
    commits: int
    partial: bool
    share: float
    unconfirmed: bool = False


@dataclass(frozen=True, slots=True)
class RepoHiddenRow:
    hidden_count: int
    commits: int
    share: float
    unconfirmed: bool = False


@dataclass(frozen=True, slots=True)
class _RepoUnmeasuredRow:
    name: str
    reason: str


type _RepoActiveRow = _RepoCommitRow | RepoHiddenRow


@dataclass(frozen=True, slots=True)
class _RepoCommitBreakdown:
    active: tuple[_RepoActiveRow, ...]
    unmeasured: tuple[_RepoUnmeasuredRow, ...]
    quiet: tuple[str, ...]
    shared_commits: int
    unconfirmed_quiet: frozenset[str] = frozenset()

    def quiet_names(self, ctx: RenderContext) -> list[str]:
        """Name the quiet repos, marking zeros that origin did not confirm."""
        return [
            f"{name} ({lower_bound('0', ctx)})"
            if name in self.unconfirmed_quiet
            else name
            for name in self.quiet
        ]


def repo_commit_breakdown(
    project: ProjectStatsProject,
    *,
    max_rows: int,
    unconfirmed: Collection[str] = (),
) -> _RepoCommitBreakdown | None:
    """Build the shared, code-repo-only commit breakdown for one project."""
    code_repos = tuple(repo for repo in project.repos if repo.tier == "code")
    if len(code_repos) < 2 or project.output is None or project.output.commits is None:
        return None

    unmeasured: list[_RepoUnmeasuredRow] = []
    quiet: list[str] = []
    unconfirmed_quiet: set[str] = set()
    active: list[ProjectStatsRepo] = []
    for repo in code_repos:
        if repo.status not in {"ok", "partial"} or repo.output is None:
            reason = repo.issue.message if repo.issue is not None else repo.status
            unmeasured.append(_RepoUnmeasuredRow(repo.name, reason))
            continue
        commits = repo.output.commits
        if commits is None:
            reason = repo.issue.message if repo.issue is not None else repo.status
            unmeasured.append(_RepoUnmeasuredRow(repo.name, reason))
            continue
        if commits > 0:
            active.append(repo)
        elif commits == 0:
            quiet.append(repo.name)
            if repo.id in unconfirmed:
                unconfirmed_quiet.add(repo.name)

    active.sort(key=repo_sort_key)
    denominator = sum(repo.output.commits or 0 for repo in active if repo.output)
    all_rows = [
        _RepoCommitRow(
            name=repo.name,
            kind=repo.kind,
            commits=repo.output.commits or 0,
            partial=repo.status == "partial",
            share=(repo.output.commits or 0) / denominator if denominator else 0.0,
            unconfirmed=repo.id in unconfirmed,
        )
        for repo in active
        if repo.output is not None
    ]

    cap = max(1, max_rows)
    if len(all_rows) > cap:
        visible = all_rows[: max(0, cap - 1)]
        hidden = all_rows[len(visible) :]
        hidden_commits = sum(row.commits for row in hidden)
        active_rows: tuple[_RepoActiveRow, ...] = tuple(visible) + (
            RepoHiddenRow(
                hidden_count=len(hidden),
                commits=hidden_commits,
                share=hidden_commits / denominator if denominator else 0.0,
                unconfirmed=any(row.unconfirmed for row in hidden),
            ),
        )
    else:
        active_rows = tuple(all_rows)

    total_active_commits = sum(row.commits for row in all_rows)
    shared = max(0, total_active_commits - project.output.commits)
    return _RepoCommitBreakdown(
        active=active_rows,
        unmeasured=tuple(unmeasured),
        quiet=tuple(quiet),
        shared_commits=shared,
        unconfirmed_quiet=frozenset(unconfirmed_quiet),
    )


def breakdown_commits(row: _RepoActiveRow, ctx: RenderContext) -> str:
    """Format one by-repo count, marked when it is only a lower bound."""
    partial = isinstance(row, _RepoCommitRow) and row.partial
    return commits_total(row.commits, ctx, low=partial or row.unconfirmed)


def render_repo_breakdown(
    breakdown: _RepoCommitBreakdown,
    ctx: RenderContext,
    accent: str,
) -> RenderableType:
    """Render the compact one-project card block."""
    from sase.stats.render.languages import breakdown_widths, make_breakdown_grid

    _name_cap, bar_width = breakdown_widths(ctx)

    table = make_breakdown_grid(ctx)

    active_commits = [row.commits for row in breakdown.active]
    max_commits = max(active_commits, default=0)
    for row in breakdown.active:
        if isinstance(row, RepoHiddenRow):
            name = Text(f"+{row.hidden_count} more repos", style=DIM)
            partial_note = Text()
        else:
            name = (
                Text(row.name, style="bold")
                if row.kind == "primary"
                else Text(row.name)
            )
            partial_note = (
                Text("partial history", style=DIM)
                if row.partial and ctx.width >= 80
                else Text()
            )
        count = breakdown_commits(row, ctx)
        percent = round(row.share * 100)
        share = "<1%" if row.share > 0 and percent == 0 else f"{percent}%"
        cells: list[RenderableType] = [name, count]
        if bar_width:
            cells.append(
                fine_bar(
                    row.commits,
                    max_commits,
                    width=bar_width,
                    style=accent,
                    ascii_fallback=not ctx.unicode,
                )
            )
        cells.extend([Text(share, style=DIM), partial_note])
        table.add_row(*cells, style=DIM if isinstance(row, RepoHiddenRow) else None)

    for unmeasured in breakdown.unmeasured:
        unmeasured_cells: list[RenderableType] = [
            Text(unmeasured.name, style=DIM),
            DASH,
        ]
        if bar_width:
            unmeasured_cells.append(Text(" " * bar_width))
        unmeasured_cells.extend(
            [Text("", style=DIM), Text(f"not measured: {unmeasured.reason}", style=DIM)]
        )
        table.add_row(*unmeasured_cells, style=DIM)

    notes: list[RenderableType] = [table]
    if breakdown.quiet:
        names = breakdown.quiet_names(ctx)[:6]
        if len(breakdown.quiet) > 6:
            names.append(f"+{len(breakdown.quiet) - 6} more")
        notes.append(
            Text(
                "no commits in range: " + ", ".join(names),
                style=DIM,
                no_wrap=True,
                overflow="ellipsis",
            )
        )
    if breakdown.shared_commits > 0:
        notes.append(
            Text(
                f"{format_count(breakdown.shared_commits)} commits are in more than one repo; "
                "the total counts each once",
                style=DIM,
                no_wrap=True,
                overflow="ellipsis",
            )
        )
    return Group(*notes)


__all__ = [
    "RepoHiddenRow",
    "breakdown_commits",
    "render_repo_breakdown",
    "repo_commit_breakdown",
]
