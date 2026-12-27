"""Records (sidecar) repo table for the Projects repo view."""

from __future__ import annotations

from rich.cells import cell_len
from rich.table import Table
from rich.text import Text

from sase.stats.project.models import ProjectStatsProject, ProjectStatsRepo
from sase.stats.project.view import ProjectStatsView
from sase.stats.render._repos_shared import RepoTableRow, base_table, status_name
from sase.stats.render._text import format_ts, maybe_int
from sase.stats.render.context import RenderContext


def records_table(
    view: ProjectStatsView,
    ctx: RenderContext,
    repos: list[tuple[ProjectStatsProject, ProjectStatsRepo]],
    *,
    many: bool,
) -> Table:
    details = ["FIRST COMMIT", "LAST COMMIT"] if ctx.show_detail_columns else []
    headers = (["PROJECT"] if many else []) + ["REPO", "COMMITS", "FILES", *details]
    rows: list[RepoTableRow] = []
    for project, repo in sorted(
        repos,
        key=lambda item: (
            -(item[1].output.commits or 0) if item[1].output is not None else 0,
            item[0].label.casefold(),
            item[1].name.casefold(),
            item[1].id,
        ),
    ):
        lifetime = repo.lifetime
        snapshot = repo.snapshot
        commits = None if lifetime is None else lifetime.commits
        if commits is None and snapshot is not None:
            commits = snapshot.lifetime_commits
        row: RepoTableRow = tuple([project.label] if many else []) + (
            status_name(repo),
            maybe_int(commits),
            maybe_int(None if snapshot is None else snapshot.tracked_files),
            format_ts(
                (None if lifetime is None else lifetime.first_commit_ts)
                or (None if snapshot is None else snapshot.first_commit_ts),
                ctx,
                "%b %d, %Y",
            ),
            format_ts(
                (None if lifetime is None else lifetime.last_commit_ts)
                or (None if snapshot is None else snapshot.last_commit_ts),
                ctx,
                "%b %d, %Y",
            ),
        )
        rows.append(row)

    if not ctx.show_detail_columns:
        rows[:] = [row[:-2] for row in rows]

    name_index = 1 if many else 0
    name_floor = min(
        24,
        max(
            [cell_len("REPO")]
            + [
                cell_len(value.plain if isinstance(value, Text) else str(value))
                for row in rows
                for value in (row[name_index],)
            ],
        ),
    )

    def required() -> int:
        fixed = 0
        for index, header in enumerate(headers):
            if index == name_index:
                continue
            widths = [cell_len(header)]
            widths.extend(
                cell_len(str(value.plain if isinstance(value, Text) else value))
                for row in rows
                for value in (row[index],)
            )
            fixed += max(widths) + 2
        return name_floor + 2 + fixed + max(0, len(headers) - 1)

    for header in tuple(details):
        if required() <= ctx.width:
            break
        index = headers.index(header)
        headers.pop(index)
        details.remove(header)
        rows[:] = [row[:index] + row[index + 1 :] for row in rows]

    table = base_table(ctx=ctx, title="RECORDS · sidecars, never totaled")
    for index, header in enumerate(headers):
        if index == name_index:
            table.add_column(
                header,
                min_width=name_floor,
                style="bold",
                ratio=1,
                no_wrap=True,
                overflow="ellipsis",
            )
        else:
            table.add_column(
                header,
                justify="left" if header == "PROJECT" else "right",
                no_wrap=True,
            )
    for row in rows:
        table.add_row(*row)
    return table


__all__ = [
    "records_table",
]
