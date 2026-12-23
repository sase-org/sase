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
    assert {
        "Trend",
        "Left",
        "Burn",
        "Burn rate",
        "Outlook",
        "Resets",
        "Coverage",
    } <= terms
    assert "Pace" not in terms
    copy = " ".join(legend.meaning for legend in USAGE_REPORT_LEGENDS)
    assert "% left over time" in copy
    assert "peak % used" not in copy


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


def test_load_token_totals_sums_series_points(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.stats.usage import loader as usage_loader

    monkeypatch.setattr(
        "sase.telemetry._config.get_telemetry_config",
        lambda: type("Cfg", (), {"enabled": True})(),
    )

    def _fake_query_range(
        metric: str, *, start_ts: int, end_ts: int, **kwargs: Any
    ) -> dict[str, Any]:
        assert kwargs.get("kind") == "counter"
        assert kwargs.get("aggregation") == "sum"
        assert kwargs.get("step_seconds") == max(1, end_ts - start_ts)
        return {
            "schema_version": 1,
            "metric": metric,
            "kind": "counter",
            "aggregation": "sum",
            "start_ts": start_ts,
            "end_ts": end_ts,
            "step_seconds": max(1, end_ts - start_ts),
            "resolution": "raw",
            "series": [
                {"labels": {}, "points": [{"ts": start_ts + 1, "value": 10.0}]},
                {"labels": {}, "points": [{"ts": start_ts + 2, "value": 5.5}]},
            ],
        }

    monkeypatch.setattr("sase.telemetry.query.query_range", _fake_query_range)
    totals = usage_loader._load_token_totals(
        "claude", start_ts=1_700_000_000, end_ts=1_700_060_000
    )
    assert totals is not None
    assert totals["sase_llm_input_tokens_total"] == 15.5
    assert totals["sase_llm_output_tokens_total"] == 15.5


def test_loader_drilldown_all_time_uses_effective_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.stats.usage.loader import load_usage_stats

    payload = _payload(_provider("claude", _window("weekly")))
    payload["range"] = {
        "requested_start_ts": 0.0,
        "effective_start_ts": 1_700_000_000.0,
        "effective_end_ts": 1_700_060_000.0,
    }
    _patch_loader(monkeypatch, payload)
    seen_run: dict[str, Any] = {}

    def _fake_run_stats(**kwargs: Any) -> dict[str, Any]:
        seen_run.update(kwargs)
        return {"totals": {}, "work": {"projects": []}}

    seen_tokens: dict[str, Any] = {}
    monkeypatch.setattr("sase.stats.query.query_run_stats", _fake_run_stats)
    monkeypatch.setattr(
        "sase.telemetry._config.get_telemetry_config",
        lambda: type("Cfg", (), {"enabled": True})(),
    )

    def _fake_query_range(metric: str, **kwargs: Any) -> dict[str, Any]:
        seen_tokens.update(kwargs)
        return {
            "schema_version": 1,
            "metric": metric,
            "kind": "counter",
            "aggregation": "sum",
            "start_ts": kwargs.get("start_ts", 0),
            "end_ts": kwargs.get("end_ts", 0),
            "step_seconds": 1,
            "resolution": "raw",
            "series": [],
        }

    monkeypatch.setattr("sase.telemetry.query.query_range", _fake_query_range)
    all_range = StatsRange(
        start_ts=0, end_ts=1_700_060_000, label="all", display_label="All time"
    )
    view = load_usage_stats(
        UsageStatsQuery(range=all_range, drilldown_provider="claude")
    )
    assert view.local_activity is not None
    assert seen_run["start_ts"] == 1_700_000_000
    assert seen_run["end_ts"] == 1_700_060_000
    assert seen_tokens["start_ts"] == 1_700_000_000
    assert seen_tokens["end_ts"] == 1_700_060_000
    # Resolved machine is used instead of a raw hostname call.
    assert view.local_activity["machine"] == view.machine


def _e2e_observation(
    *, at: float, used_percent: float, reset_at: float
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "provider": "claude",
        "context_id": "default",
        "account_generation": 1,
        "ordering_token": at,
        "received_at": at,
        "source": "probe",
        "outcome": "ok",
        "reason_code": None,
        "diagnostic": None,
        "completeness": "complete",
        "authoritative_empty": False,
        "account_mode": "subscription",
        "plan": "test",
        "windows": [
            {
                "key": "weekly",
                "label": "Weekly",
                "used_percent": used_percent,
                "resets_at": reset_at,
                "duration_seconds": 604800.0,
                "period_start": None,
                "applicability": {"kind": "account"},
                "observed_at": at,
                "source": "probe",
                "vendor_state": "allowed",
            }
        ],
    }


def test_usage_end_to_end_rust_to_renderer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Record via Rust, load, and render Overview + Drilldown."""
    from io import StringIO

    from rich.console import Console

    from sase.llm_provider.usage import refresh as refresh_module
    from sase.llm_provider.usage._facade import record_provider_usage_observation
    from sase.stats.envelope import usage_stats_envelope
    from sase.stats.render import render_usage_stats, render_usage_stats_markdown
    from sase.stats.usage.loader import load_usage_stats
    from tests.stats._usage_render_fixtures import render_context

    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(
        refresh_module, "eligible_usage_providers", lambda **_: ("claude",)
    )
    monkeypatch.setattr(
        "sase.llm_provider.registry.registered_provider_names",
        lambda: ("claude",),
    )

    base = 1_700_000_000.0
    reset_at = base + 604800.0
    record_provider_usage_observation(
        _e2e_observation(at=base, used_percent=20.0, reset_at=reset_at),
        now=base,
    )
    record_provider_usage_observation(
        _e2e_observation(at=base + 3600.0, used_percent=99.6, reset_at=reset_at),
        now=base + 3600.0,
    )

    # The exclusive end and the clock sit just after the last sample, so the
    # range is live and both rates and an outlook are supported.
    now = base + 3601.0
    query_range = StatsRange(
        start_ts=int(base - 86400.0),
        end_ts=int(now),
        label="test",
        display_label="Last 7 days",
    )
    overview = load_usage_stats(UsageStatsQuery(range=query_range), now=now)
    assert overview.providers
    provider = next(
        item for item in overview.providers if item.get("provider") == "claude"
    )
    assert provider.get("headline_window_key") == "weekly"
    window = next(
        item for item in provider.get("windows", []) if isinstance(item, dict)
    )
    # Real Rust wire shape: dict variants with bins, pace.state present.
    variants = window.get("bin_variants")
    assert isinstance(variants, dict)
    assert isinstance(variants.get("120"), dict)
    assert isinstance(variants["120"].get("bins"), list)
    # JSON consumers keep the older single-cycle pace beside the burn rates.
    pace = window.get("pace", {})
    assert isinstance(pace.get("state"), str) and pace["state"]
    burn = window["burn"]
    assert [rate["period_seconds"] for rate in burn["rates"]] == [3601.0]
    assert burn["rates"][0]["percent_per_day"] == pytest.approx(79.6 * 24)
    assert burn["rates"][0]["coarse"] is False
    assert burn["outlook"]["state"] == "runs_out"
    assert burn["outlook"]["projected_exhaustion_ts"] > now
    assert overview.warn_percent == 75.0
    assert overview.critical_percent == 90.0

    drilldown = load_usage_stats(
        UsageStatsQuery(range=query_range, drilldown_provider="claude"), now=now
    )
    assert drilldown.drilldown_provider == "claude"

    ctx = render_context(120)
    for view in (overview, drilldown):
        output = StringIO()
        console = Console(
            file=output, width=120, force_terminal=False, color_system=None
        )
        console.print(render_usage_stats(view, ctx))
        rendered = output.getvalue()
        assert "1,910%/day" in rendered
        assert "empty in <1m" in rendered
        assert pace["state"] not in rendered
        assert "1700000000.0" not in rendered
        assert "↻" not in rendered
        assert all(not 0x2800 <= ord(ch) < 0x2900 for ch in rendered)

    # <1% fidelity: 0.4% remaining renders as <1%, never raw 0%.
    drill_output = StringIO()
    drill_console = Console(
        file=drill_output, width=120, force_terminal=False, color_system=None
    )
    drill_console.print(render_usage_stats(drilldown, ctx))
    assert "<1% left" in drill_output.getvalue()

    markdown = render_usage_stats_markdown(
        drilldown,
        command_line="sase stats usage -p claude",
        versions={"sase": "0.19.0", "sase_core": "0.44.2"},
        ctx=ctx,
    )
    assert "99.6%" in markdown
    assert "1h 1,910%/day" in markdown
    assert "1700000000" not in markdown

    envelope = usage_stats_envelope(drilldown)
    assert envelope["schema"] == USAGE_STATS_SCHEMA
    assert envelope["data"] is drilldown.data
