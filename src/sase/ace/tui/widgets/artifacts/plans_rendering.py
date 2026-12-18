"""Pure Rich renderable builders for the document-only Plans pane."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from rich.text import Text

from sase.ace.tui._artifact_tab_model import PaneEmptyState, PanePresentation
from sase.bead_status_presentation import bead_status_presentation
from sase.core.time import parse_local
from sase.plan_search.model import PlanSearchMatch
from sase.plan_tier_presentation import (
    normalize_plan_tier_value,
    plan_tier_presentation,
)
from sase.sdd.plan_summary import decode_plan_counts

from ...keymaps import KeymapRegistry, key_display_name
from .plans_data import ActivePlanDocument, PlanProposal, PlansSnapshot, ProjectArchive
from .provider_documents import (
    provider_document_field_value,
    provider_document_field_values,
)
from .shell import (
    ArtifactsPaneState,
    build_footer_hints,
    build_shell_scope,
    build_state_badge,
)
from .types import ARTIFACTS_ACCENTS


def build_plans_scope(
    registry: KeymapRegistry,
    *,
    project_scope: str | None,
    project_display_name: str | None,
    provider_label: str = "Plans",
    accent: str = ARTIFACTS_ACCENTS["plans"],
) -> Text:
    return build_shell_scope(
        label=provider_label,
        accent=accent,
        scope_label=project_display_name or project_scope or "All projects",
        change_hint=f"{key_display_name(registry.app.pick_artifacts_project)} change",
    )


def build_plans_status(
    snapshot: PlansSnapshot | None,
    *,
    loading: bool,
    load_error: str | None,
    matched_counts: Mapping[str, int] | None = None,
    archive_total: int | None = None,
    archive_coverage_label: str | None = None,
    accent: str = ARTIFACTS_ACCENTS["plans"],
) -> Text:
    text = Text()
    if loading and snapshot is None:
        text.append("Loading…", style="bold #FFD700")
    elif load_error and snapshot is None:
        text.append(load_error, style="bold #FF5F5F")
    elif snapshot is None:
        text.append("Plans have not loaded yet", style="dim")
    else:
        if loading or load_error:
            # A refresh is running or failed, but cached rows from this
            # scope remain: preserve them and overlay a stale badge instead
            # of blanking the counts.
            text.append_text(
                build_state_badge(
                    ArtifactsPaneState.STALE,
                    error_message=load_error if not loading else None,
                )
            )
            text.append("  ·  ", style="dim")
        if snapshot.project is None:
            text.append(f"{len(snapshot.projects)} projects", style="bold white")
            text.append("  ·  ", style="dim")
        if snapshot.provider_kind != "plan":
            text.append(
                _matched_count_label(
                    matched_counts,
                    "archive",
                    len(snapshot.archive) if archive_total is None else archive_total,
                    f"{snapshot.provider_item_noun.lower()} docs",
                ),
                style=accent,
            )
            if snapshot.archive_truncated:
                text.append(" (newest shown)", style="dim")
            if snapshot.errors:
                _append_snapshot_errors(text, snapshot)
            return text
        text.append(
            _matched_count_label(
                matched_counts, "proposal", len(snapshot.proposals), "proposals"
            ),
            style="#FFD700",
        )
        text.append("  ·  ", style="dim")
        text.append(
            _matched_count_label(
                matched_counts, "active", len(snapshot.active), "active"
            ),
            style=accent,
        )
        text.append("  ·  ", style="dim")
        archive_label = _matched_count_label(
            matched_counts,
            "archive",
            len(snapshot.archive) if archive_total is None else archive_total,
            "archived",
        )
        if archive_coverage_label is not None:
            if archive_coverage_label:
                archive_label += f" ({archive_coverage_label})"
        elif snapshot.archive_truncated:
            archive_label += " (newest shown)"
        text.append(archive_label, style="#00D7AF")
        if snapshot.errors:
            _append_snapshot_errors(text, snapshot)
    return text


def build_plans_hints(
    registry: KeymapRegistry,
    *,
    accent: str = ARTIFACTS_ACCENTS["plans"],
) -> Text:
    keymap = registry.app
    parts = (
        (key_display_name(keymap.plans_next), "next"),
        (key_display_name(keymap.plans_prev), "prev"),
        (key_display_name(keymap.plans_view_selected), "view"),
        (key_display_name(keymap.edit_query), "filter"),
        (key_display_name(keymap.artifacts_load_more), "more"),
        (key_display_name(keymap.artifacts_unload), "less"),
        (key_display_name(keymap.plans_approve), "approve"),
        (key_display_name(keymap.plans_reject), "reject"),
        (key_display_name(keymap.refresh), "refresh"),
    )
    return build_footer_hints(parts, accent=accent)


def build_empty_plan_detail(
    snapshot: PlansSnapshot | None,
    *,
    project_scope: str | None,
    loading: bool,
    load_error: str | None,
    has_active_filter: bool = False,
    matched_total: int | None = None,
    empty_state: PaneEmptyState | None = None,
    provider_label: str = "Plans",
    provider_item_noun: str = "Plan",
) -> str:
    if loading and snapshot is None:
        return f"# {provider_label}\n\nLoading {provider_item_noun.lower()} documents…"
    if load_error and snapshot is None:
        return f"# {provider_label} unavailable\n\n{load_error}"
    if has_active_filter and matched_total == 0:
        return (
            "# No matches\n\n"
            f"No {provider_item_noun.lower()} documents match the active filter. Press the filter key "
            "to edit or clear it."
        )
    if empty_state is not None:
        return f"# {empty_state.title}\n\n{empty_state.body}"
    message = (
        "Select a proposal, active plan, or archived plan from all enabled projects."
        if project_scope is None
        else "Select a proposal, active plan, or archived plan."
    )
    lines = ["# Plans", "", message]
    if snapshot is not None and snapshot.errors:
        lines.extend(["", "## Load warnings", ""])
        for project, error in sorted(snapshot.errors.items()):
            lines.append(f"- **{project}:** {error}")
    return "\n".join(lines)


def _tier_style(tier: str, *, accent: str) -> str:
    if accent == ARTIFACTS_ACCENTS["plans"]:
        normalized = normalize_plan_tier_value(tier)
        if normalized is not None:
            return plan_tier_presentation(normalized).rich_style
    return f"bold {accent}"


def _frontmatter_waves(frontmatter: Mapping[str, str]) -> int | None:
    raw = frontmatter.get("waves", "").strip()
    if raw.isdigit():
        value = int(raw)
        return value if value > 0 else None
    return None


def _wave_label(wave_count: int | None) -> str:
    if wave_count is None or wave_count <= 0:
        return ""
    unit = "wave" if wave_count == 1 else "waves"
    return f"{wave_count} {unit}"


def _elide_title(title: str, budget: int) -> str:
    if budget <= 0:
        return ""
    if len(title) <= budget:
        return title
    if budget == 1:
        return "…"
    return title[: budget - 1] + "…"


def _compose_plan_row_text(
    *,
    glyph: str,
    glyph_style: str,
    title: str,
    title_style: str,
    mid_parts: tuple[tuple[str, str], ...],
    wave_count: int | None,
    age: str,
    project_badge: str | None,
    max_width: int | None,
) -> Text:
    waves = _wave_label(wave_count)
    fixed_parts: list[tuple[str, str]] = list(mid_parts)
    if project_badge:
        fixed_parts.append((f"  [{project_badge}]", "dim"))

    def _build(
        rendered_title: str,
        *,
        include_waves: bool,
        include_age: bool,
    ) -> Text:
        text = single_line_text(glyph, style=glyph_style)
        text.append(rendered_title, style=title_style)
        for segment, style in mid_parts:
            text.append(segment, style=style)
        if include_waves and waves:
            text.append(f"  {waves}", style="dim")
        if include_age and age:
            text.append(f"  {age}", style="dim")
        _append_project_badge(text, project_badge)
        return text

    if max_width is None:
        return _build(title, include_waves=True, include_age=True)

    narrow = max_width < 80
    include_waves = not narrow
    include_age = not narrow
    candidate = _build(title, include_waves=include_waves, include_age=include_age)
    if candidate.cell_len <= max_width:
        return candidate

    if include_waves:
        include_waves = False
        candidate = _build(title, include_waves=False, include_age=include_age)
        if candidate.cell_len <= max_width:
            return candidate

    if include_age:
        include_age = False
        candidate = _build(title, include_waves=False, include_age=False)
        if candidate.cell_len <= max_width:
            return candidate

    fixed_cells = len(glyph) + sum(len(seg) for seg, _style in fixed_parts)
    elided_title = _elide_title(title, max_width - fixed_cells)
    return _build(elided_title, include_waves=False, include_age=False)


def proposal_text(
    proposal: PlanProposal,
    *,
    project_badge: str | None = None,
    accent: str = ARTIFACTS_ACCENTS["plans"],
    wave_count: int | None = None,
    max_width: int | None = None,
) -> Text:
    is_legend = normalize_plan_tier_value(proposal.tier) == "legend"
    glyph = "✵ " if is_legend else "◆ "
    glyph_style = "bold #FF8700" if is_legend else "bold #FFD700"
    resolved_waves = wave_count
    if resolved_waves is None:
        counts = decode_plan_counts(proposal.notification.action_data)
        resolved_waves = counts.wave_count if counts is not None else None
    if resolved_waves is None:
        resolved_waves = _frontmatter_waves(proposal.frontmatter)
    return _compose_plan_row_text(
        glyph=glyph,
        glyph_style=glyph_style,
        title=proposal.title,
        title_style="bold white",
        mid_parts=((f"  {proposal.tier}", _tier_style(proposal.tier, accent=accent)),),
        wave_count=resolved_waves,
        age=_compact_inventory_age(proposal.age),
        project_badge=project_badge,
        max_width=max_width,
    )


def active_plan_text(
    active: ActivePlanDocument,
    *,
    project_badge: str | None = None,
    accent: str = ARTIFACTS_ACCENTS["plans"],
    wave_count: int | None = None,
    max_width: int | None = None,
) -> Text:
    """Render a plan document with its owning live bead metadata."""
    document = active.document
    owner = active.owner
    tier = (
        document.frontmatter.get("tier")
        or owner.plan_tier
        or (owner.bead_tier.value if owner.bead_tier is not None else "")
    )
    is_legend = normalize_plan_tier_value(tier) == "legend"
    glyph = "✵ " if is_legend else "▤ "
    glyph_style = "bold #FF8700" if is_legend else f"bold {accent}"
    presentation = bead_status_presentation(owner.bead_status)
    mid_parts: list[tuple[str, str]] = []
    if tier:
        mid_parts.append((f"  {tier}", _tier_style(tier, accent=accent)))
    mid_parts.append((f"  {owner.bead_id} ", "bold #FFD700"))
    mid_parts.append((presentation.tui_glyph, presentation.rich_style))
    mid_parts.append(
        (
            f" {owner.bead_status.value.replace('_', ' ')}",
            presentation.rich_style,
        )
    )
    timestamp = (
        document.frontmatter.get("create_time", "")
        or document.frontmatter.get("created_at", "")
        or owner.bead_created_at
    )
    resolved_waves = (
        wave_count
        if wave_count is not None
        else _frontmatter_waves(document.frontmatter)
    )
    return _compose_plan_row_text(
        glyph=glyph,
        glyph_style=glyph_style,
        title=_document_title(document.path, document.frontmatter),
        title_style="white",
        mid_parts=tuple(mid_parts),
        wave_count=resolved_waves,
        age=_compact_relative_age(timestamp),
        project_badge=project_badge,
        max_width=max_width,
    )


def archive_text(
    match: PlanSearchMatch,
    *,
    project_badge: str | None = None,
    accent: str = ARTIFACTS_ACCENTS["plans"],
    wave_count: int | None = None,
    max_width: int | None = None,
) -> Text:
    plan = match.plan
    tier = plan.kind or plan.frontmatter.get("tier", "")
    is_legend = normalize_plan_tier_value(tier) == "legend"
    glyph = "✵ " if is_legend else "▤ "
    glyph_style = "bold #FF8700" if is_legend else "bold #00D7AF"
    mid_parts: list[tuple[str, str]] = [
        (f"  {plan.kind}", _tier_style(plan.kind, accent=accent))
    ]
    if plan.status:
        status_style = "#5FD787" if plan.status in {"done", "approved"} else "#FFD700"
        mid_parts.append((f"  {plan.status}", f"bold {status_style}"))
    resolved_waves = (
        wave_count if wave_count is not None else _frontmatter_waves(plan.frontmatter)
    )
    age = _compact_plan_date(plan.created_at) if plan.created_at else ""
    return _compose_plan_row_text(
        glyph=glyph,
        glyph_style=glyph_style,
        title=plan.title or plan.name,
        title_style="white",
        mid_parts=tuple(mid_parts),
        wave_count=resolved_waves,
        age=age,
        project_badge=project_badge,
        max_width=max_width,
    )


def provider_document_text(
    entry: ProjectArchive,
    *,
    presentation: PanePresentation,
    project_badge: str | None = None,
    accent: str = ARTIFACTS_ACCENTS["plans"],
) -> Text:
    """Render one generic provider document from declared row fields."""

    row = presentation.row
    title = (
        provider_document_field_value(entry, row.title)
        or entry.match.plan.title
        or entry.match.plan.name
    )
    text = single_line_text("▤ ", style=f"bold {accent}")
    text.append(title, style="white")
    for field in row.badges:
        _append_provider_badge(text, entry, field, accent=accent)
    for field in row.secondary:
        value = provider_document_field_value(entry, field).strip()
        if value:
            text.append(f"  {value}", style="dim")
    for field in row.list_fields:
        values = provider_document_field_values(entry, field)
        if values:
            text.append(f"  {', '.join(values[:3])}", style="dim")
    _append_project_badge(text, project_badge)
    return text


def single_line_text(text: str = "", *, style: str = "") -> Text:
    return Text(text, style=style, no_wrap=True, overflow="ellipsis")


def project_badge(snapshot: PlansSnapshot, project: str) -> str | None:
    if snapshot.project is not None:
        return None
    return snapshot.display_names.get(project, project)


def _matched_count_label(
    matched_counts: Mapping[str, int] | None,
    kind: str,
    total: int,
    noun: str,
) -> str:
    count = str(total)
    if matched_counts is not None:
        count = f"{matched_counts.get(kind, 0)}/{total}"
    return f"{count} {noun}"


def _append_snapshot_errors(text: Text, snapshot: PlansSnapshot) -> None:
    text.append("  ·  ", style="dim")
    error_projects = ", ".join(
        snapshot.display_names.get(project, project)
        for project in sorted(snapshot.errors)
    )
    text.append(f"Load errors: {error_projects}", style="bold #FF5F5F")


def _append_project_badge(text: Text, project_badge: str | None) -> None:
    if project_badge:
        text.append(f"  [{project_badge}]", style="dim")


def _append_provider_badge(
    text: Text,
    entry: ProjectArchive,
    field: str,
    *,
    accent: str,
) -> None:
    values = provider_document_field_values(entry, field)
    if not values:
        return
    text.append(f"  {', '.join(values[:2])}", style=f"bold {accent}")


def _document_title(path: str, frontmatter: dict[str, str]) -> str:
    return (
        frontmatter.get("title")
        or Path(path).stem.replace("_", " ").replace("-", " ").title()
    )


def _compact_inventory_age(age: str) -> str:
    value = age.strip()
    if value == "just now":
        return "now"
    return value.removesuffix(" ago")


def _compact_relative_age(timestamp: str) -> str:
    if not timestamp.strip():
        return ""
    try:
        created = datetime.fromisoformat(timestamp.strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    from sase.core.time import get_timezone, local_now, to_local

    if created.tzinfo is None:
        created = created.replace(tzinfo=get_timezone())
    elapsed_seconds = max(0, int((local_now() - to_local(created)).total_seconds()))
    if elapsed_seconds < 60:
        return "now"
    minutes = elapsed_seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h"
    days = hours // 24
    if days < 30:
        return f"{days}d"
    if days < 365:
        return f"{days // 30}mo"
    return f"{days // 365}y"


def _compact_plan_date(timestamp: str) -> str:
    date = timestamp.strip()[:10]
    parsed = parse_local(timestamp)
    if parsed is None:
        return date
    return parsed.strftime("%m-%d")


__all__ = [
    "active_plan_text",
    "archive_text",
    "build_empty_plan_detail",
    "build_plans_hints",
    "build_plans_scope",
    "build_plans_status",
    "project_badge",
    "provider_document_text",
    "proposal_text",
    "single_line_text",
]
