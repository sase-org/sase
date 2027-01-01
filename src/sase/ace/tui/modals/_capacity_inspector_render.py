"""Pure Rich renderers for the capacity inspector modal."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from rich.cells import cell_len
from rich.console import Console
from rich.style import Style
from rich.text import Text

from sase.core.runner_slots import (
    CAPACITY_REPORT_STALE_AFTER_SECONDS,
    capacity_gauge_cells,
    format_capacity_duration,
)
from sase.llm_provider.model_label import middle_truncate, recorded_model_value_text
from sase.ace.tui.widgets._usage_indicator_palette import (
    usage_percent_color,
    usage_rejected_style,
)

from ._capacity_inspector_columns import CapacityColumnPlan


def format_capacity_number(value: float) -> str:
    """Format a capacity value without unnecessary decimal places."""
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:g}"


def empty_charged_message(view: Any) -> str:
    """Return the Using-capacity empty state without treating unknown as free."""
    if view.admission_blocked:
        return "No known charged claims — free capacity is unknown"
    return f"Nothing holds capacity — all {format_capacity_number(view.limit)} units are free"


def render_headline(
    view: Any | None, *, now: float, dark: bool, width: int | None = None
) -> Text:
    """Render the occupied/free headline and live freshness label."""
    if view is None:
        return Text("Waiting for the first authoritative report…", style="yellow")

    occupied = float(view.occupied)
    limit = float(view.limit)
    free = limit - occupied
    text = Text(
        f"{format_capacity_number(occupied)} / {format_capacity_number(limit)} units in use",
        style="bold",
    )
    if view.admission_blocked:
        free_text = "? free"
        free_style = usage_rejected_style(dark=dark)
    elif occupied > limit:
        free_text = f"{format_capacity_number(occupied - limit)} over"
        free_style = usage_rejected_style(dark=dark)
    else:
        free_text = f"{format_capacity_number(max(0.0, free))} free"
        free_percent = 0.0 if limit <= 0 else max(0.0, free / limit * 100.0)
        free_style = f"bold {usage_percent_color(free_percent, dark=dark)}"

    if not view.scan_current:
        freshness = "⟳ records changed · rescanning"
        freshness_style = "yellow"
    else:
        age = max(0, int(now - float(view.computed_at)))
        stale = age >= CAPACITY_REPORT_STALE_AFTER_SECONDS
        freshness = f"{'⟳ ' if stale else ''}updated {age}s ago"
        freshness_style = "yellow" if stale else "dim"

    summary_width = cell_len(text.plain) + cell_len(free_text) + cell_len(freshness) + 6
    separator = "\n" if width is not None and summary_width > width else "   "
    text.append(f"{separator}{free_text}", style=free_style)
    text.append(f"   {freshness}", style=freshness_style)
    return text


def render_gauge(
    view: Any | None,
    *,
    width: int,
    highlighted_owner: int | None,
    dark: bool,
    accent: str,
) -> Text:
    """Render gauge geometry from the core view without deriving capacity."""
    width = max(1, int(width))
    if view is None:
        return Text("░" * width, style="dim")
    cells = capacity_gauge_cells(view, width)
    if not cells:
        return Text("░" * width, style="dim")

    free_percent = 0.0 if view.limit <= 0 else max(0.0, view.free / view.limit * 100.0)
    fill_color = usage_percent_color(free_percent, dark=dark)

    def style_key(cell: Any) -> str:
        if cell.kind == "used":
            if highlighted_owner is not None and cell.owner == highlighted_owner:
                return f"bold {accent}"
            if view.admission_blocked:
                return usage_rejected_style(dark=dark)
            return f"bold {fill_color}"
        if cell.kind == "over":
            return usage_rejected_style(dark=dark)
        if cell.kind == "unknown":
            return usage_rejected_style(dark=dark)
        if cell.kind == "limit":
            return usage_rejected_style(dark=dark)
        return "dim"

    result = Text()
    run_style: str | None = None
    run_chars: list[str] = []
    for cell in cells:
        current_style = style_key(cell)
        if run_style is not None and current_style != run_style:
            result.append("".join(run_chars), style=run_style)
            run_chars.clear()
        run_style = current_style
        run_chars.append(cell.char)
    if run_chars:
        result.append("".join(run_chars), style=run_style or "dim")
    return result


def render_verdict(view: Any | None) -> Text:
    """Render the tone glyph, verdict title, and optional explanation."""
    if view is None or view.verdict is None:
        return Text("? Waiting for the first authoritative report…", style="yellow")
    verdict = view.verdict
    glyph, style = {
        "ok": ("✓", "bold green"),
        "tight": ("◔", "bold yellow"),
        "full": ("■", "bold #FF9D57"),
        "over": ("▲", "bold red"),
        "blocked": ("!", "bold red"),
        "unknown": ("?", "bold yellow"),
    }.get(verdict.tone, ("?", "bold yellow"))
    text = Text(f"{glyph} {verdict.title}", style=style)
    if verdict.detail:
        text.append(f"\n  {verdict.detail}", style="dim")
    return text


def render_facts(view: Any | None, *, width: int | None = None) -> Text:
    """Render limit provenance and running/charged facts."""
    if view is None:
        return Text(
            "The inspector never estimates capacity from visible rows.", style="dim"
        )
    info = view.limit_info
    parts = [f"limit {format_capacity_number(view.limit)}"]
    if info is not None and info.override_source is not None:
        age = max(0.0, float(info.override_age_seconds or 0.0))
        duration = _override_age(age)
        warning = " ⚠" if info.override_long_lived else ""
        config = (
            f" (config {format_capacity_number(info.configured)})"
            if info.configured is not None
            else ""
        )
        parts.append(f"{info.override_source} override for {duration}{warning}{config}")
    elif info is not None and info.configured is not None:
        parts.append(f"from config {format_capacity_number(info.configured)}")
    provenance = " · ".join(parts)
    if view.running_nodes is None:
        return Text(provenance, style="dim")
    at_zero = len(view.zero_weight) + len(view.riders)
    monitoring = (
        f"{view.monitoring_nodes} monitoring · " if view.monitoring_nodes else ""
    )
    running = (
        f"{view.running_nodes} running · {monitoring}"
        f"{len(view.charged)} charged · {at_zero} at 0"
    )
    combined = cell_len(provenance) + 5 + cell_len(running)
    if width is not None and combined > width:
        return Text(f"{provenance}\n{running}", style="dim")
    gap = (
        5 if width is None else max(5, width - cell_len(provenance) - cell_len(running))
    )
    return Text(f"{provenance}{' ' * gap}{running}", style="dim")


def render_section_header(label: str, summary: str | Text, *, width: int) -> Text:
    """Render a section title, rule, and right-aligned count summary."""
    title = label.upper()
    if isinstance(summary, str):
        summary = Text(summary, style="dim")
    gap = max(1, width - cell_len(title) - summary.cell_len - 2)
    text = Text(title, style="bold #87D7FF")
    text.append(" " + "─" * gap + " ", style="dim")
    text.append_text(summary)
    return text


def render_capacity_row(
    *,
    plan: CapacityColumnPlan,
    mark: str,
    name: str,
    model_role: Text,
    note: str = "",
    age: str = "",
    mark_style: str = "bold",
    name_style: str = "bold",
    note_style: str = "dim",
) -> Text:
    """Render one row, bounding each segment while preserving its style."""
    text = Text()
    mark_text = _fit_text(Text(mark, style=mark_style), plan.mark_width)
    text.append_text(mark_text)
    text.append(" " * max(0, plan.mark_width - cell_len(mark_text.plain)))
    text.append(" ")
    name_text = middle_truncate(name, plan.name_width)
    text.append(
        name_text + " " * max(0, plan.name_width - cell_len(name_text)),
        style=name_style,
    )
    text.append("  ")
    text.append_text(_fit_text(model_role, plan.model_width))
    text.append(" " * max(0, plan.model_width - cell_len(model_role.plain)))
    text.append("  ")
    note_text = _truncate_with_ellipsis(note, plan.note_width)
    text.append(
        note_text + " " * max(0, plan.note_width - cell_len(note_text)),
        style=note_style,
    )
    if plan.age_width:
        text.append(" ")
        bounded_age = _truncate_with_ellipsis(age, plan.age_width)
        text.append(_pad_cells_left(bounded_age, plan.age_width), style="dim")
    return text


def render_footer() -> Text:
    """Render the keyboard footer with key names called out."""
    text = Text()
    parts = (
        ("j/k", " move · "),
        ("Enter", " jump / expand · "),
        ("h/l", " fold · "),
        ("y", " copy JSON · "),
        ("Esc", " close"),
    )
    for key, suffix in parts:
        text.append(key, style="bold")
        text.append(suffix, style="dim")
    return text


def render_detail(
    *,
    view: Any | None,
    target_kind: str | None,
    row: Any | None,
    group: Any | None,
    snapshot: Any | None = None,
) -> Text:
    """Render the three-line detail strip for a highlighted row."""
    if view is None or row is None and group is None:
        return Text(
            "Choose a row to see why it uses or waits for capacity.\n"
            "The report is authoritative; this panel does no I/O.\n",
            style="dim",
        )
    first: str | Text
    if target_kind in {"holder", "zero"} and row is not None:
        project = _project_label(
            str(getattr(row, "project_key", "") or ""), snapshot=snapshot
        )
        role = getattr(row, "role", None)
        first = _detail_first(
            (row.name, role or row.kind, project),
            getattr(row, "model", None),
            role=role,
        )
        weight = format_capacity_number(row.charged_weight)
        source = {
            "default": "default weight",
            "inherited": "weight inherited from its starter",
            "explicit": "explicit weight",
            "explicit_zero": "explicit zero weight — never charges",
            "invalid": "invalid weight",
        }.get(row.weight_source, row.weight_source.replace("_", " "))
        since = _absolute_since(row.since)
        running = format_capacity_duration(row.running_seconds)
        second = f"charges {weight} {'unit' if row.charged_weight == 1 else 'units'} ({source}) · running {running}"
        if since:
            second += f", since {since}"
        if role:
            second += " · no model — this turn runs a command"
        third = (
            "shared with " + ", ".join(row.rider_names)
            if row.rider_names
            else "claim held alone"
        )
        rider_models = _rider_model_labels(view, row.artifact_dir)
        if rider_models:
            third += " · rider models: " + ", ".join(rider_models)
        if row.authored_budget is not None:
            third += f" · launched with %queue(capacity={row.authored_budget})"
        third += " · Enter jumps to this agent"
        return _three_lines(first, second, third)
    if target_kind == "rider" and row is not None:
        project = _project_label(
            str(getattr(row, "project_key", "") or ""), snapshot=snapshot
        )
        role = getattr(row, "role", None)
        first = _detail_first(
            (row.name, "rider", role or "", project),
            getattr(row, "model", None),
            role=role,
        )
        second = f"rides the claim charged through {row.holder_name}"
        third = (
            "no model — this turn runs a command · " if role else ""
        ) + "Serial session members share one claim · Enter jumps to this agent"
        return _three_lines(first, second, third)
    if target_kind == "queued" and row is not None:
        project = _project_label(
            str(getattr(row, "project_key", "") or ""), snapshot=snapshot
        )
        role = getattr(row, "role", None)
        first = _detail_first(
            (row.name, role or row.kind, project),
            getattr(row, "model", None),
            role=role,
            planned=True,
        )
        waiting = format_capacity_duration(row.waiting_seconds)
        second = (
            f"queue #{row.queue_position} · requests "
            f"{format_capacity_number(row.requested_weight)} · waiting {waiting}"
        )
        blockers = "; ".join(row.blockers) if row.blockers else row.blocker
        third = blockers
        if role:
            third += " · no model — this turn runs a command"
        elif getattr(row, "model", None) is not None:
            third += "; selection may change before admission"
        else:
            third += " · model unknown; selection may change before admission"
        return _three_lines(first, second, f"{third} · Enter jumps to this agent")
    if group is not None:
        first = str(getattr(group, "reason_label", "Capacity group"))
        second = str(getattr(group, "explanation", ""))
        if target_kind == "member" and row is not None:
            role = getattr(row, "role", None)
            first = _detail_first(
                (
                    str(getattr(group, "reason_label", "Member")),
                    row.name,
                    role or "",
                ),
                getattr(row, "model", None),
                role=role,
            )
            third = (
                "no model — this turn runs a command · " if role else ""
            ) + "Enter jumps to this agent"
        elif group.reason_code in {"not_live", "done", "not_agent_record"}:
            third = "Enter or l expands · h folds this group"
        else:
            third = "Enter or l expands · h folds this group"
        return _three_lines(first, second, third)
    return Text("This row has no additional detail.", style="dim")


def _three_lines(first: str | Text, second: str, third: str) -> Text:
    text = Text()
    if isinstance(first, Text):
        text.append_text(first)
    else:
        text.append(first, style="bold")
    text.append("\n" + second, style="dim")
    text.append("\n" + third, style="dim")
    return text


def _detail_first(
    parts: tuple[str, ...],
    model: Any | None,
    *,
    role: str | None = None,
    planned: bool = False,
) -> Text:
    """Build a detail heading from the row's recorded model or role facts."""
    heading_parts: list[str] = []
    role_added = False
    for part in parts:
        if not part:
            continue
        if role and part == role:
            if role_added:
                continue
            role_added = True
        heading_parts.append(part)
    if role and not role_added:
        heading_parts.insert(1, role)
    text = Text(" · ".join(heading_parts), style="bold")
    if role:
        return text
    detail: Text | None
    if model is None:
        detail = Text("model unknown", style="dim")
    else:
        detail = recorded_model_value_text(
            getattr(model, "model", None),
            getattr(model, "provider", None),
            getattr(model, "effort", None),
            getattr(model, "alias", None),
            getattr(model, "advisory_severity", None),
        )
        if detail is None:
            detail = Text("model unknown", style="dim")
        elif planned:
            planned_detail = Text("planned ", style="dim")
            planned_detail.append_text(detail)
            detail = planned_detail
    text.append(" · ")
    text.append_text(detail)
    return text


def _rider_model_labels(view: Any, holder_artifact_dir: str) -> list[str]:
    labels: list[str] = []
    for rider in getattr(view, "riders", ()):
        if getattr(rider, "holder_artifact_dir", "") != holder_artifact_dir:
            continue
        role = getattr(rider, "role", None)
        model = getattr(rider, "model", None)
        if role:
            label = role
        elif model is None:
            label = "model unknown"
        else:
            value = recorded_model_value_text(
                getattr(model, "model", None),
                getattr(model, "provider", None),
                getattr(model, "effort", None),
                getattr(model, "alias", None),
                getattr(model, "advisory_severity", None),
            )
            label = "model unknown" if value is None else value.plain
        labels.append(f"{rider.name} ({label})")
    return labels


def _project_label(project_key: str, snapshot: Any | None = None) -> str:
    if not project_key:
        return ""
    from sase.project_display_names import (
        project_display_name_for,
        project_display_snapshot_is_warm,
    )

    if snapshot is None and not project_display_snapshot_is_warm():
        return project_key
    return project_display_name_for(project_key, snapshot=snapshot)


def _absolute_since(stamp: object) -> str | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    raw = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _override_age(seconds: float) -> str:
    days = int(seconds // 86400)
    if days:
        return f"{days}d"
    return format_capacity_duration(seconds)


def _fit_text(value: Text, width: int) -> Text:
    """Fit a Rich segment to *width* cells without flattening its spans."""
    if width <= 0:
        return Text()
    if cell_len(value.plain) <= width:
        return value.copy()
    console = Console()
    if width == 1:
        style = value.get_style_at_offset(console, 0)
        return Text("…", style=style)

    result = Text()
    used = 0
    last_style: Style = value.get_style_at_offset(console, 0)
    for index, char in enumerate(value.plain):
        char_width = cell_len(char)
        if used + char_width > width - 1:
            break
        last_style = value.get_style_at_offset(console, index)
        result.append(char, style=last_style)
        used += char_width
    result.append("…", style=last_style)
    return result


def _take_cells(value: str, width: int) -> str:
    if width <= 0:
        return ""
    result = ""
    for char in value:
        if cell_len(result) + cell_len(char) > width:
            break
        result += char
    return result


def _truncate_with_ellipsis(value: str, width: int) -> str:
    if width <= 0:
        return ""
    if cell_len(value) <= width:
        return value
    if width == 1:
        return "…"
    return _take_cells(value, width - 1) + "…"


def _pad_cells_left(value: str, width: int) -> str:
    return " " * max(0, width - cell_len(value)) + value


__all__ = [
    "empty_charged_message",
    "format_capacity_number",
    "middle_truncate",
    "render_capacity_row",
    "render_detail",
    "render_facts",
    "render_footer",
    "render_gauge",
    "render_headline",
    "render_section_header",
    "render_verdict",
]
