"""Deterministic Usage-tab view models for ACE PNG snapshots."""

from __future__ import annotations

from datetime import UTC, datetime

from sase.stats.ranges import StatsRange
from sase.stats.usage.models import UsageStatsQuery, UsageStatsView
from tests.ace.tui.visual._ace_config_center_statistics_fixtures import (
    _ENGINE_KEY,
    _PROJECT_DISPLAY_SNAPSHOT,
    _STATISTICS_NOW,
    _STATISTICS_RANGE,
    _WIDGETS_KEY,
)
from tests.stats._project_render_fixtures import MACHINE
from tests.stats._usage_render_fixtures import usage_burn


def _variant_payload(bins: list[dict[str, object]]) -> dict[str, object]:
    return {
        "step_seconds": 1000.0,
        "sampled_bins": sum(1 for b in bins if b.get("peak_used_percent") is not None),
        "total_bins": len(bins),
        "bins": [dict(b) for b in bins],
    }


def _usage_window(
    key: str,
    label: str,
    *,
    used_now: float,
    peak_used: float,
    burned_pp: float,
    series: tuple[float | None, ...],
    period_kind: str = "weekly",
    weekly_all: bool = False,
    headline: bool = False,
    burn_state: str = "lasts",
    pace_kind: str = "depleting",
    pp_per_day: float | None = 14.2,
    cycles: list[dict[str, object]] | None = None,
    low_neighbours: list[dict[str, object]] | None = None,
    cold_start: bool = False,
) -> dict[str, object]:
    step = max(
        1, (_STATISTICS_RANGE.end_ts - _STATISTICS_RANGE.start_ts) // len(series)
    )

    def make_bins(stride: int) -> list[dict[str, object]]:
        if cold_start:
            return []
        out: list[dict[str, object]] = []
        for idx in range(0, len(series), stride):
            chunk = series[idx : idx + stride]
            nums = [v for v in chunk if v is not None]
            peak = max(nums) if nums else None
            out.append(
                {
                    "start_ts": float(_STATISTICS_RANGE.start_ts + idx * step),
                    "end_ts": float(
                        _STATISTICS_RANGE.start_ts
                        + min(len(series), idx + stride) * step
                    ),
                    "peak_used_percent": peak,
                    "reset_count": 1 if peak is not None and peak >= 100.0 else 0,
                    "exhausted": peak is not None and peak >= 100.0,
                }
            )
        return out

    bins_120 = make_bins(1)
    if cold_start:
        remaining = round(max(0.0, 100.0 - used_now), 1)
        low_remaining = remaining
        effective_burned = 0.0
        effective_peak = used_now
        reset_count = 0
        cap_hits = 0
        sampled = 0
    else:
        remaining = round(max(0.0, 100.0 - used_now), 1)
        low_remaining = round(max(0.0, 100.0 - peak_used), 1)
        effective_burned = burned_pp
        effective_peak = peak_used
        reset_count = sum(1 for b in bins_120 if b.get("reset_count"))
        cap_hits = sum(1 for b in bins_120 if b.get("exhausted"))
        sampled = sum(1 for b in bins_120 if b.get("peak_used_percent") is not None)
    pace: dict[str, object] = {"state": pace_kind, "classification": pace_kind}
    if pp_per_day is not None:
        pace["pp_per_day"] = pp_per_day
    return {
        "key": key,
        "label": label,
        "period_kind": period_kind,
        "weekly_all": weekly_all,
        "headline": headline,
        "current": {
            "used_percent": used_now,
            "remaining_percent": remaining,
            "observed_at": float(_STATISTICS_NOW - 120.0),
        },
        "range_stats": {
            "low_remaining_percent": low_remaining,
            "low_observed_at": float(_STATISTICS_NOW - 86_400),
            "peak_used_percent": effective_peak,
            "burned_pp": effective_burned,
            "window_equivalents": round(effective_burned / 100.0, 2),
            "reset_count": reset_count,
            "cap_hit_count": cap_hits,
            "anomaly_count": 0,
            "sampled_bins": sampled,
        },
        "bins": bins_120,
        "bin_variants": {
            "120": _variant_payload(bins_120),
            "60": _variant_payload(make_bins(1)),
            "30": _variant_payload(make_bins(2)),
            "15": _variant_payload(make_bins(2)),
        },
        "cycles": [] if cold_start else (cycles or []),
        "low_neighbours": [] if cold_start else (low_neighbours or []),
        "pace": pace,
        "burn": (
            usage_burn("unknown", now_ts=_STATISTICS_NOW, rates=())
            if cold_start
            else usage_burn(burn_state, now_ts=_STATISTICS_NOW)
        ),
    }


def populated_usage_stats(
    selected_range: StatsRange = _STATISTICS_RANGE,
    *,
    drilldown_provider: str | None = None,
    cold_start: bool = False,
) -> UsageStatsView:
    """Deterministic multi-provider Usage report for ACE PNG snapshots."""
    agy = {
        "provider": "agy",
        "plan": "AI Ultra",
        "headline_window_key": "gemini-weekly",
        "has_live_snapshot": True,
        "has_history": not cold_start,
        "windows": [
            _usage_window(
                "gemini-weekly",
                "Gemini weekly",
                used_now=28.0,
                peak_used=45.0,
                burned_pp=45.0,
                series=(
                    10.0,
                    14.0,
                    18.0,
                    22.0,
                    25.0,
                    28.0,
                    None,
                    35.0,
                    42.0,
                    45.0,
                    20.0,
                    22.0,
                    24.0,
                    26.0,
                    27.0,
                    28.0,
                ),
                period_kind="weekly",
                weekly_all=True,
                headline=True,
                pp_per_day=6.4,
                burn_state="idle",
                cold_start=cold_start,
            ),
            _usage_window(
                "gemini-5h",
                "Gemini 5h",
                used_now=86.0,
                peak_used=92.0,
                burned_pp=92.0,
                series=(
                    15.0,
                    30.0,
                    48.0,
                    70.0,
                    92.0,
                    40.0,
                    55.0,
                    65.0,
                    72.0,
                    80.0,
                    86.0,
                    None,
                    60.0,
                    74.0,
                    82.0,
                    86.0,
                ),
                period_kind="session",
                pp_per_day=18.4,
                burn_state="used_up",
                cold_start=cold_start,
            ),
            _usage_window(
                "3p-weekly",
                "3P weekly",
                used_now=35.0,
                peak_used=50.0,
                burned_pp=50.0,
                series=(
                    12.0,
                    18.0,
                    22.0,
                    28.0,
                    32.0,
                    35.0,
                    40.0,
                    50.0,
                    25.0,
                    28.0,
                    30.0,
                    32.0,
                    33.0,
                    34.0,
                    35.0,
                    35.0,
                ),
                period_kind="weekly",
                pp_per_day=7.1,
                cold_start=cold_start,
            ),
            _usage_window(
                "3p-5h",
                "3P 5h",
                used_now=18.0,
                peak_used=60.0,
                burned_pp=60.0,
                series=(
                    10.0,
                    25.0,
                    40.0,
                    60.0,
                    15.0,
                    18.0,
                    20.0,
                    22.0,
                    14.0,
                    16.0,
                    18.0,
                    20.0,
                    12.0,
                    15.0,
                    17.0,
                    18.0,
                ),
                period_kind="session",
                pp_per_day=9.2,
                cold_start=cold_start,
            ),
        ],
        "events": [],
    }
    claude = {
        "provider": "claude",
        "plan": "Claude Max",
        "headline_window_key": "weekly",
        "has_live_snapshot": True,
        "has_history": not cold_start,
        "windows": [
            _usage_window(
                "weekly",
                "Weekly all-model",
                used_now=99.5,
                peak_used=100.0,
                burned_pp=135.0,
                series=(
                    18.0,
                    34.0,
                    58.0,
                    78.0,
                    94.0,
                    100.0,
                    22.0,
                    40.0,
                    62.0,
                    79.0,
                    88.0,
                    None,
                    93.0,
                    96.0,
                    98.5,
                    99.5,
                ),
                period_kind="weekly",
                weekly_all=True,
                headline=True,
                pp_per_day=19.3,
                burn_state="runs_out",
                cold_start=cold_start,
                cycles=[
                    {
                        "active": True,
                        "cycle_start_ts": float(_STATISTICS_NOW - 4 * 86_400 + 3600.0),
                        "peak_used_percent": 99.5,
                        "burned_pp": 77.5,
                        "reset_kind": "scheduled",
                    },
                    {
                        "active": False,
                        "reset_kind": "scheduled",
                        "cycle_start_ts": float(_STATISTICS_NOW - 7 * 86_400),
                        "peak_used_percent": 100.0,
                        "burned_pp": 57.5,
                        "first_exhausted_ts": float(_STATISTICS_NOW - 5 * 86_400),
                    },
                ],
                low_neighbours=[
                    {
                        "observed_at": float(_STATISTICS_NOW - 5 * 86_400 + 3600.0),
                        "used_percent": 94.0,
                        "remaining_percent": 6.0,
                        "source": "probe",
                        "role": "preceding",
                        "roles": ["preceding"],
                    },
                    {
                        "observed_at": float(_STATISTICS_NOW - 5 * 86_400 + 7200.0),
                        "used_percent": 100.0,
                        "remaining_percent": 0.0,
                        "source": "probe",
                        "role": "low",
                        "roles": ["low"],
                    },
                    {
                        "observed_at": float(_STATISTICS_NOW - 4 * 86_400 + 3600.0),
                        "used_percent": 22.0,
                        "remaining_percent": 78.0,
                        "source": "probe",
                        "role": "recovered",
                        "roles": ["recovered"],
                    },
                ],
            ),
            _usage_window(
                "session",
                "5-hour session",
                used_now=42.0,
                peak_used=88.0,
                burned_pp=110.0,
                series=(
                    20.0,
                    45.0,
                    72.0,
                    88.0,
                    12.0,
                    28.0,
                    40.0,
                    56.0,
                    10.0,
                    24.0,
                    36.0,
                    42.0,
                    18.0,
                    26.0,
                    35.0,
                    42.0,
                ),
                period_kind="session",
                pp_per_day=15.7,
                burn_state="lasts",
                cold_start=cold_start,
            ),
        ],
        "events": [],
    }
    codex = {
        "provider": "codex",
        "plan": "ChatGPT Pro",
        "headline_window_key": "weekly",
        "has_live_snapshot": True,
        "has_history": not cold_start,
        "windows": [
            _usage_window(
                "weekly",
                "Weekly all-model",
                used_now=32.0,
                peak_used=54.0,
                burned_pp=54.0,
                series=(
                    8.0,
                    14.0,
                    22.0,
                    30.0,
                    38.0,
                    44.0,
                    54.0,
                    16.0,
                    20.0,
                    24.0,
                    26.0,
                    28.0,
                    29.0,
                    30.0,
                    31.0,
                    32.0,
                ),
                period_kind="weekly",
                weekly_all=True,
                headline=True,
                pp_per_day=7.7,
                cold_start=cold_start,
            ),
        ],
        "events": [],
    }
    muse = {
        "provider": "muse",
        "plan": "Muse Dev",
        "headline_window_key": "weekly",
        "has_live_snapshot": True,
        "has_history": not cold_start,
        "windows": [
            _usage_window(
                "weekly",
                "Weekly all-model",
                used_now=12.0,
                peak_used=18.0,
                burned_pp=18.0,
                series=(
                    2.0,
                    4.0,
                    6.0,
                    8.0,
                    10.0,
                    12.0,
                    14.0,
                    18.0,
                    8.0,
                    9.0,
                    10.0,
                    11.0,
                    11.0,
                    12.0,
                    12.0,
                    12.0,
                ),
                period_kind="weekly",
                weekly_all=True,
                headline=True,
                pp_per_day=2.6,
                burn_state="unknown",
                cold_start=cold_start,
            ),
            _usage_window(
                "session",
                "5-hour session",
                used_now=10.0,
                peak_used=25.0,
                burned_pp=25.0,
                series=(
                    5.0,
                    10.0,
                    15.0,
                    25.0,
                    5.0,
                    8.0,
                    10.0,
                    12.0,
                    6.0,
                    8.0,
                    9.0,
                    10.0,
                    7.0,
                    8.0,
                    9.0,
                    10.0,
                ),
                period_kind="session",
                pp_per_day=3.5,
                cold_start=cold_start,
            ),
        ],
        "events": [],
    }
    providers = (agy, claude, codex, muse)
    local_activity = (
        {
            "machine": MACHINE,
            "totals": {"runs": 9, "completed": 7, "failed": 2},
            "projects": [
                {
                    "key": _WIDGETS_KEY,
                    "label": "widgets",
                    "runs": 6,
                    "completed": 5,
                    "failed": 1,
                },
                {
                    "key": _ENGINE_KEY,
                    "label": "engine",
                    "runs": 3,
                    "completed": 2,
                    "failed": 1,
                },
            ],
            "tokens": {
                "sase_llm_input_tokens_total": 1_840_200,
                "sase_llm_output_tokens_total": 94_500,
                "sase_llm_cache_read_tokens_total": 1_120_000,
            },
        }
        if drilldown_provider
        else None
    )
    return UsageStatsView(
        query=UsageStatsQuery(
            range=selected_range,
            providers=(drilldown_provider,) if drilldown_provider else (),
            group_by="weekly",
            drilldown_provider=drilldown_provider,
        ),
        providers=providers,
        range_info={},
        coverage={
            "store_exists": not cold_start,
            "history_days": 90,
            "history_started_ts": None if cold_start else _STATISTICS_NOW - 5 * 86_400,
            "selected_earliest_sample_ts": (
                None if cold_start else _STATISTICS_NOW - 5 * 86_400
            ),
        },
        summary={
            "tightest_now": {
                "provider": "claude",
                "window_key": "weekly",
                "remaining_percent": 0.5,
            },
            "lowest_in_range": {
                "provider": "claude",
                "window_key": "weekly",
                "low_remaining_percent": 0.0 if not cold_start else 0.5,
            },
            "fastest_burn": {
                "provider": "claude",
                "window_key": "weekly",
                "burned_pp": 0.0 if cold_start else 135.0,
                "window_equivalents": 0.0 if cold_start else 1.35,
            },
            "event_counts": {"cap_hits": 0, "anomalies": 0, "resets": 0}
            if cold_start
            else {"cap_hits": 1, "anomalies": 0, "resets": 2},
            "coverage_and_events": {
                "history_days": 90,
                "cold_start": cold_start,
                "event_count": 0 if cold_start else 3,
            },
        },
        machine=MACHINE,
        generated_at=datetime.fromtimestamp(_STATISTICS_NOW, UTC).isoformat(),
        timezone="America/New_York",
        group_by="weekly",
        drilldown_provider=drilldown_provider,
        local_activity=local_activity,
        disables={
            "claude": {
                "provider": "claude",
                "mode": "hard",
                "expires_at": float(_STATISTICS_NOW + 3600.0),
            }
        },
        eligible_providers=("agy", "claude", "codex", "muse"),
        history_only_providers=() if cold_start else ("grok",),
        display_snapshot=_PROJECT_DISPLAY_SNAPSHOT,
        data={},
    )
