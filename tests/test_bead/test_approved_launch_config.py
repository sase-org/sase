"""Approved-launch config accessor tests."""

from __future__ import annotations

import pytest

from sase.bead import config as bead_config


@pytest.fixture
def _isolated_config(monkeypatch: pytest.MonkeyPatch):
    """Run config reads against a caller-supplied merged mapping."""
    merged: dict = {}

    def _merged() -> dict:
        return merged

    monkeypatch.setattr(bead_config, "load_merged_config", _merged)
    return merged


def test_approved_launch_defaults_when_missing(_isolated_config) -> None:
    assert bead_config.get_approved_launch_daily_cap() == 12
    assert bead_config.get_approved_launch_tick_cap() == 5
    assert bead_config.get_approved_launch_unreviewed_hold() == 8
    assert bead_config.get_approved_launch_report_max_age_seconds() == 600


def test_approved_launch_reads_configured_values(_isolated_config) -> None:
    _isolated_config["bead"] = {
        "approved_launch": {
            "daily_cap": 3,
            "tick_cap": 2,
            "unreviewed_hold": 4,
            "report_max_age": "1m",
        }
    }
    assert bead_config.get_approved_launch_daily_cap() == 3
    assert bead_config.get_approved_launch_tick_cap() == 2
    assert bead_config.get_approved_launch_unreviewed_hold() == 4
    assert bead_config.get_approved_launch_report_max_age_seconds() == 60


def test_approved_launch_report_max_age_accepts_durations(
    _isolated_config,
) -> None:
    section = _isolated_config.setdefault("bead", {}).setdefault("approved_launch", {})
    for raw, expected in (
        (600, 600),
        ("600", 600),
        ("600s", 600),
        ("10m", 600),
        ("1h", 3600),
        ("1.5m", 90),
    ):
        section["report_max_age"] = raw
        assert bead_config.get_approved_launch_report_max_age_seconds() == expected


@pytest.mark.parametrize("raw", [0, -5, True, "soon", "", "m", None, [60]])
def test_approved_launch_report_max_age_fails_open(_isolated_config, raw) -> None:
    _isolated_config["bead"] = {"approved_launch": {"report_max_age": raw}}
    assert bead_config.get_approved_launch_report_max_age_seconds() == 600


@pytest.mark.parametrize("raw", [0, -1, True, "many", None, 2.5])
def test_approved_launch_counts_fail_open(_isolated_config, raw) -> None:
    _isolated_config["bead"] = {
        "approved_launch": {
            "daily_cap": raw,
            "tick_cap": raw,
            "unreviewed_hold": raw,
        }
    }
    assert bead_config.get_approved_launch_daily_cap() == 12
    assert bead_config.get_approved_launch_tick_cap() == 5
    assert bead_config.get_approved_launch_unreviewed_hold() == 8


def test_approved_launch_ignores_non_mapping_sections(_isolated_config) -> None:
    _isolated_config["bead"] = {"approved_launch": [1, 2]}
    assert bead_config.get_approved_launch_daily_cap() == 12
    _isolated_config["bead"] = "nope"
    assert bead_config.get_approved_launch_tick_cap() == 5
