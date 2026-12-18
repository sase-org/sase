"""Rich rendering for the plan inventory."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sase.main.plan_inventory_models import (
    DEFAULT_HISTORY_LIMIT,
    ApprovedPlan,
    PlanInventory,
    ProposedPlan,
    RejectedPlan,
    selected_statuses,
    tier_counts,
)

_ApprovedCandidateLimit = Callable[[int], int | None]
_AgentProject = Callable[[str, str], str]


def render_plan_inventory(
    inventory: PlanInventory,
    *,
    console: Any | None,
    approved_candidate_limit: _ApprovedCandidateLimit,
    agent_project: _AgentProject,
) -> None:
    """Render the inventory as a compact Rich dashboard."""
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    rich_console = console or Console()
    selected = selected_statuses(inventory)

    summary = Table.grid(expand=True)
    summary.add_column(justify="center")
    summary.add_column(justify="center")
    summary.add_column(justify="center")
    summary.add_column(justify="center")
    summary.add_row(
        _summary_cell(
            "Proposed",
            len(inventory.proposed),
            "yellow",
            dimmed="proposed" not in selected,
        ),
        _summary_cell(
            "Approved shown",
            len(inventory.approved),
            "green",
            dimmed="approved" not in selected,
        ),
        _summary_cell(
            "Rejected shown",
            len(inventory.rejected),
            "red",
            dimmed="rejected" not in selected,
        ),
        _summary_cell("Archived total", inventory.total_archived_proposals, "cyan"),
    )
    rich_console.print(
        Panel(summary, title="Plan Pipeline", border_style="cyan", box=box.ROUNDED)
    )
    filters = _filters_line(inventory)
    if filters is not None:
        rich_console.print(filters)

    if "proposed" in selected:
        rich_console.print(
            _section_panel(
                f"Proposed ({len(inventory.proposed)})",
                _proposed_table(inventory.proposed, agent_project=agent_project),
                empty="No pending plan proposals.",
                border_style="yellow",
                note=_proposed_hint(inventory.proposed),
            )
        )
    if "approved" in selected:
        truncation_note = None
        if inventory.approved_scan_truncated:
            candidate_limit = approved_candidate_limit(inventory.limit)
            truncation_note = (
                f"Scanned the newest {candidate_limit} agent artifacts; "
                "older approvals may exist."
            )
        rich_console.print(
            _section_panel(
                f"Approved ({len(inventory.approved)})",
                _approved_table(inventory.approved, agent_project=agent_project),
                empty="No approved plans found.",
                border_style="green",
                note=truncation_note,
            )
        )
    if "rejected" in selected:
        rich_console.print(
            _section_panel(
                f"Rejected ({len(inventory.rejected)})",
                _rejected_table(inventory.rejected),
                empty="No inferred rejected plans.",
                border_style="red",
                note=inventory.rejected[0].note if inventory.rejected else None,
            )
        )


def _summary_cell(label: str, value: int, style: str, *, dimmed: bool = False) -> Any:
    from rich.text import Text

    text = Text()
    text.append(str(value), style=f"bold {style}")
    text.append(f"\n{label}", style="dim")
    if dimmed:
        text.stylize("dim")
    return text


def _section_panel(
    title: str,
    table: Any | None,
    *,
    empty: str,
    border_style: str,
    note: str | None = None,
) -> Any:
    from rich import box
    from rich.console import Group
    from rich.panel import Panel
    from rich.text import Text

    content = table if table is not None else Text(empty, style="dim")
    if note:
        content = Group(content, Text(note, style="dim"))
    return Panel(content, title=title, border_style=border_style, box=box.ROUNDED)


def _filters_line(inventory: PlanInventory) -> Any | None:
    if (
        not inventory.status_filter
        and not inventory.tier_filter
        and inventory.limit == DEFAULT_HISTORY_LIMIT
    ):
        return None

    from rich.text import Text

    line = Text("Filters: ", style="dim")
    separator_needed = False
    if inventory.status_filter:
        line.append("status=", style="dim")
        line.append(",".join(inventory.status_filter))
        separator_needed = True
    if inventory.tier_filter:
        if separator_needed:
            line.append(" · ", style="dim")
        counts = tier_counts(inventory)
        line.append("tier=", style="dim")
        for index, tier in enumerate(inventory.tier_filter):
            if index:
                line.append(",")
            line.append(tier, style=_tier_style(tier))
            line.append(f": {counts[tier]}")
        separator_needed = True
    if inventory.limit != DEFAULT_HISTORY_LIMIT:
        if separator_needed:
            line.append(" · ", style="dim")
        line.append("limit=", style="dim")
        line.append(str(inventory.limit))
    return line


def _proposed_hint(rows: tuple[ProposedPlan, ...]) -> str | None:
    if not rows:
        return None
    display = _proposed_display_names(rows)
    name = display.get(rows[0].plan_path, rows[0].name)
    return (
        f"approve: sase plan approve {name}  ·  "
        f"reject: sase plan reject {name}  ·  TAB completes names"
    )


def _proposed_display_names(rows: tuple[ProposedPlan, ...]) -> dict[str, str]:
    from sase.plan_names import plan_display_names

    paths = [row.plan_path for row in rows]
    return plan_display_names(paths)


def _decision_count_cell(plan_path: str) -> Any:
    """Return the narrow ``◉`` count cell for one plan path, fail-open."""
    from rich.text import Text

    try:
        from sase.sdd.frontmatter import parse_frontmatter

        content = open(plan_path, encoding="utf-8").read(65536)
    except (OSError, UnicodeError):
        return Text("")
    try:
        frontmatter, _body, had = parse_frontmatter(content)
    except Exception:
        return Text("")
    if not had:
        return Text("")
    decisions = frontmatter.get("decisions")
    if not isinstance(decisions, dict) or not decisions:
        return Text("")
    return Text(str(len(decisions)), style="dim")


def _proposed_table(
    rows: tuple[ProposedPlan, ...], *, agent_project: _AgentProject
) -> Any | None:
    if not rows:
        return None
    display = _proposed_display_names(rows)
    counts = [_decision_count_cell(row.plan_path) for row in rows]
    show_decisions = any(cell.plain.strip() for cell in counts)
    table = _base_table()
    table.add_column("Name", overflow="fold")
    table.add_column("Age", no_wrap=True)
    table.add_column("Agent/Project")
    table.add_column("Model")
    table.add_column("Tier", no_wrap=True)
    if show_decisions:
        table.add_column("◉", no_wrap=True)
    table.add_column("Plan", ratio=2, overflow="fold")
    for row, count in zip(rows, counts, strict=True):
        cells: list[Any] = [
            _name_cell(display.get(row.plan_path, row.name), row.id_prefix),
            row.age,
            agent_project(row.agent, row.project),
            row.provider_model,
            _tier_text(row.tier),
        ]
        if show_decisions:
            cells.append(count)
        cells.append(_plan_cell(row.title, row.plan_path))
        table.add_row(*cells)
    return table


def _name_cell(name: str, id_prefix: str) -> Any:
    from rich.text import Text

    cell = Text()
    cell.append(name or "-", style="bold cyan")
    cell.append("\n")
    cell.append(id_prefix, style="dim")
    return cell


def _approved_table(
    rows: tuple[ApprovedPlan, ...], *, agent_project: _AgentProject
) -> Any | None:
    if not rows:
        return None
    counts = [_decision_count_cell(row.plan_path) for row in rows]
    show_decisions = any(cell.plain.strip() for cell in counts)
    table = _base_table()
    table.add_column("Approved", no_wrap=True)
    table.add_column("Action", no_wrap=True, style="green")
    table.add_column("Agent/Project")
    table.add_column("Tier", no_wrap=True)
    if show_decisions:
        table.add_column("◉", no_wrap=True)
    table.add_column("Plan", ratio=2, overflow="fold")
    for row, count in zip(rows, counts, strict=True):
        cells: list[Any] = [
            row.age,
            row.action,
            agent_project(row.agent, row.project),
            _tier_text(row.tier),
        ]
        if show_decisions:
            cells.append(count)
        cells.append(_plan_cell(row.title, row.plan_path))
        table.add_row(*cells)
    return table


def _rejected_table(rows: tuple[RejectedPlan, ...]) -> Any | None:
    if not rows:
        return None
    counts = [_decision_count_cell(row.plan_path) for row in rows]
    show_decisions = any(cell.plain.strip() for cell in counts)
    table = _base_table()
    table.add_column("Archived", no_wrap=True)
    table.add_column("Tier", no_wrap=True)
    if show_decisions:
        table.add_column("◉", no_wrap=True)
    table.add_column("Plan", ratio=2, overflow="fold")
    for row, count in zip(rows, counts, strict=True):
        cells: list[Any] = [row.age, _tier_text(row.tier)]
        if show_decisions:
            cells.append(count)
        cells.append(_plan_cell(row.title, row.plan_path))
        table.add_row(*cells)
    return table


def _base_table() -> Any:
    from rich import box
    from rich.table import Table

    return Table(box=box.SIMPLE, expand=True, show_edge=False)


def _tier_style(tier: str) -> str:
    from sase import plan_style

    return plan_style.KIND_STYLES.get(tier, "dim")


def _tier_text(tier: str) -> Any:
    from rich.text import Text

    return Text(tier, style=_tier_style(tier))


def _plan_cell(title: str | None, plan_path: str) -> Any:
    from rich.text import Text

    cell = Text()
    if title is None:
        cell.append("title unavailable", style="dim italic")
    else:
        cell.append(title, style="bold")
    cell.append("\n")
    cell.append(plan_path, style="dim")
    return cell
