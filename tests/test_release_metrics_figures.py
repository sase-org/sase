"""Fixture histories produce known metric figures and n/a empty samples."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests._release_metrics_helpers import (
    inventory,
    metrics_fixture,  # registers the metrics fixture
)


def _time(now: datetime, *, days: int = 0, hours: int = 0) -> str:
    return (now + timedelta(days=days, hours=hours)).isoformat().replace("+00:00", "Z")


def test_all_figures_have_known_fixture_values_and_explicit_denominators(
    metrics,
) -> None:
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=UTC)
    start = now - timedelta(days=28)
    sha_a = "a" * 40
    sha_b = "b" * 40
    releases = [
        {
            "version": "1.0.0",
            "confirmed_at": _time(now, days=-20),
            "yanked": True,
            "notes": "",
        },
        {
            "version": "1.1.0",
            "confirmed_at": _time(now, days=-10),
            "yanked": False,
            "notes": "Fixes 1.0.0 and corrects its regression",
        },
    ]
    snapshot = {
        "commits": [
            {
                "sha": sha_a,
                "committed_at": _time(now, days=-22),
                "parents": ["1" * 40],
            },
            {
                "sha": sha_b,
                "committed_at": _time(now, days=-12),
                "parents": [sha_a],
            },
        ],
        "green_by_sha": {
            sha_a: {"release_green": True},
            sha_b: {"release_green": True},
        },
        "release_commits": [
            {
                "published_at": _time(now, days=-20),
                "commits": [
                    {
                        "sha": sha_a,
                        "committed_at": _time(now, days=-22, hours=0),
                    }
                ],
            },
            {
                "published_at": _time(now, days=-10),
                "commits": [
                    {
                        "sha": sha_b,
                        "committed_at": _time(now, days=-12),
                    }
                ],
            },
        ],
        "confirmed_releases": releases,
        "github_releases": [
            {
                "tag": "v1.2.0",
                "created_at": _time(now, days=-5),
                "assets": [{"kind": "abandoned"}],
            }
        ],
        "tags": [
            {
                "name": "v1.3.0",
                "committed_at": _time(now, days=-4),
            }
        ],
        "pypi_sase_files": [
            {"version": "1.0.0", "yanked": True},
            {"version": "1.1.0", "yanked": False},
        ],
        "issues": [
            {
                "family": "INSTALL_BROKEN",
                "title": "INSTALL_BROKEN for 1.0.0",
                "opened_at": _time(now, days=-19),
            }
        ],
        "core_lag_seconds": 3600,
        "core_lag_intervals": 1,
    }
    report = metrics.calculate_metrics(
        snapshot, inventory=inventory(), now=now, window_days=28
    )
    figures = report["metrics"]
    assert figures["days_since_last_confirmed_release"]["value"] == pytest.approx(10.0)
    assert figures["landing_to_pypi_lead_time"]["p50"] == pytest.approx(48.0)
    assert figures["landing_to_pypi_lead_time"]["p90"] == pytest.approx(48.0)
    assert figures["time_to_release_green"]["target_hours"] == 6
    assert figures["core_lag_hours"]["value"] == pytest.approx(1.0)
    assert figures["burned_versions_per_week"]["value"] == pytest.approx(0.5)
    assert figures["change_fail_rate"]["percent"] == pytest.approx(50.0)
    assert figures["change_fail_rate"]["numerator"] == 1
    for figure in figures.values():
        assert "numerator" in figure
        assert "denominator" in figure
        assert figure["window"]["start"] == start.isoformat().replace("+00:00", "Z")
        assert figure["window"]["end"] == now.isoformat().replace("+00:00", "Z")


def test_empty_samples_render_as_na_instead_of_zero_percent(metrics) -> None:
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=UTC)
    report = metrics.calculate_metrics(
        {
            "commits": [],
            "release_commits": [],
            "green_by_sha": {},
            "confirmed_releases": [],
            "github_releases": [],
            "tags": [],
            "pypi_sase_files": [],
            "issues": [],
        },
        inventory=inventory(),
        now=now,
        window_days=28,
    )
    for name in (
        "days_since_last_confirmed_release",
        "landing_to_pypi_lead_time",
        "time_to_release_green",
        "change_fail_rate",
    ):
        assert report["metrics"][name]["display"] == "n/a (0 of 0)"
    assert report["metrics"]["change_fail_rate"]["percent"] is None
    rendered = metrics.render_markdown(report)
    assert "n/a (0 of 0)" in rendered
