"""Shared ordering, cells, and table shell for the Projects repo views."""

from __future__ import annotations

from rich import box
from rich.console import RenderableType
from rich.table import Table
from rich.text import Text

from sase.stats.project.models import ProjectStatsRepo
from sase.stats.render._text import DIM
from sase.stats.render.context import RenderContext

type RepoTableRow = tuple[RenderableType, ...]


def repo_sort_key(repo: ProjectStatsRepo) -> tuple[int, bool, str, str]:
    commits = (
        repo.output.commits
        if repo.status in {"ok", "partial"}
        and repo.output is not None
        and repo.output.commits is not None
        else 0
    )
    return (-commits, repo.kind != "primary", repo.name.casefold(), repo.id)


def base_table(*, ctx: RenderContext, title: str) -> Table:
    table = Table(
        box=box.SIMPLE if ctx.unicode else box.ASCII,
        expand=True,
        pad_edge=False,
        show_edge=False,
        title=Text(title, style="bold"),
        title_justify="left",
    )
    return table


def status_name(repo: ProjectStatsRepo, *, indent: bool = False) -> Text:
    name = Text(("    " if indent else "") + repo.name)
    if repo.status != "ok":
        reason = repo.issue.message if repo.issue is not None else repo.status
        name.append(f"  {reason}", style=DIM)
    return name


__all__ = [
    "RepoTableRow",
    "base_table",
    "repo_sort_key",
    "status_name",
]
