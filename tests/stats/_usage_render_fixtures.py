"""Small deterministic Usage report used by renderer and CLI tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sase._project_display_snapshot import ProjectDisplaySnapshot
from sase.stats.ranges import StatsRange
from sase.stats.usage.models import UsageStatsQuery, UsageStatsView


def _variant_bins(bins: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "step_seconds": 1000.0,
        "sampled_bins": len(
            [b for b in bins if b.get("peak_used_percent") is not None]
        ),
        "total_bins": len(bins),
        "bins": [dict(b) for b in bins],
    }


def usage_window(key: str = "weekly") -> dict[str, Any]:
    bins = [
        {
            "start_ts": 1_700_000_000.0,
            "end_ts": 1_700_001_000.0,
            "peak_used_percent": 20.0,
            "reset_count": 0,
        },
        {
            "start_ts": 1_700_001_000.0,
            "end_ts": 1_700_002_000.0,
            "peak_used_percent": None,
            "reset_count": 0,
        },
        {
            "start_ts": 1_700_002_000.0,
            "end_ts": 1_700_003_000.0,
            "peak_used_percent": 100.0,
            "reset_count": 1,
            "exhausted": True,
        },
        {
            "start_ts": 1_700_003_000.0,
            "end_ts": 1_700_004_000.0,
            "peak_used_percent": 40.0,
            "reset_count": 0,
        },
    ]
    return {
        "key": key,
        "label": "Weekly all-model",
        "weekly_all": True,
        "period_kind": "weekly",
        "current": {
            "used_percent": 99.5,
            "remaining_percent": 0.5,
            "observed_at": 1_700_004_000.0,
        },
        "range_stats": {
            "low_remaining_percent": 0.0,
            "low_observed_at": 1_700_002_000.0,
            "peak_used_percent": 100.0,
            "burned_pp": 50.0,
            "window_equivalents": 0.5,
            "reset_count": 1,
            "cap_hit_count": 1,
            "anomaly_count": 0,
            "sampled_bins": 4,
        },
        "bins": bins,
        "bin_variants": {
            "120": _variant_bins(bins),
            "60": _variant_bins(bins),
            "30": _variant_bins(bins),
            "15": _variant_bins(bins),
        },
        "cycles": [
            {
                "active": True,
                "cycle_start_ts": 1_700_000_000.0,
                "peak_used_percent": 100.0,
                "burned_pp": 50.0,
                "reset_kind": "scheduled",
            }
        ],
        "low_neighbours": [
            {
                "observed_at": 1_700_002_000.0,
                "used_percent": 100.0,
                "remaining_percent": 0.0,
                "source": "probe",
                "role": "low",
                "roles": ["low"],
            }
        ],
        "pace": {
            "state": "depleting",
            "classification": "depleting",
            "pp_per_day": 12.0,
            "projected_exhaustion_ts": 1_700_050_000.0,
        },
    }


def usage_view(*, drilldown: bool = False) -> UsageStatsView:
    window = usage_window()
    provider = {
        "provider": "claude",
        "has_live_snapshot": True,
        "has_history": True,
        "headline_window_key": "weekly",
        "windows": [window],
        "events": [],
    }
    query = UsageStatsQuery(
        range=StatsRange(1_700_000_000, 1_700_060_000, "test", "Last 7 days"),
        providers=("claude",) if drilldown else (),
        group_by="weekly",
        drilldown_provider="claude" if drilldown else None,
    )
    coverage = {
        "store_exists": True,
        "history_days": 90,
        "history_started_ts": 1_699_000_000,
        "selected_earliest_sample_ts": 1_699_000_000,
    }
    summary = {
        "tightest_now": {
            "provider": "claude",
            "window_key": "weekly",
            "remaining_percent": 0.5,
        },
        "lowest_in_range": {
            "provider": "claude",
            "window_key": "weekly",
            "low_remaining_percent": 0.0,
        },
        "fastest_burn": {
            "provider": "claude",
            "window_key": "weekly",
            "burned_pp": 50.0,
            "window_equivalents": 0.5,
        },
        "event_counts": {"cap_hits": 1, "anomalies": 0, "resets": 1},
        "coverage_and_events": {"history_days": 90, "event_count": 1},
    }
    activity = (
        {
            "machine": "athena",
            "totals": {"runs": 4, "completed": 3, "failed": 1},
            "projects": [
                {"key": "sase", "label": "SASE", "runs": 4, "completed": 3, "failed": 1}
            ],
            "tokens": {
                "sase_llm_input_tokens_total": 1200,
                "sase_llm_output_tokens_total": 800,
                "sase_llm_cache_read_tokens_total": 400,
            },
        }
        if drilldown
        else None
    )
    data = {
        "providers": [provider],
        "range": {},
        "coverage": coverage,
        "summary": summary,
        "local_activity": activity,
        "project_filter_applied": False,
    }
    return UsageStatsView(
        query=query,
        providers=(provider,),
        range_info={},
        coverage=coverage,
        summary=summary,
        machine="athena",
        generated_at="2026-01-01T00:00:00+00:00",
        timezone="UTC",
        group_by="weekly",
        drilldown_provider="claude" if drilldown else None,
        local_activity=activity,
        disables={},
        eligible_providers=("claude",),
        history_only_providers=(),
        display_snapshot=ProjectDisplaySnapshot(),
        data=data,
    )


def render_context(width: int = 120, *, unicode: bool = True) -> Any:
    from sase.stats.render.context import RenderContext

    return RenderContext(
        width=width,
        color=False,
        unicode=unicode,
        now=datetime(2026, 1, 1, tzinfo=UTC),
        timezone=UTC,
        machine="athena",
    )
