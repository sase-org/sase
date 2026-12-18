"""Usage loader, envelope, registry, and config coverage (phase 3)."""

from __future__ import annotations

from typing import Any

import pytest

from sase._project_display_snapshot import ProjectDisplaySnapshot
from sase.stats.envelope import USAGE_STATS_SCHEMA, usage_stats_envelope
from sase.stats.ranges import StatsRange
from sase.stats.registry import (
    DEFAULT_USAGE_GROUP_BY,
    USAGE_GROUP_ORDER,
    USAGE_REPORT_GROUPINGS,
    USAGE_REPORT_LEGENDS,
)
from sase.stats.usage.models import (
    UsageStatsQuery,
    UsageStatsUsageError,
    UsageStatsView,
)


def _range() -> StatsRange:
    return StatsRange(
        start_ts=1_700_000_000,
        end_ts=1_700_060_000,
        label="test",
        display_label="test",
    )


def _window(
    key: str,
    *,
    remaining: float | None = 42.0,
    low_remaining: float | None = 10.0,
    burned: float = 5.0,
    peak: float = 90.0,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": key,
        "current": (
            {"remaining_percent": remaining, "used_percent": 100.0 - remaining}
            if remaining is not None
            else None
        ),
        "range_stats": {
            "low_remaining_percent": low_remaining,
            "low_observed_at": 1_700_010_000.0,
            "peak_used_percent": peak,
            "burned_pp": burned,
            "window_equivalents": burned / 100.0,
            "reset_count": 1,
            "cap_hit_count": 0,
            "anomaly_count": 0,
        },
        "bins": [],
        "bin_variants": {},
        "cycles": [],
        "events": [],
    }


def _provider(provider: str, *windows: dict[str, Any]) -> dict[str, Any]:
    return {
        "provider": provider,
        "has_live_snapshot": True,
        "has_history": True,
        "windows": list(windows),
        "events": [],
    }


def _view(**overrides: Any) -> UsageStatsView:
    query = UsageStatsQuery(range=_range())
    base: dict[str, Any] = {
        "query": query,
        "providers": (),
        "range_info": {},
        "coverage": {"store_exists": False},
        "summary": {},
        "machine": "athena",
        "generated_at": "2026-01-01T00:00:00+00:00",
        "timezone": "UTC",
        "group_by": "weekly",
        "drilldown_provider": None,
        "local_activity": None,
        "disables": {},
        "eligible_providers": (),
        "history_only_providers": (),
        "display_snapshot": ProjectDisplaySnapshot(),
        "data": {
            "providers": [],
            "range": {},
            "coverage": {},
            "summary": {},
            "project_filter_applied": False,
        },
    }
    base.update(overrides)
    return UsageStatsView(**base)  # type: ignore[arg-type]


def test_registry_defaults_follow_decisions() -> None:
    assert DEFAULT_USAGE_GROUP_BY == "weekly"
    assert USAGE_REPORT_GROUPINGS == ("weekly", "session", "all")
    assert USAGE_GROUP_ORDER == ("weekly", "session", "all")
    terms = {legend.term for legend in USAGE_REPORT_LEGENDS}
    assert {"Peak used", "Left", "Burn", "Pace", "Resets", "Coverage"} <= terms
    copy = " ".join(legend.meaning for legend in USAGE_REPORT_LEGENDS)
    assert "% used" in copy
    assert "0% floor" in copy


def test_envelope_marks_project_filter_not_applied() -> None:
    view = _view()
    envelope = usage_stats_envelope(view)
    assert envelope["schema"] == USAGE_STATS_SCHEMA
    assert envelope["query"]["project_filter_applied"] is False
    assert set(envelope) == {
        "schema",
        "schema_version",
        "generated_at",
        "machine",
        "query",
        "versions",
        "data",
    }
    assert envelope["data"] is view.data


def test_envelope_preserves_null_buckets_and_no_merged_percentage() -> None:
    window = _window("weekly")
    window["bins"] = [
        {
            "start_ts": 1.0,
            "end_ts": 2.0,
            "peak_used_percent": None,
            "low_remaining_percent": None,
        }
    ]
    provider = _provider("claude", window)
    view = _view(
        providers=(provider,),
        data={
            "providers": [provider],
            "range": {},
            "coverage": {},
            "summary": {},
            "project_filter_applied": False,
        },
    )
    envelope = usage_stats_envelope(view)
    bucket = envelope["data"]["providers"][0]["windows"][0]["bins"][0]
    assert bucket["peak_used_percent"] is None
    assert "combined_percent" not in envelope["data"]["providers"][0]
    assert "merged" not in str(envelope["data"]).lower()


def _patch_loader(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> dict[str, Any]:
    from sase.llm_provider.usage import refresh as refresh_module
    from sase.llm_provider.usage import _facade as facade_module
    from sase.llm_provider import provider_disable_peek as peek_module

    seen: dict[str, Any] = {}
    monkeypatch.setattr(
        refresh_module, "eligible_usage_providers", lambda **_: ("claude", "agy")
    )
    monkeypatch.setattr(
        "sase.llm_provider.registry.registered_provider_names",
        lambda: ("claude", "agy", "muse"),
    )
    monkeypatch.setattr(peek_module, "peek_active_provider_disables", lambda **_: {})

    def _query(request: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        seen["request"] = dict(request)
        return payload

    monkeypatch.setattr(facade_module, "query_provider_usage_stats", _query)
    return seen


def _payload(*providers: dict[str, Any], store_exists: bool = True) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "generated_at": 1_700_060_000.0,
        "range": {
            "requested_start_ts": 1_700_000_000.0,
            "effective_start_ts": 1_700_000_000.0,
        },
        "coverage": {
            "store_exists": store_exists,
            "history_days": 90,
            "diagnostics": [],
        },
        "snapshot_collection_health": {},
        "providers": list(providers),
    }


def test_loader_cold_start_reports_no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.stats.usage.loader import load_usage_stats

    seen = _patch_loader(monkeypatch, _payload(store_exists=False))
    view = load_usage_stats(UsageStatsQuery(range=_range()))
    assert view.coverage["store_exists"] is False
    assert view.summary["coverage_and_events"]["cold_start"] is True
    assert seen["request"]["history_days"] == 90


def test_loader_never_merges_window_percentages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.stats.usage.loader import load_usage_stats

    payload = _payload(
        _provider(
            "agy",
            _window("gemini-5h", remaining=80.0, burned=20.0),
            _window("gemini-weekly", remaining=90.0, burned=10.0),
        ),
        _provider("claude", _window("weekly", remaining=30.0, burned=70.0)),
        _provider("muse", _window("session", remaining=99.0, burned=1.0)),
    )
    _patch_loader(monkeypatch, payload)
    view = load_usage_stats(UsageStatsQuery(range=_range()))
    assert view.summary["tightest_now"]["provider"] == "claude"
    assert view.summary["tightest_now"]["remaining_percent"] == pytest.approx(30.0)
    assert view.summary["fastest_burn"]["provider"] == "claude"
    assert view.summary["fastest_burn"]["burned_pp"] == pytest.approx(70.0)
    assert view.summary["lowest_in_range"]["low_remaining_percent"] == pytest.approx(
        10.0
    )


def test_loader_cap_hit_bin_keeps_zero_low(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.stats.usage.loader import load_usage_stats

    window = _window(
        "weekly", remaining=60.0, low_remaining=0.0, peak=100.0, burned=40.0
    )
    _patch_loader(monkeypatch, _payload(_provider("claude", window)))
    view = load_usage_stats(UsageStatsQuery(range=_range()))
    assert view.summary["lowest_in_range"]["low_remaining_percent"] == 0.0
    assert view.summary["tightest_now"]["remaining_percent"] == pytest.approx(60.0)


def test_loader_unknown_provider_lists_valid_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.stats.usage.loader import load_usage_stats

    _patch_loader(monkeypatch, _payload(_provider("claude", _window("weekly"))))
    with pytest.raises(UsageStatsUsageError, match="sase"):
        load_usage_stats(UsageStatsQuery(range=_range(), providers=("sase",)))
    try:
        load_usage_stats(UsageStatsQuery(range=_range(), providers=("sase",)))
    except UsageStatsUsageError as exc:
        assert "claude" in str(exc)


def test_loader_history_only_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.stats.usage.loader import load_usage_stats

    payload = _payload(
        _provider("claude", _window("weekly")),
        _provider("retained", _window("weekly")),
    )
    _patch_loader(monkeypatch, payload)
    overview = load_usage_stats(UsageStatsQuery(range=_range()))
    assert [item["provider"] for item in overview.providers] == ["claude"]
    assert overview.history_only_providers == ("retained",)
    included = load_usage_stats(UsageStatsQuery(range=_range(), include_disabled=True))
    assert {item["provider"] for item in included.providers} == {"claude", "retained"}


def test_loader_history_days_zero_forwards_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.llm_provider.usage import config as config_module
    from sase.stats.usage.loader import load_usage_stats

    seen = _patch_loader(monkeypatch, _payload())
    monkeypatch.setattr(
        config_module,
        "get_usage_metrics_settings",
        lambda: config_module.UsageMetricsSettings(history_days=0),
    )
    load_usage_stats(UsageStatsQuery(range=_range()))
    assert seen["request"]["history_days"] == 0


def test_loader_view_branch_ignores_project_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.stats import loader as stats_loader
    from sase.stats.ranges import StatsRange

    captured: dict[str, Any] = {}

    def _fake(query: UsageStatsQuery, **_: Any) -> Any:
        captured["query"] = query
        return _view(query=query)

    monkeypatch.setattr("sase.stats.usage.loader.load_usage_stats", _fake)
    selected = StatsRange(start_ts=1, end_ts=2, label="x", display_label="x")
    data = stats_loader.load_statistics_view("usage", selected, project_filter="sase")  # type: ignore[arg-type]
    assert data.project_filter is None
    assert data.usage_stats is not None
    assert captured["query"].group_by == "weekly"


def test_loader_drilldown_labels_projects(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.stats.usage.loader import load_usage_stats

    payload = _payload(_provider("claude", _window("weekly")))
    _patch_loader(monkeypatch, payload)
    monkeypatch.setattr(
        "sase.stats.query.query_run_stats",
        lambda **_: {
            "totals": {"runs": 2},
            "work": {"projects": [{"project": "gh_key", "runs": 2}]},
        },
    )
    monkeypatch.setattr(
        "sase.project_display_names.load_project_display_snapshot",
        lambda: ProjectDisplaySnapshot({"gh_key": "Pretty Name"}),
    )
    view = load_usage_stats(
        UsageStatsQuery(range=_range(), drilldown_provider="claude")
    )
    assert view.local_activity is not None
    assert view.local_activity["projects"][0]["label"] == "Pretty Name"
    assert view.local_activity["projects"][0]["key"] == "gh_key"
