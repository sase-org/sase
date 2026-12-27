"""Code-repo table and portfolio project tree for the Projects repo view."""

from __future__ import annotations

from rich.cells import cell_len
from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

from sase.project_accents import project_accent
from sase.stats.project.models import ProjectStatsProject, ProjectStatsRepo
from sase.stats.project.view import ProjectStatsView
from sase.stats.render._repos_records import records_table
from sase.stats.render._repos_shared import (
    RepoTableRow,
    base_table,
    repo_sort_key,
    status_name,
)
from sase.stats.render._text import (
    DASH,
    DIM,
    agent_share_cell,
    commits_total,
    format_ts,
    maybe_int,
    not_counted_label,
    range_heading,
    repo_commits_cell,
    share_of,
    square_glyph,
)
from sase.stats.render.context import RenderContext


def _project_cell(project: ProjectStatsProject, ctx: RenderContext) -> Text:
    accent = project_accent(project.key, among=(project.key,))
    text = Text()
    text.append(f"{square_glyph(ctx)} ", style=accent)
    text.append(project.label, style="bold")
    if project.state == "unregistered":
        text.append(" (unregistered)", style=DIM)
    elif project.state == "disabled":
        text.append(" (disabled)", style=DIM)
    return text


def _project_sort_key(project: ProjectStatsProject) -> tuple[float, str, str]:
    commits = None if project.output is None else project.output.commits
    return (
        float("inf") if commits is None else -commits,
        project.label.casefold(),
        project.key,
    )


def _repo_snapshot_cells(
    repo: ProjectStatsRepo, ctx: RenderContext, *, low: bool
) -> tuple[RenderableType, RenderableType, str, str, RenderableType, str]:
    from sase.stats.project.languages import repo_code_lines, repo_test_lines
    from sase.stats.render.languages import language_cell_text, top_language

    snapshot = repo.snapshot
    output = repo.output
    code_lines = repo_code_lines(snapshot)
    if snapshot is None or code_lines is None:
        lines_text: str = maybe_int(None)
        tests_text: str = DASH
        language_text: RenderableType = Text(DASH, style=DIM)
    else:
        lines_text = maybe_int(code_lines)
        test_lines = repo_test_lines(snapshot)
        if test_lines is None:
            test_lines = snapshot.test_lines
        tests_text = DASH if test_lines is None else share_of(test_lines, code_lines)
        top = top_language(snapshot.languages)
        if top is None:
            language_text = Text(DASH, style=DIM)
        else:
            language_text = language_cell_text(top[0], top[1], code_lines, ctx)
    return (
        repo_commits_cell(repo, ctx, low=low),
        agent_share_cell(output),
        lines_text,
        tests_text,
        language_text,
        maybe_int(None if snapshot is None else snapshot.doc_lines),
    )


def _repo_date_cells(repo: ProjectStatsRepo, ctx: RenderContext) -> tuple[str, str]:
    lifetime = repo.lifetime
    return (
        format_ts(
            None if lifetime is None else lifetime.first_commit_ts, ctx, "%b %d, %Y"
        ),
        format_ts(
            None if lifetime is None else lifetime.last_commit_ts, ctx, "%b %d, %Y"
        ),
    )


def _project_language_cell(
    project: ProjectStatsProject, ctx: RenderContext
) -> RenderableType:
    from sase.stats.render.languages import language_cell_text, top_language

    code = project.code
    if code is None or code.code_lines is None or not code.code_lines:
        return Text(DASH, style=DIM)
    top = top_language(code.languages)
    if top is None:
        return Text(DASH, style=DIM)
    return language_cell_text(top[0], top[1], code.code_lines, ctx)


def _project_tree_cells(
    project: ProjectStatsProject, ctx: RenderContext, *, low: bool
) -> RepoTableRow:
    output = project.output
    code = project.code
    lifetime = project.lifetime
    tests = (
        DASH
        if code is None
        else maybe_int(None)
        if code.test_share is None and code.test_lines is None
        else f"{round(code.test_share * 100)}%"
        if code.test_share is not None
        else share_of(code.test_lines, code.code_lines)
    )
    return (
        _project_cell(project, ctx),
        "",
        commits_total(None if output is None else output.commits, ctx, low=low),
        agent_share_cell(output),
        maybe_int(None if code is None else code.code_lines),
        tests,
        _project_language_cell(project, ctx),
        maybe_int(None if code is None else code.doc_lines),
        format_ts(
            None if lifetime is None else lifetime.first_commit_ts, ctx, "%b %d, %Y"
        ),
        format_ts(
            None if lifetime is None else lifetime.last_commit_ts, ctx, "%b %d, %Y"
        ),
    )


def _collapsed_tree_row(
    project: ProjectStatsProject,
    repo: ProjectStatsRepo,
    ctx: RenderContext,
    *,
    low: bool,
) -> RepoTableRow:
    project_name = _project_cell(project, ctx)
    if repo.name != project.label:
        project_name.append(f" · {repo.name}", style=DIM)
    commits, agent, lines, tests, language, docs = _repo_snapshot_cells(
        repo, ctx, low=low
    )
    first, last = _repo_date_cells(repo, ctx)
    return (
        project_name,
        repo.kind,
        commits,
        agent,
        lines,
        tests,
        language,
        docs,
        first,
        last,
    )


def _tree_table(
    view: ProjectStatsView,
    ctx: RenderContext,
    rows: list[RepoTableRow],
    *,
    first_header: str,
) -> Table:
    # LANGUAGE sits right after TESTS and outlives the other detail columns.
    header_order = ["LANGUAGE", "DOC LINES", "FIRST COMMIT", "LAST COMMIT"]
    drop_order = ["DOC LINES", "FIRST COMMIT", "LAST COMMIT", "LANGUAGE"]
    details = header_order.copy()
    if not ctx.show_detail_columns:
        details = []
    headers = [
        first_header,
        "KIND",
        "COMMITS",
        "AGENT",
        "CODE LINES",
        "TESTS",
        *details,
    ]
    if not ctx.show_detail_columns:
        rows[:] = [row[:6] for row in rows]
    row_width = max(
        [
            cell_len(str(value.plain if isinstance(value, Text) else value))
            for row in rows
            for value in row[:1]
        ]
        + [cell_len(first_header)]
    )
    name_floor = min(row_width, 24)

    def required() -> int:
        fixed = 0
        for index, header in enumerate(headers[1:], start=1):
            values = [cell_len(header)]
            values.extend(
                cell_len(str(value.plain if isinstance(value, Text) else value))
                for row in rows
                if index < len(row)
                for value in (row[index],)
            )
            fixed += max(values) + 2
        return name_floor + 2 + fixed + max(0, len(headers) - 1)

    for header in tuple(drop_order):
        if header not in headers:
            continue
        if required() <= ctx.width:
            break
        index = headers.index(header)
        headers.pop(index)
        if header in details:
            details.remove(header)
        rows[:] = [row[:index] + row[index + 1 :] for row in rows]

    table = base_table(ctx=ctx, title=f"REPO · {range_heading(view)}")
    table.add_column(
        first_header,
        min_width=name_floor,
        style="bold",
        ratio=1,
        no_wrap=True,
        overflow="ellipsis",
    )
    for header in headers[1:]:
        table.add_column(
            header,
            justify="right" if header != "KIND" else "left",
            no_wrap=True,
        )
    return table


def render_repo_table(view: ProjectStatsView, ctx: RenderContext) -> RenderableType:
    """Render code repos (as a project tree for portfolios), records, and exclusions."""
    many = len(view.projects) > 1
    code_projects = [
        (
            project,
            sorted(
                (repo for repo in project.repos if repo.tier == "code"),
                key=repo_sort_key,
            ),
        )
        for project in sorted(view.projects, key=_project_sort_key)
        if any(repo.tier == "code" for repo in project.repos)
    ]
    sections: list[RenderableType] = []
    if many:
        row_data: list[RepoTableRow] = []
        row_styles: list[str | None] = []
        for project, repos in code_projects:
            unconfirmed = view.unconfirmed_repo_ids(project.key)
            if len(repos) == 1:
                repo = repos[0]
                low = repo.id in unconfirmed
                row_data.append(_collapsed_tree_row(project, repo, ctx, low=low))
                row_styles.append(
                    DIM
                    if repo.status != "ok"
                    or repo_commits_cell(repo, ctx, low=low) == "0"
                    else None
                )
                continue
            row_data.append(_project_tree_cells(project, ctx, low=bool(unconfirmed)))
            row_styles.append(None)
            for repo in repos:
                commits, agent, lines, tests, language, docs = _repo_snapshot_cells(
                    repo, ctx, low=repo.id in unconfirmed
                )
                first, last = _repo_date_cells(repo, ctx)
                row_data.append(
                    (
                        status_name(repo, indent=True),
                        repo.kind,
                        commits,
                        agent,
                        lines,
                        tests,
                        language,
                        docs,
                        first,
                        last,
                    )
                )
                row_styles.append(
                    DIM if repo.status != "ok" or commits in {"0", DASH} else None
                )
        tree = _tree_table(view, ctx, row_data, first_header="PROJECT → REPO")
        for row, style in zip(row_data, row_styles, strict=True):
            tree.add_row(*row, style=style)
        sections.append(tree)
    else:
        rows: list[RepoTableRow] = []
        styles: list[str | None] = []
        if code_projects:
            project, repos = code_projects[0]
            unconfirmed = view.unconfirmed_repo_ids(project.key)
            for repo in repos:
                commits, agent, lines, tests, language, docs = _repo_snapshot_cells(
                    repo, ctx, low=repo.id in unconfirmed
                )
                first, last = _repo_date_cells(repo, ctx)
                repo_row: RepoTableRow = (
                    status_name(repo),
                    repo.kind,
                    commits,
                    agent,
                    lines,
                    tests,
                    language,
                    docs,
                    first,
                    last,
                )
                rows.append(repo_row)
                styles.append(
                    DIM if repo.status != "ok" or commits in {"0", DASH} else None
                )
        code_table = _tree_table(view, ctx, rows, first_header="REPO")
        for row, style in zip(rows, styles, strict=True):
            code_table.add_row(*row, style=style)
        sections.append(code_table)

    records: list[tuple[ProjectStatsProject, ProjectStatsRepo]] = [
        (project, repo)
        for project in view.projects
        for repo in project.repos
        if repo.tier == "records"
    ]
    if records:
        sections.append(records_table(view, ctx, records, many=many))

    not_counted = _not_counted_line(view)
    if not_counted is not None:
        sections.append(not_counted)
    return Group(*sections)


def _not_counted_line(view: ProjectStatsView) -> Text | None:
    items = [
        f"{entry.name} ({not_counted_label(entry.reason)})"
        for project in view.projects
        for entry in project.not_counted
    ]
    return Text("Not counted: " + ", ".join(items), style=DIM) if items else None


__all__ = [
    "render_repo_table",
]
