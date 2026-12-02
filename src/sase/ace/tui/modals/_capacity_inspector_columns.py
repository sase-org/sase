"""Data-driven column planning and model/role cells for the capacity inspector."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from rich.cells import cell_len
from rich.text import Text

from sase.llm_provider.model_label import compact_model_token

_WIDE_BREAKPOINT = 96
_COLUMN_GAP = 5
_AGE_WIDTH = 8
_NOTE_FLOOR = 16


@dataclass(frozen=True, slots=True)
class CapacityColumnPlan:
    """Widths shared by every row in one inspector render pass."""

    width: int
    mark_width: int
    name_width: int
    model_width: int
    note_width: int
    age_width: int
    show_effort: bool


def build_capacity_column_plan(view: Any, width: int) -> CapacityColumnPlan:
    """Plan aligned columns from every visible and folded agent row."""
    width = max(20, int(width))
    wide = width >= _WIDE_BREAKPOINT
    rows = tuple(_all_rows(view))
    mark_width = max((cell_len(mark) for mark, *_ in rows), default=1)
    name_cells = max((cell_len(name) for _, name, *_ in rows), default=14)
    model_cells = max(
        (
            _model_role_width(model, role, show_effort=wide)
            for _, _, model, role, _ in rows
        ),
        default=10,
    )
    has_ages = any(has_age for *_, has_age in rows)
    age_width = _AGE_WIDTH if has_ages else 0

    # The mark and age stay content-fit/fixed. If the row is tight, the name
    # gives up width first, followed by Model/Role; the note keeps its floor
    # whenever the remaining space can support it.
    fixed = mark_width + _COLUMN_GAP + (1 if age_width else 0) + age_width
    available = max(0, width - fixed)
    name_min = 14 if wide else 12
    model_min = 10
    name_cap = 34 if wide else 24
    model_cap = 34 if wide else 24
    name_width = min(name_cap, max(name_min, name_cells))
    model_width = min(model_cap, max(model_min, model_cells))

    target = name_width + model_width + _NOTE_FLOOR
    shortage = max(0, target - available)
    name_reduction = min(shortage, max(0, name_width - name_min))
    name_width -= name_reduction
    shortage -= name_reduction
    model_reduction = min(shortage, max(0, model_width - model_min))
    model_width -= model_reduction
    shortage -= model_reduction

    if shortage:
        # At unusually small terminal sizes preserve both identity columns,
        # then give the note whatever cells remain. The normal 80-column
        # layout still has room for the 16-cell note floor.
        extra_name_reduction = min(shortage, name_width)
        name_width -= extra_name_reduction
        shortage -= extra_name_reduction
        extra_model_reduction = min(shortage, model_width)
        model_width -= extra_model_reduction

    note_width = max(0, available - name_width - model_width)
    return CapacityColumnPlan(
        width=width,
        mark_width=mark_width,
        name_width=name_width,
        model_width=model_width,
        note_width=note_width,
        age_width=age_width,
        show_effort=wide,
    )


def model_role_cell(
    model: Any | None,
    role: str | None,
    *,
    plan: CapacityColumnPlan,
    dark: bool,
    queued: bool = False,
) -> Text:
    """Render a model token, a non-LLM role, or the explicit unknown marker."""
    if role:
        return Text(role, style="cyan")
    if model is None:
        return Text("—", style="dim")

    effort = getattr(model, "effort", None) if plan.show_effort else None
    suffix_cells = cell_len(f"@{effort}") if isinstance(effort, str) and effort else 0
    if getattr(model, "advisory_severity", None) == "warning":
        suffix_cells += 2  # space and the one-cell warning marker
    slug_cells = max(1, plan.model_width - suffix_cells)
    return compact_model_token(
        model,
        show_effort=plan.show_effort,
        max_cells=slug_cells,
        planned=queued or bool(getattr(model, "planned", False)),
        dark=dark,
    )


def _model_role_width(
    model: Any | None,
    role: str | None,
    *,
    show_effort: bool,
) -> int:
    if role:
        return cell_len(role)
    if model is None:
        return 1
    slug = getattr(model, "slug", None)
    if not isinstance(slug, str) or not slug:
        raw_model = getattr(model, "model", None)
        slug = raw_model if isinstance(raw_model, str) else "—"
    width = cell_len(slug)
    effort = getattr(model, "effort", None)
    if show_effort and isinstance(effort, str) and effort:
        width += cell_len(f"@{effort}")
    if getattr(model, "advisory_severity", None) == "warning":
        width += 2
    return width


def _all_rows(
    view: Any,
) -> Iterator[tuple[str, str, Any | None, str | None, bool]]:
    """Yield mark/name/model/role/age facts, including folded members."""
    for group in getattr(view, "attention_groups", ()):
        yield from _group_rows(group, mark="▱?", include_group=False)

    for row in getattr(view, "charged", ()):
        yield f"▰{_number(row.charged_weight)}", row.name, row.model, row.role, True

    for row in getattr(view, "queued", ()):
        yield f"#{row.queue_position}", row.name, row.model, row.role, True

    for row in getattr(view, "zero_weight", ()):
        yield "▰0", row.name, row.model, row.role, True

    for row in getattr(view, "riders", ()):
        yield "⇢", row.name, row.model, row.role, True

    for group in (
        *getattr(view, "waiting_groups", ()),
        *getattr(view, "inactive_groups", ()),
    ):
        yield from _group_rows(group, mark="▸", include_group=True)


def _group_rows(
    group: Any, *, mark: str, include_group: bool
) -> Iterator[tuple[str, str, Any | None, str | None, bool]]:
    if include_group:
        yield mark, f"{group.count} {group.reason_label}", None, None, False
    models = getattr(group, "member_models", ())
    roles = getattr(group, "member_roles", ())
    for index, name in enumerate(group.members):
        model = models[index] if index < len(models) else None
        role = roles[index] if index < len(roles) else None
        yield "↳" if include_group else "▱?", name, model, role, False


def _number(value: float) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:g}"


__all__ = [
    "CapacityColumnPlan",
    "build_capacity_column_plan",
    "model_role_cell",
]
