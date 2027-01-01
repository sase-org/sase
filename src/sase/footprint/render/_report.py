"""Rich renderables shared by the CLI and the TUI Footprint view."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from sase.footprint.render._heat import heat_strip
from sase.footprint.render._styles import (
    COLD_MARKER,
    DECISION_BADGES,
    FAULT_STYLE,
    MUTED_STYLE,
    NOT_MEASURED_GLYPH,
    PREVIEW_STYLE,
    RECENT_7D_STYLE,
    STATE_GLYPHS,
    STATE_LABELS,
)
from sase.stats.render.primitives import format_count
from sase.telemetry.render.sparkline import SPARK_BLOCKS
from sase.telemetry.render.tiles import render_stat_tile

_SURFACES = ("cli", "tui", "macro", "skill", "config", "auto", "plugin")


def surface_for_ns(ns: str) -> str:
    """Map a feature namespace to its measured surface family."""
    if ns == "view":
        return "tui"
    return ns if ns in _SURFACES else "cli"


def imported_pack_note(header: Mapping[str, Any] | dict[str, Any]) -> str | None:
    """Return the merged-machines note, or None when nothing was imported."""

    if not isinstance(header, Mapping):
        return None
    try:
        count = int(header.get("imported_pack_count", 0) or 0)
    except (TypeError, ValueError):
        return None
    if count <= 0:
        return None
    noun = "pack" if count == 1 else "packs"
    day = header.get("imported_day")
    if isinstance(day, str) and day:
        return f"+{count} imported {noun} (imported {day})"
    return f"+{count} imported {noun}"


def _window_label(header: Mapping[str, Any], *, all_time: str) -> str:
    days = header.get("window_days")
    if days is None:
        return all_time
    if days == 1 and header.get("window_end"):
        return str(header["window_end"])
    return f"last {days}d"


def header_text(report: dict[str, Any]) -> Text:
    """Return the trust line for a report header."""
    header = dict(report.get("header", {}))
    actor = str(header.get("actor", "you"))
    window_days = header.get("window_days")
    window_label = _window_label(header, all_time="last all")
    observed = header.get("observed_active_days", {})
    active = 0
    if isinstance(observed, dict):
        live = [int(observed.get(name, 0) or 0) for name in ("cli", "tui")]
        active = max(live) if live else 0
    window_total = window_days if isinstance(window_days, int) else active
    recording_since = header.get("recording_since") or "—"
    text = Text()
    text.append("FOOTPRINT", style="bold")
    text.append(f" · {actor}", style=MUTED_STYLE)
    text.append(f" · {window_label}", style=MUTED_STYLE)
    text.append(f" · {active} of {window_total} days active", style=MUTED_STYLE)
    text.append(f" · recording since {recording_since}", style=MUTED_STYLE)
    note = imported_pack_note(header)
    if note is not None:
        text.append(f" · {note}", style=MUTED_STYLE)
    return text


def header_chip(report: dict[str, Any]) -> Text:
    """Return the readiness chip: PREVIEW (amber) or READY (accent)."""
    header = dict(report.get("header", {}))
    gate_met = bool(header.get("gate_met", False))
    if gate_met:
        return Text("READY", style=f"bold {RECENT_7D_STYLE}")
    active = int(header.get("gate_active_days", 0) or 0)
    required = int(header.get("gate_required_days", 30) or 0)
    return Text(
        f"PREVIEW {active}/{required} active days", style=f"bold {PREVIEW_STYLE}"
    )


def tiles_row(report: dict[str, Any], *, tile_width: int = 22) -> Group:
    """Return the five summary tiles for a report."""
    tiles = dict(report.get("tiles", {}))
    preview = bool(tiles.get("candidates_preview", False))
    candidates = int(tiles.get("candidates", 0) or 0)
    used = int(tiles.get("used", 0) or 0)
    total = int(tiles.get("total", 0) or 0)
    return Group(
        render_stat_tile(
            f"{format_count(used)} / {format_count(total)}",
            caption="Used",
            key="footprint-used",
            width=tile_width,
            height=5,
        ),
        render_stat_tile(
            format_count(candidates),
            caption="Candidates · preview" if preview else "Candidates",
            key="footprint-candidates",
            width=tile_width,
            height=5,
            status="warning" if preview else None,
        ),
        render_stat_tile(
            format_count(int(tiles.get("rare_by_design", 0) or 0)),
            caption="Rare by design",
            key="footprint-rare",
            width=tile_width,
            height=5,
        ),
        render_stat_tile(
            format_count(int(tiles.get("agent_only", 0) or 0)),
            caption="Agent-only",
            key="footprint-agent",
            width=tile_width,
            height=5,
        ),
        render_stat_tile(
            format_count(int(tiles.get("not_measured", 0) or 0)),
            caption="Not measured",
            key="footprint-unmeasured",
            width=tile_width,
            height=5,
        ),
    )


def area_row_text(area: dict[str, Any], *, strip_width: int = 24) -> Text:
    """Return one map-lens area row with a proportional heat strip."""
    label = str(area.get("area", ""))
    total = max(0, int(area.get("total", 0) or 0))
    used = max(0, int(area.get("used", 0) or 0))
    pct = int(area.get("used_pct", 0) or 0)
    text = Text()
    text.append(label.ljust(22)[:22], style="bold")
    text.append(" ")
    text.append_text(heat_strip(area, width=strip_width))
    text.append(f"  {used}/{total}  {pct}%", style=MUTED_STYLE)
    if total > 0 and used / total < 0.25:
        text.append(f"  {COLD_MARKER}", style=PREVIEW_STYLE)
    return text


def feature_row_text(row: dict[str, Any]) -> Text:
    """Return one feature row as a single line for list views."""
    state = str(row.get("state", ""))
    glyph, color = STATE_GLYPHS.get(state, ("·", MUTED_STYLE))
    text = Text()
    text.append(f"{glyph} ", style=color)
    text.append(str(row.get("label", "")), style="bold")
    text.append(f" `{row.get('id', '')}`", style=MUTED_STYLE)
    uses = row.get("uses", {})
    if isinstance(uses, dict):
        parts = [
            f"{name} {uses.get(name, 0)}" for name in ("human", "agent", "automation")
        ]
        text.append(f"  {' · '.join(parts)}", style=MUTED_STYLE)
    text.append(f"  {int(row.get('days_used', 0) or 0)}d used", style=MUTED_STYLE)
    last = row.get("last_used_day")
    if last:
        text.append(f"  last {last}", style=MUTED_STYLE)
    via = row.get("via", {})
    if isinstance(via, dict) and via:
        mix = " + ".join(f"{name} {count}" for name, count in sorted(via.items())[:3])
        text.append(f"  via {mix}", style=MUTED_STYLE)
    loc = row.get("loc")
    if isinstance(loc, int):
        text.append(f"  {format_count(loc)} LOC", style=MUTED_STYLE)
    badge = decision_badge_text(row)
    if badge is not None:
        text.append("  ")
        text.append_text(badge)
    incomplete = bool(row.get("coverage_incomplete", False))
    if incomplete:
        text.append("  incomplete", style=PREVIEW_STYLE)
    return text


def decision_badge_text(row: Mapping[str, Any] | dict[str, Any]) -> Text | None:
    """Return the decision badge for a row, or None when undecided."""
    decision = row.get("decision")
    if not isinstance(decision, str) or not decision:
        return None
    label, style = DECISION_BADGES.get(decision, (decision, MUTED_STYLE))
    reason = row.get("decision_reason")
    suffix = f":{reason}" if isinstance(reason, str) and reason else ""
    return Text(f"[{label}{suffix}]", style=style)


def card_panel(card: dict[str, Any], header: dict[str, Any]) -> Panel:
    """Return the evidence card panel for ``footprint show``."""
    row = dict(card.get("row", {}))
    label = str(row.get("label", row.get("id", "")))
    subtitle = f"{row.get('id', '')} · {row.get('area', '')} · {row.get('kind', '')}"
    lines: list[RenderableType] = []
    lines.append(Text(evidence_sentence(card, header), style=""))
    note = imported_pack_note(header)
    if note is not None:
        lines.append(Text(note, style=MUTED_STYLE))
    uses = row.get("uses", {})
    if isinstance(uses, dict):
        lines.append(
            Text(
                f"Uses  human {uses.get('human', 0)} · agent {uses.get('agent', 0)}"
                f" · automation {uses.get('automation', 0)}"
                f"     last: {row.get('last_used_day') or '—'}"
                f" ({row.get('last_used_actor') or '—'})",
                style=MUTED_STYLE,
            )
        )
    series = card.get("daily_series", [])
    if isinstance(series, list) and series:
        lines.append(Text(f"Activity  {activity_strip(series, width=52)}"))
    via = row.get("via", {})
    if isinstance(via, dict) and via:
        lines.append(
            Text(
                "Reached via  "
                + " · ".join(f"{name} {count}" for name, count in sorted(via.items())),
                style=MUTED_STYLE,
            )
        )
    siblings = list(card.get("retire_with", []) or [])
    protected = row.get("protected")
    loc = row.get("loc")
    carries = str(row.get("id", ""))
    if loc is not None:
        carries += f" · {format_count(loc)} LOC"
    if protected:
        carries += f" · protected:{protected}"
    lines.append(Text(f"Carries  {carries}", style=MUTED_STYLE))
    if siblings:
        lines.append(Text(f"Siblings  {', '.join(siblings)}", style=MUTED_STYLE))
    badge = decision_badge_text(row)
    decision_line = Text("Decision  ")
    if badge is not None:
        decision_line.append_text(badge)
    else:
        decision_line.append("○ undecided", style=MUTED_STYLE)
    lines.append(decision_line)
    title = Text(label, style="bold")
    return Panel(
        Group(*lines),
        title=title,
        subtitle=subtitle,
        subtitle_align="left",
        border_style="cyan",
        padding=(1, 2),
    )


def card_area_summary(card: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the summary behind an area card, or None for a feature card.

    An area card's ``row`` is a placeholder with no state and zero uses, so it
    must never reach the per-feature evidence sentence.
    """
    row = card.get("row")
    summary = card.get("area_summary")
    if not isinstance(row, Mapping) or row.get("kind") != "area":
        return None
    return dict(summary) if isinstance(summary, Mapping) else None


def area_evidence_lines(
    summary: Mapping[str, Any], header: dict[str, Any]
) -> tuple[str, str, str]:
    """Return an area's totals, their denominator, and the recency buckets."""
    total = max(0, int(summary.get("total", 0) or 0))
    used = max(0, int(summary.get("used", 0) or 0))
    pct = int(summary.get("used_pct", 0) or 0)
    window = _window_label(header, all_time="all recorded days")
    observed = _observed_days(header, surface_for_ns(str(summary.get("ns", ""))))
    buckets = " · ".join(
        f"{label} {int(summary.get(key, 0) or 0)}"
        for label, key in (
            ("≤7d", "recency_7d"),
            ("≤30d", "recency_30d"),
            ("in window", "recency_window"),
            ("no recorded use", "recency_none"),
            ("not measured", "recency_not_measured"),
        )
    )
    return (
        f"{used}/{total} used · {pct}%",
        f"{_actor_phrase(str(header.get('actor', 'you')))} · {window}"
        f" · {_active_days_text(observed)}",
        f"recency {buckets}",
    )


def area_unused_lines(summary: Mapping[str, Any]) -> list[str]:
    """Return the area's largest unused features, at most five."""
    unused = summary.get("unused_by_loc", [])
    lines: list[str] = []
    for row in unused[:5] if isinstance(unused, list) else []:
        if not isinstance(row, Mapping):
            continue
        feature_id = str(row.get("id", ""))
        loc = row.get("loc")
        loc_text = f" · {format_count(loc)} LOC" if isinstance(loc, int) else ""
        lines.append(f"{row.get('label', feature_id)} `{feature_id}`{loc_text}")
    return lines


def area_no_unused_text(summary: Mapping[str, Any]) -> str:
    """Return the sentence for an area that lists no unused features.

    Unmeasured features are never listed as unused, so an area that has some
    can only speak for the features it measured.
    """
    if int(summary.get("recency_not_measured", 0) or 0) > 0:
        return "No measured feature in this area is unused."
    return "No unused features in this area."


def area_card_panel(summary: dict[str, Any], header: dict[str, Any]) -> Panel:
    """Return the area summary card for the map lens: totals, buckets, LOC."""
    area = str(summary.get("area", ""))
    ns = str(summary.get("ns", ""))
    totals, scope, recency = area_evidence_lines(summary, header)
    lines: list[RenderableType] = [
        Text(totals, style="bold"),
        Text(scope, style=MUTED_STYLE),
        Text(recency, style=MUTED_STYLE),
    ]
    note = imported_pack_note(header)
    if note is not None:
        lines.append(Text(note, style=MUTED_STYLE))
    unused = area_unused_lines(summary)
    if unused:
        lines.append(Text("Largest unused by LOC", style="bold"))
        lines.extend(Text(line, style=MUTED_STYLE) for line in unused)
    else:
        lines.append(Text(area_no_unused_text(summary), style=MUTED_STYLE))
    return Panel(
        Group(*lines),
        title=Text(area, style="bold"),
        subtitle=f"{ns} · area summary",
        subtitle_align="left",
        border_style="cyan",
        padding=(1, 2),
    )


def activity_strip(series: list[dict[str, Any]], *, width: int = 52) -> Text:
    """Render daily activity; unmeasured days are a dim gap, never a zero bar."""
    width = max(8, int(width))
    points = list(series)
    if len(points) > width:
        points = _bucket_max(points, width)
    text = Text()
    peak = max([max(0, int(item.get("n", 0) or 0)) for item in points] + [0])
    for item in points:
        if not bool(item.get("measured", False)):
            text.append("·", style=MUTED_STYLE)
            continue
        count = max(0, int(item.get("n", 0) or 0))
        if count <= 0:
            text.append("·", style=MUTED_STYLE)
            continue
        if peak <= 0:
            text.append(SPARK_BLOCKS[3])
            continue
        index = round(count / peak * (len(SPARK_BLOCKS) - 1))
        text.append(SPARK_BLOCKS[index])
    return text


def _bucket_max(points: list[dict[str, Any]], width: int) -> list[dict[str, Any]]:
    """Downsample a daily series to *width* buckets keeping the max count."""
    buckets: list[dict[str, Any]] = []
    size = len(points) / width
    for index in range(width):
        end = len(points) if index == width - 1 else int((index + 1) * size)
        chunk = points[int(index * size) : end]
        if not chunk:
            continue
        measured = any(bool(item.get("measured", False)) for item in chunk)
        peak = max(int(item.get("n", 0) or 0) for item in chunk)
        buckets.append(
            {"day": chunk[0].get("day", ""), "n": peak, "measured": measured}
        )
    return buckets


def evidence_sentence(card_or_row: dict[str, Any], header: dict[str, Any]) -> str:
    """Return plain-language evidence that always states its denominator."""
    row = dict(card_or_row.get("row", card_or_row))
    state = str(row.get("state", ""))
    feature_id = str(row.get("id", ""))
    ns = str(row.get("ns", ""))
    surface = surface_for_ns(ns)
    observed = _observed_days(header, surface)
    actor = str(header.get("actor", "you"))
    actor_phrase = _actor_phrase(actor)
    denominator = _active_days_text(observed)
    qualifier = (
        " Evidence is incomplete (gaps in coverage)."
        if bool(row.get("coverage_incomplete", False))
        else ""
    )
    if state != "too_new":
        qualifier = _recording_fixed_note(row, header) + qualifier
    decision_suffix = _decision_suffix(row)
    if state == "used":
        days = int(row.get("days_used", 0) or 0)
        last = row.get("last_used_day")
        last_phrase = f", last used {last}" if last else ""
        return (
            f"Used {actor_phrase} on {days} of {denominator}{last_phrase}."
            f"{qualifier}{decision_suffix}"
        )
    if state == "no_recorded_use":
        return (
            f"No recorded use {actor_phrase} across {denominator}."
            f"{qualifier}{decision_suffix}"
        )
    if state == "rare_by_design":
        protected = row.get("protected") or "rare by design"
        return (
            f"Rare by design ({protected}): excluded from candidates."
            f" No recorded use {actor_phrase} across {denominator}."
            f"{qualifier}{decision_suffix}"
        )
    if state == "too_new":
        sentence = _too_new_sentence(card_or_row, row, header, observed)
        return f"{sentence}{qualifier}{decision_suffix}"
    if state == "not_measured":
        sentence = _not_measured_sentence(row, surface, actor_phrase)
        return f"{sentence}{decision_suffix}"
    if state == "retired":
        return (
            f"Retired: {feature_id} is not in the latest catalog revision."
            f"{decision_suffix}"
        )
    return (
        f"No evidence for {feature_id} across {denominator}."
        f"{qualifier}{decision_suffix}"
    )


def _too_new_sentence(
    card_or_row: dict[str, Any],
    row: dict[str, Any],
    header: dict[str, Any],
    observed: int,
) -> str:
    """Return why a feature cannot be judged yet, naming the unmet gate."""
    feature_id = str(row.get("id", ""))
    since = card_or_row.get("first_in_catalog", row.get("first_in_catalog"))
    fixed = row.get("measured_from")
    required = int(header.get("gate_required_days", 30) or 0)
    # The header gate is the best of the live surfaces, but a feature is gated on
    # its own surface.
    active = min(int(header.get("gate_active_days", 0) or 0), observed)
    needs_active = active < required
    needs = f"needs {required} active days ({active} so far)"
    if fixed and (not since or str(fixed) > str(since)):
        sentence = (
            f"Too new for review: {feature_id} counts from {fixed}, when its"
            " recording was fixed. Earlier use may be missing."
        )
        return f"{sentence} It also {needs}." if needs_active else sentence
    subject = f"{feature_id} in catalog since {since}" if since else feature_id
    reason = needs if needs_active else "needs more days in the catalog"
    return f"Too new for review ({subject}): {reason}."


def _not_measured_sentence(row: dict[str, Any], surface: str, actor_phrase: str) -> str:
    """Return why a feature's lack of recorded use is not evidence."""
    feature_id = str(row.get("id", ""))
    kind = row.get("kind")
    parent = row.get("parent")
    if kind == "auto" and parent:
        return (
            f"Not measured: scheduler jobs have no run counter, so {feature_id}"
            f" cannot be a candidate. Its routine {parent} is measured."
        )
    if kind == "config":
        uses = row.get("uses")
        if isinstance(uses, dict) and any(uses.values()):
            return (
                f"Not measured: {feature_id} has an override, but overrides"
                f" never count as use {actor_phrase}."
            )
        return (
            f"Not measured: {feature_id} has no recorded override, but its"
            " default may still be in use, so it cannot be a candidate."
        )
    return (
        f"Not measured: the {surface} surface has no measured day"
        f" in the window, so {feature_id} cannot be a candidate."
    )


def _recording_fixed_note(row: dict[str, Any], header: dict[str, Any]) -> str:
    """Return a caveat when part of the window predates a recording fix."""
    fixed = row.get("measured_from")
    start = header.get("window_start")
    if not fixed or not start or str(fixed) <= str(start):
        return ""
    return f" Recording was fixed on {fixed}, so earlier use may be missing."


def _actor_phrase(actor: str) -> str:
    return {
        "you": "by you",
        "agents": "by agents",
        "automation": "by automation",
        "everyone": "by anyone",
    }.get(actor, f"by {actor}")


def _active_days_text(observed: int) -> str:
    return f"{observed} observed active day{'s' if observed != 1 else ''}"


def _observed_days(header: dict[str, Any], surface: str) -> int:
    observed = header.get("observed_active_days", {})
    if isinstance(observed, dict):
        try:
            return max(0, int(observed.get(surface, 0) or 0))
        except (TypeError, ValueError):
            return 0
    return 0


def _decision_suffix(row: dict[str, Any]) -> str:
    decision = row.get("decision")
    if not isinstance(decision, str) or not decision:
        return ""
    reason = row.get("decision_reason")
    if isinstance(reason, str) and reason:
        return f" Decision: {decision} ({reason})."
    return f" Decision: {decision}."


def legend_text() -> Text:
    """Return the glyph key shared by list, card, and the TUI view."""
    text = Text(style=MUTED_STYLE)
    text.append("●", style="green")
    text.append(" used  ")
    text.append("○", style=NOT_MEASURED_GLYPH)
    text.append(" candidate  ")
    text.append("◈ ", style=MUTED_STYLE)
    text.append("rare by design  ")
    text.append("◐ ", style=PREVIEW_STYLE)
    text.append("too new  ")
    text.append(f"{NOT_MEASURED_GLYPH} ", style=NOT_MEASURED_GLYPH)
    text.append("not measured  ")
    text.append("· ", style=MUTED_STYLE)
    text.append("no recorded use  ")
    text.append("! ", style=FAULT_STYLE)
    text.append("collector fault")
    return text


__all__ = [
    "activity_strip",
    "area_card_panel",
    "area_evidence_lines",
    "area_no_unused_text",
    "area_row_text",
    "area_unused_lines",
    "card_area_summary",
    "card_panel",
    "decision_badge_text",
    "evidence_sentence",
    "feature_row_text",
    "header_chip",
    "header_text",
    "imported_pack_note",
    "legend_text",
    "surface_for_ns",
    "tiles_row",
]
