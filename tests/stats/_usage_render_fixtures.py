"""Small deterministic Usage report used by renderer and CLI tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from sase._project_display_snapshot import ProjectDisplaySnapshot
from sase.stats.ranges import StatsRange
from sase.stats.usage.models import UsageStatsQuery, UsageStatsView


BURN_NOW = datetime(2026, 1, 1, tzinfo=UTC).timestamp()
BURN_RATES: dict[str, tuple[tuple[float, float | None, bool], ...]] = {
    # (period hours, percent per day, coarse)
    "used_up": ((1, 0.0, False), (6, 0.0, False), (24, 40.0, False), (96, 25, False)),
    "idle": ((1, 0.0, False), (6, 0.0, False), (24, 33.0, False), (96, 10.6, False)),
    "runs_out": (
        (1, 24.0, True),
        (6, 16.0, False),
        (24, 19.0, False),
        (96, 9.1, False),
    ),
    "lasts": ((1, 0.0, False), (6, 8.0, False), (24, 11.0, False), (96, 13.0, False)),
    "unknown": (
        (1, None, False),
        (6, None, False),
        (24, None, False),
        (96, None, False),
    ),
}


def usage_burn(
    state: str = "runs_out",
    *,
    now_ts: float = BURN_NOW,
    rates: tuple[tuple[float, float | None, bool], ...] | None = None,
) -> dict[str, Any]:
    """Return one core-shaped ``burn`` wire for a verdict, resetting in 4 days."""
    sustainable = {"used_up": 0.0, "unknown": None}.get(state, 14.0)
    reset_ts = None if state == "unknown" else now_ts + 4 * 86_400.0
    empty_ts = {"runs_out": now_ts + 3.4 * 86_400.0, "idle": now_ts + 2.6 * 3_600.0}
    projected = state in {"idle", "runs_out", "lasts"}
    return {
        "rates": [
            {
                "period_seconds": hours * 3_600.0,
                "observed_seconds": None if rate is None else hours * 3_600.0,
                "burned_percent": None if rate is None else rate * hours / 24,
                "percent_per_day": rate,
                "coarse": coarse,
                "budget_ratio": (
                    rate / sustainable if sustainable and rate is not None else None
                ),
            }
            for hours, rate, coarse in (BURN_RATES[state] if rates is None else rates)
        ],
        "sustainable_percent_per_day": sustainable,
        "outlook": {
            "state": state,
            "basis_period_seconds": 86_400.0 if projected else None,
            "projected_exhaustion_ts": empty_ts.get(state),
            "projected_used_at_reset": (
                (57.0 if state == "lasts" else 100.0) if projected else None
            ),
            "reset_ts": reset_ts,
            "idle_seconds": 8 * 3_600.0 if state == "idle" else None,
        },
    }


def past_usage_burn(hours: float = 720.0, rate: float = 13.0) -> dict[str, Any]:
    """Return the ``burn`` wire of a range that ended in the past."""
    burn = usage_burn("unknown", rates=((hours, rate, False),))
    return {**burn, "outlook": None}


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
                "cycle_start_ts": 1_700_000_000.0,
                "start_used_percent": 20.0,
                "peak_used_percent": 100.0,
                "end_used_percent": 99.5,
                "burned_pp": 50.0,
                "reset_kind": "active",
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
        "burn": usage_burn(),
    }


def burn_view(burns: dict[str, dict[str, Any] | None]) -> UsageStatsView:
    """Return an Overview with one provider per named ``burn`` wire."""
    providers = []
    for name, burn in burns.items():
        window = {**usage_window(), "burn": burn}
        if burn is None:
            del window["burn"]
        providers.append(
            {
                "provider": name,
                "has_history": True,
                "headline_window_key": "weekly",
                "windows": [window],
                "events": [],
            }
        )
    return replace(usage_view(), providers=tuple(providers))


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
