"""Deterministic Usage-tab view models for ACE PNG snapshots."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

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
from tests.stats._usage_history_fixtures import (
    CLAUDE_WEEKLY,
    CODEX_WEEKLY,
    HOUR,
    Period,
    history_window,
    session_periods,
)
from tests.stats._usage_render_fixtures import usage_burn


def _window(
    periods: tuple[Period, ...],
    *,
    key: str,
    label: str,
    cold_start: bool,
    **outlook: Any,
) -> dict[str, Any]:
    """Return one window that ends at the pinned clock."""
    window = history_window(
        () if cold_start else periods,
        key=key,
        label=label,
        now_ts=_STATISTICS_NOW,
        **outlook,
    )
    if cold_start:
        # The live snapshot still knows the level before any history exists.
        used = periods[-1][-1][1]
        window["current"].update(used_percent=used, remaining_percent=100.0 - used)
        window["burn"] = usage_burn("unknown", now_ts=_STATISTICS_NOW, rates=())
    return window


def populated_usage_stats(
    selected_range: StatsRange = _STATISTICS_RANGE,
    *,
    drilldown_provider: str | None = None,
    cold_start: bool = False,
) -> UsageStatsView:
    """Deterministic multi-provider Usage report for ACE PNG snapshots."""

    def provider(
        name: str, plan: str, headline: str, *windows: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "provider": name,
            "plan": plan,
            "headline_window_key": headline,
            "has_live_snapshot": True,
            "has_history": not cold_start,
            "windows": list(windows),
            "events": [],
        }

    agy = provider(
        "agy",
        "AI Ultra",
        "gemini-weekly",
        _window(
            (((-107.0, 45.0), (-60.0, 70.0), (0.0, 72.0)),),
            key="gemini-weekly",
            label="Gemini weekly",
            cold_start=cold_start,
            state="idle",
            resets_in=36.0,
            # The machine was off for half a day.
            silent=((-52.0, -40.0),),
        ),
        _window(
            session_periods(20, used=86.0),
            key="gemini-5h",
            label="Gemini 5h",
            cold_start=cold_start,
            period_kind="session",
            state="runs_out",
            empty_in=1.0,
            resets_in=2.5,
        ),
        _window(
            (((-107.0, 12.0), (0.0, 35.0)),),
            key="3p-weekly",
            label="3P weekly",
            cold_start=cold_start,
        ),
        _window(
            session_periods(20, used=18.0),
            key="3p-5h",
            label="3P 5h",
            cold_start=cold_start,
            period_kind="session",
            resets_in=2.5,
        ),
    )
    claude_weekly = _window(
        CLAUDE_WEEKLY,
        key="weekly",
        label="Weekly all-model",
        cold_start=cold_start,
        state="runs_out",
        empty_in=50.0,
        resets_in=94.5,
    )
    if not cold_start:
        claude_weekly["low_neighbours"] = [
            {
                "observed_at": _STATISTICS_NOW + hours * HOUR,
                "used_percent": used,
                "remaining_percent": 100.0 - used,
                "source": "probe",
                "role": role,
                "roles": [role],
            }
            for hours, used, role in (
                (-74.0, 100.0, "preceding"),
                (-73.6, 100.0, "low"),
                (-73.5, 0.0, "recovery"),
            )
        ]
    claude = provider(
        "claude",
        "Claude Max",
        "weekly",
        claude_weekly,
        _window(
            session_periods(20, used=42.0),
            key="session",
            label="5-hour session",
            cold_start=cold_start,
            period_kind="session",
            resets_in=2.5,
        ),
    )
    codex = provider(
        "codex",
        "ChatGPT Pro",
        "weekly",
        _window(
            CODEX_WEEKLY,
            key="weekly",
            label="Weekly all-model",
            cold_start=cold_start,
            resets_in=92.5,
            used_at_reset=78.0,
        ),
    )
    muse = provider(
        "muse",
        "Muse Dev",
        "weekly",
        _window(
            (((-90.0, 2.0), (0.0, 12.0)),),
            key="weekly",
            label="Weekly all-model",
            cold_start=cold_start,
            state="unknown",
            resets_in=118.0,
        ),
        _window(
            session_periods(18, used=10.0),
            key="session",
            label="5-hour session",
            cold_start=cold_start,
            period_kind="session",
            resets_in=2.5,
        ),
    )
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
                "provider": "agy",
                "window_key": "gemini-5h",
                "remaining_percent": 14.0,
            },
            "lowest_in_range": {}
            if cold_start
            else {
                "provider": "claude",
                "window_key": "weekly",
                "low_remaining_percent": 0.0,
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
