"""Textual-free search and display model for the Statistics view picker."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from sase.ace.tui.keymaps import key_display_name, split_key_alternatives
from sase.ace.tui.keymaps.key_validation import is_unbound_key
from sase.core.fuzzy_facade import FuzzyMatch, fuzzy_match
from sase.stats.registry import (
    STATISTICS_VIEW_SPECS,
    StatisticsViewSpec,
)


STATISTICS_VIEW_DIGIT_MAP: Mapping[str, str] = MappingProxyType(
    {
        "overview": "1",
        "runners": "2",
        "projects": "3",
        "providers": "4",
        "activity": "5",
        "macros": "6",
        "plans_questions": "7",
        "perf": "8",
        "footprint": "9",
    }
)


@dataclass(frozen=True, slots=True)
class _RankedStatisticsView:
    """One catalog view and its deterministic search evidence."""

    spec: StatisticsViewSpec
    field_group: int
    tier: int
    score: int
    label_runs: tuple[tuple[int, int], ...]
    matched_term: str | None
    is_current: bool


@dataclass(frozen=True, slots=True)
class StatisticsViewPickerEntry:
    """A stable selectable view row, Last row, or non-selectable divider."""

    option_id: str
    target_id: str | None
    label: str
    glyph: str = ""
    description: str = ""
    shortcut: str | None = None
    label_runs: tuple[tuple[int, int], ...] = ()
    matched_term: str | None = None
    is_current: bool = False
    is_return: bool = False
    divider: bool = False


@dataclass(frozen=True, slots=True)
class _StatisticsViewPickerResults:
    """Immutable matches, display entries, and counts for one raw query."""

    matches: tuple[_RankedStatisticsView, ...]
    entries: tuple[StatisticsViewPickerEntry, ...]
    initial_option_id: str | None
    matched_count: int
    total_count: int


@dataclass(frozen=True, slots=True)
class _FieldHit:
    group: int
    tier: int
    score: int
    term: str
    match: FuzzyMatch
    order: int


def search_statistics_views(
    query: str,
    *,
    catalog: Sequence[StatisticsViewSpec] = STATISTICS_VIEW_SPECS,
    current_view: str | None = None,
    previous_view: str | None = None,
    recent_views: Sequence[str] = (),
    digit_by_view: Mapping[str, str] = STATISTICS_VIEW_DIGIT_MAP,
) -> _StatisticsViewPickerResults:
    """Rank views through the shared Rust matcher and build stable rows.

    ``query`` is kept raw for shortcut eligibility. Search tokens use its trimmed,
    whitespace-separated form; whitespace-only input is an intentional zero-match
    query, not the empty-query state.
    """
    ordered_specs = _unique_catalog(catalog)
    specs_by_id = {str(spec.id): spec for spec in ordered_specs}
    catalog_order = {str(spec.id): index for index, spec in enumerate(ordered_specs)}
    valid_ids = set(specs_by_id)
    current_id = current_view if current_view in valid_ids else None
    previous_id = (
        previous_view
        if previous_view in valid_ids and previous_view != current_id
        else None
    )
    history_order: dict[str, int] = {}
    for view_id in recent_views:
        if view_id in valid_ids and view_id not in history_order:
            history_order[view_id] = len(history_order)

    raw_empty = query == ""
    tokens = tuple(query.strip().split())
    if raw_empty:
        matches = tuple(
            _RankedStatisticsView(
                spec=spec,
                field_group=0,
                tier=0,
                score=0,
                label_runs=(),
                matched_term=None,
                is_current=str(spec.id) == current_id,
            )
            for spec in ordered_specs
        )
    elif not tokens:
        matches = ()
    else:
        ranked = [
            match
            for spec in ordered_specs
            if (match := _rank_one(spec, query.strip(), tokens, current_id)) is not None
        ]
        ranked.sort(
            key=lambda item: (
                item.field_group,
                item.tier,
                -item.score,
                item.is_current,
                history_order.get(str(item.spec.id), len(history_order)),
                catalog_order[str(item.spec.id)],
            )
        )
        matches = tuple(ranked)

    entries: list[StatisticsViewPickerEntry] = []
    if raw_empty and previous_id is not None:
        previous_spec = specs_by_id[previous_id]
        entries.append(
            StatisticsViewPickerEntry(
                option_id=f"last:{previous_id}",
                target_id=previous_id,
                label="Last",
                glyph=previous_spec.glyph,
                description=previous_spec.compact_description,
                is_return=True,
            )
        )
        entries.append(
            StatisticsViewPickerEntry(
                option_id="divider",
                target_id=None,
                label="",
                divider=True,
            )
        )

    for match in matches:
        view_id = str(match.spec.id)
        entries.append(
            StatisticsViewPickerEntry(
                option_id=f"view:{view_id}",
                target_id=view_id,
                label=match.spec.label,
                glyph=match.spec.glyph,
                description=match.spec.compact_description,
                shortcut=digit_by_view.get(view_id) if raw_empty else None,
                label_runs=match.label_runs,
                matched_term=match.matched_term,
                is_current=match.is_current,
            )
        )

    initial_option_id: str | None = None
    selectable = tuple(entry for entry in entries if not entry.divider)
    if raw_empty and previous_id is not None:
        initial_option_id = f"last:{previous_id}"
    elif (
        raw_empty
        and current_id is not None
        and any(entry.option_id == f"view:{current_id}" for entry in selectable)
    ):
        initial_option_id = f"view:{current_id}"
    elif selectable:
        initial_option_id = selectable[0].option_id

    return _StatisticsViewPickerResults(
        matches=matches,
        entries=tuple(entries),
        initial_option_id=initial_option_id,
        matched_count=len(matches),
        total_count=len(ordered_specs),
    )


def _unique_catalog(
    catalog: Sequence[StatisticsViewSpec],
) -> tuple[StatisticsViewSpec, ...]:
    seen: set[str] = set()
    unique: list[StatisticsViewSpec] = []
    for spec in catalog:
        view_id = str(spec.id)
        if view_id not in seen:
            seen.add(view_id)
            unique.append(spec)
    return tuple(unique)


def _rank_one(
    spec: StatisticsViewSpec,
    query: str,
    tokens: tuple[str, ...],
    current_id: str | None,
) -> _RankedStatisticsView | None:
    whole_hits = _field_hits(spec, query)
    if whole_hits:
        best = min(
            whole_hits, key=lambda hit: (hit.group, hit.tier, -hit.score, hit.order)
        )
        return _RankedStatisticsView(
            spec=spec,
            field_group=best.group,
            tier=best.tier,
            score=best.score,
            label_runs=best.match.runs if best.group == 0 else (),
            matched_term=best.term if best.group else None,
            is_current=str(spec.id) == current_id,
        )

    if len(tokens) < 2:
        return None
    token_hits: list[_FieldHit] = []
    for token in tokens:
        hits = _field_hits(spec, token)
        if not hits:
            return None
        token_hits.append(
            min(hits, key=lambda hit: (hit.group, hit.tier, -hit.score, hit.order))
        )

    weakest_group = max(hit.group for hit in token_hits)
    weakest_tier = max(hit.tier for hit in token_hits)
    weakest = min(
        (hit for hit in token_hits if hit.group == weakest_group),
        key=lambda hit: (
            -hit.tier,
            hit.score,
            hit.order,
            hit.term.casefold(),
            hit.term,
        ),
    )
    label_runs = _merge_runs(
        run for hit in token_hits if hit.group == 0 for run in hit.match.runs
    )
    return _RankedStatisticsView(
        spec=spec,
        field_group=weakest_group,
        tier=weakest_tier,
        score=sum(hit.score for hit in token_hits),
        label_runs=label_runs,
        matched_term=weakest.term if weakest.group else None,
        is_current=str(spec.id) == current_id,
    )


def _field_hits(spec: StatisticsViewSpec, query: str) -> tuple[_FieldHit, ...]:
    fields: list[tuple[int, str]] = [(0, spec.label)]
    if len(query) >= 2:
        aliases = [
            str(spec.id),
            spec.cli_name,
            *spec.keywords,
            *(grouping.id for grouping in spec.groupings),
            *(grouping.label for grouping in spec.groupings),
        ]
        fields.extend((1, term) for term in _unique_terms(aliases))
        fields.append((2, spec.description))

    hits: list[_FieldHit] = []
    for order, (group, term) in enumerate(fields):
        match = fuzzy_match(query, term)
        if match is None or (group and match.tier > 2):
            continue
        hits.append(_FieldHit(group, match.tier, match.score, term, match, order))
    return tuple(hits)


def _unique_terms(terms: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    unique: list[str] = []
    for term in terms:
        if term and term.casefold() not in seen:
            seen.add(term.casefold())
            unique.append(term)
    return tuple(unique)


def _merge_runs(
    runs: Iterable[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    ordered = sorted(runs)
    merged: list[tuple[int, int]] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            previous_start, previous_end = merged[-1]
            merged[-1] = (previous_start, max(previous_end, end))
        else:
            merged.append((start, end))
    return tuple(merged)


def resolve_picker_repeat_key(key_binding: str | None) -> str | None:
    """Return the first configured punctuation repeat key, or ``None``.

    Unbound keys, letters, digits, modified keys, and named non-punctuation keys
    never act as an empty-input repeat shortcut so typing stays literal.
    """
    if not key_binding or is_unbound_key(key_binding):
        return None
    for part in split_key_alternatives(key_binding):
        display = key_display_name(part)
        if len(display) == 1 and not display.isalnum() and not display.isspace():
            return display
    return None


__all__ = [
    "STATISTICS_VIEW_DIGIT_MAP",
    "StatisticsViewPickerEntry",
    "resolve_picker_repeat_key",
    "search_statistics_views",
]
