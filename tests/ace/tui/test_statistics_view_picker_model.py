"""Search ranking and stable-row coverage for the Statistics view picker."""

from __future__ import annotations

from dataclasses import replace
from typing import cast

from rich.text import Text

from sase.ace.tui.modals.statistics_view_picker_model import (
    STATISTICS_VIEW_DIGIT_MAP,
    search_statistics_views,
)
from sase.stats.registry import (
    STATISTICS_VIEW_SPECS,
    StatisticsView,
    StatisticsViewSpec,
    VIEW_ORDER,
)


def _ids(result: object) -> tuple[str, ...]:
    matches = result.matches
    return tuple(str(match.spec.id) for match in matches)


def test_catalog_glyphs_order_and_explicit_digit_assignments() -> None:
    assert tuple(spec.id for spec in STATISTICS_VIEW_SPECS) == VIEW_ORDER
    assert tuple(spec.glyph for spec in STATISTICS_VIEW_SPECS) == (
        "◆",
        "≡",
        "◫",
        "◈",
        "✦",
        "#",
        "?",
        "◔",
        "◎",
        "▣",
    )
    assert all(Text(spec.glyph).cell_len == 1 for spec in STATISTICS_VIEW_SPECS)
    assert len(set(STATISTICS_VIEW_DIGIT_MAP.values())) == 9
    assert STATISTICS_VIEW_DIGIT_MAP == {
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
    assert "usage" not in STATISTICS_VIEW_DIGIT_MAP


def test_empty_query_orders_catalog_and_keeps_last_as_a_distinct_row() -> None:
    result = search_statistics_views(
        "",
        current_view="providers",
        previous_view="perf",
        recent_views=("perf", "projects", "perf", "invalid"),
    )

    assert _ids(result) == tuple(VIEW_ORDER)
    assert result.matched_count == result.total_count == 10
    assert result.initial_option_id == "last:perf"
    assert result.entries[0].option_id == "last:perf"
    assert result.entries[0].target_id == "perf"
    assert result.entries[0].is_return
    assert result.entries[1].divider
    perf_rows = [entry for entry in result.entries if entry.target_id == "perf"]
    assert [entry.option_id for entry in perf_rows] == ["last:perf", "view:perf"]
    assert result.entries[2].shortcut == "1"
    assert next(
        entry for entry in result.entries if entry.target_id == "providers"
    ).is_current


def test_clear_prefers_current_when_there_is_no_valid_last_view() -> None:
    result = search_statistics_views(
        "",
        current_view="providers",
        previous_view="providers",
    )

    assert result.initial_option_id == "view:providers"
    assert result.entries[0].option_id == "view:overview"
    assert all(not entry.divider and not entry.is_return for entry in result.entries)


def test_single_character_queries_search_labels_only() -> None:
    synthetic = replace(
        STATISTICS_VIEW_SPECS[0],
        id=cast(StatisticsView, "synthetic"),
        label="Zed",
        glyph="Z",
        keywords=("pioneer",),
    )

    assert search_statistics_views("p", catalog=(synthetic,)).matches == ()
    assert _ids(search_statistics_views("pi", catalog=(synthetic,))) == ("synthetic",)


def test_tied_p_prefixes_use_catalog_order_and_current_view_loses_ties() -> None:
    all_prefixes = search_statistics_views("p")
    assert _ids(all_prefixes) == (
        "projects",
        "providers",
        "plans_questions",
        "perf",
        "footprint",
    )
    tied_prefixes = [
        match for match in all_prefixes.matches if match.spec.label.startswith("P")
    ]
    assert len(tied_prefixes) == 4
    assert (
        len({(match.field_group, match.tier, match.score) for match in tied_prefixes})
        == 1
    )

    projects_current = search_statistics_views("pro", current_view="projects")
    assert _ids(projects_current)[:2] == ("providers", "projects")


def test_registry_aliases_groupings_and_description_searches() -> None:
    expected = {
        "pj": "projects",
        "pv": "providers",
        "pf": "perf",
        "pq": "plans_questions",
        "x" + "prompt": "macros",
        "latency": "perf",
        "p95": "perf",
        "cold": "footprint",
        "language": "projects",
        "proj lang": "projects",
        "foot cold": "footprint",
    }
    for query, view_id in expected.items():
        result = search_statistics_views(query)
        assert _ids(result)[0] == view_id, query
        assert result.initial_option_id == f"view:{view_id}", query
        assert all(entry.shortcut is None for entry in result.entries), query

    assert search_statistics_views("zzzz").matches == ()
    assert search_statistics_views("zzzz").initial_option_id is None
    assert search_statistics_views(" ").matches == ()

    macro = search_statistics_views("x" + "prompt").matches[0]
    assert macro.matched_term == "x" + "prompts"
    assert macro.label_runs == ()
    multi = search_statistics_views("proj lang").matches[0]
    assert multi.matched_term in {"languages", "By Language"}
    assert multi.label_runs


def test_mixed_label_and_alias_queries_across_both_token_orders() -> None:
    cases = (
        ("pj code", "code pj", "projects", "code", ((0, 1), (3, 4))),
        ("pf latency", "latency pf", "perf", "latency", ((0, 1), (3, 4))),
        ("pv models", "models pv", "providers", "models", ((0, 1), (3, 4))),
        ("proj lang", "lang proj", "projects", "languages", ((0, 4),)),
    )
    for forward, reverse, view_id, expected_term, expected_runs in cases:
        res_a = search_statistics_views(forward)
        res_b = search_statistics_views(reverse)
        assert _ids(res_a) == (view_id,)
        assert _ids(res_b) == (view_id,)
        match_a = res_a.matches[0]
        match_b = res_b.matches[0]
        assert match_a.field_group == match_b.field_group == 1
        assert match_a.tier == match_b.tier
        assert match_a.score == match_b.score
        assert match_a.label_runs == match_b.label_runs == expected_runs
        assert match_a.matched_term == match_b.matched_term == expected_term
        assert res_a.entries[0].label_runs == expected_runs
        assert res_a.entries[0].matched_term == expected_term


def test_mixed_query_unmatched_tokens_pl_label_preference_and_pro_tie() -> None:
    for missing in ("pj zzzz", "zzzz pj", "pf unknown_metric", "pv missing"):
        result = search_statistics_views(missing)
        assert result.matches == ()
        assert result.entries == ()
        assert result.initial_option_id is None

    pl_default = search_statistics_views("pl")
    assert _ids(pl_default)[0] == "plans_questions"
    assert pl_default.matches[0].field_group == 0
    assert pl_default.matches[0].matched_term is None
    assert all(
        match.field_group == (1 if match.spec.id == "usage" else 2)
        for match in pl_default.matches[1:]
    )

    pl_current = search_statistics_views("pl", current_view="plans_questions")
    assert _ids(pl_current)[0] == "plans_questions"

    pro_default = search_statistics_views("pro")
    assert _ids(pro_default) == ("projects", "providers", "macros", "perf")
    macros_match, perf_match = pro_default.matches[2], pro_default.matches[3]
    assert (macros_match.field_group, macros_match.tier, macros_match.score) == (
        perf_match.field_group,
        perf_match.tier,
        perf_match.score,
    )
    assert macros_match.matched_term == "project"
    assert perf_match.matched_term == "provider"

    pro_macros_current = search_statistics_views("pro", current_view="macros")
    assert _ids(pro_macros_current) == ("projects", "providers", "perf", "macros")


def test_whole_query_priority_and_non_label_tier_cap() -> None:
    # "plans questions" hits the Plans & Questions label as a single query (group 0)
    # ahead of Overview's description hit (group 2), rather than token splitting.
    whole = search_statistics_views("plans questions")
    assert _ids(whole) == ("plans_questions", "overview")
    assert whole.matches[0].field_group == 0
    assert whole.matches[0].matched_term is None
    assert whole.matches[0].label_runs
    assert whole.matches[1].field_group == 2

    # Subsequence ("ltc" -> "latency") is tier 3, which is capped on non-label fields.
    assert search_statistics_views("ltc").matches == ()
    assert search_statistics_views("pj ltc").matches == ()


def test_synthetic_catalog_uses_explicit_digits_when_reordered() -> None:
    ten = replace(
        STATISTICS_VIEW_SPECS[0],
        id=cast(StatisticsView, "synthetic_ten"),
        label="Synthetic Ten",
        glyph="T",
        keywords=("needletenterm",),
    )
    eleven = replace(
        STATISTICS_VIEW_SPECS[1],
        id=cast(StatisticsView, "synthetic_eleven"),
        label="Synthetic Eleven",
        glyph="E",
        keywords=("needleeleventerm",),
    )
    catalog = (eleven, ten)
    shortcuts = {"synthetic_eleven": "0"}
    result = search_statistics_views("", catalog=catalog, digit_by_view=shortcuts)

    assert _ids(result) == ("synthetic_eleven", "synthetic_ten")
    assert result.entries[0].shortcut == "0"
    assert result.entries[1].shortcut is None
    assert _ids(search_statistics_views("needleeleven", catalog=catalog)) == (
        "synthetic_eleven",
    )
    assert _ids(search_statistics_views("needletenterm", catalog=catalog)) == (
        "synthetic_ten",
    )


def test_catalog_count_deduplicates_repeated_view_ids() -> None:
    spec = STATISTICS_VIEW_SPECS[0]
    result = search_statistics_views("", catalog=(spec, spec))

    assert result.total_count == result.matched_count == 1
    assert len(result.entries) == 1
