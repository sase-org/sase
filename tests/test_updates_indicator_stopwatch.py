"""Elapsed-time and estimate stopwatch tests for the UpdatesAvailableIndicator."""

from __future__ import annotations

import pytest

from sase.ace.tui.widgets.updates_indicator import UpdatesAvailableIndicator
from tests._updates_indicator_helpers import make_running_update


def _indicator_with_clock(now: float) -> UpdatesAvailableIndicator:
    indicator = UpdatesAvailableIndicator(clock=lambda: now)
    return indicator


def test_stopwatch_planning_renders_elapsed_without_total() -> None:
    indicator = _indicator_with_clock(1003.0)
    indicator.set_running(
        (
            make_running_update(
                stage="plan", profile="update-preview|everything", started_at=1000.0
            ),
        )
    )

    assert indicator.gear_state == "updating"
    assert "0:03" in indicator._body.plain
    assert "/ ~" not in indicator._body.plain
    assert "Planning the update" in str(indicator.tooltip)


def test_stopwatch_loading_renders_elapsed_without_total() -> None:
    indicator = _indicator_with_clock(1007.0)
    indicator.set_running((make_running_update(started_at=1000.0),))

    assert "0:07" in indicator._body.plain
    assert "/ ~" not in indicator._body.plain
    assert "Loading this machine's update history" in str(indicator.tooltip)


def test_stopwatch_on_track_renders_total_and_partial_fill() -> None:
    from sase.ace._update_runs_model import UpdateRunHistory

    indicator = _indicator_with_clock(1134.0)
    indicator.set_running((make_running_update(started_at=1000.0),))
    indicator.set_run_history(
        UpdateRunHistory(
            durations_by_profile={
                "comprehensive-update|sase + agent CLIs": (372.0,) * 20
            }
        )
    )

    assert indicator._body.plain == " ⚙  2:14 / ~7m "
    tooltip = str(indicator.tooltip)
    assert "Update in progress: comprehensive update" in tooltip
    assert "Running 2m14s" in tooltip
    assert "based on 20 similar installs on this machine" in tooltip


def test_stopwatch_overtime_renders_solid_pill() -> None:
    from sase.ace._update_runs_model import UpdateRunHistory

    now = [1100.0]
    indicator = UpdatesAvailableIndicator(clock=lambda: now[0])
    indicator.set_running((make_running_update(started_at=1000.0),))
    indicator.set_run_history(
        UpdateRunHistory(
            durations_by_profile={
                "comprehensive-update|sase + agent CLIs": (372.0,) * 20
            }
        )
    )
    assert "/ ~7m" in indicator._body.plain

    now[0] = 1500.0
    indicator._on_stopwatch_tick()

    assert indicator._body.plain == " ⚙  8:20 / ~7m "
    assert "Taking longer than the ~7m estimate" in str(indicator.tooltip)


def test_stopwatch_tooltip_per_state_lines() -> None:
    from sase.ace._update_runs_model import UpdateRunHistory

    indicator = _indicator_with_clock(1007.0)
    indicator.set_running((make_running_update(started_at=1000.0),))
    indicator.set_run_history(UpdateRunHistory(durations_by_profile={}))
    assert "Need 3 to estimate" in str(indicator.tooltip)

    indicator.set_run_history(
        UpdateRunHistory(
            durations_by_profile={
                "comprehensive-update|sase + agent CLIs": (10.0, 11.0, 50.0, 51.0)
            }
        )
    )
    # Re-observe with fresh history: clear and re-set running to re-evaluate.
    indicator.set_running(())
    indicator.set_running((make_running_update(started_at=1000.0),))
    indicator.set_run_history(
        UpdateRunHistory(
            durations_by_profile={
                "comprehensive-update|sase + agent CLIs": (10.0, 11.0, 50.0, 51.0)
            }
        )
    )
    assert "vary too much to predict" in str(indicator.tooltip)


def test_stopwatch_no_io_on_tick_and_history_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    from pathlib import Path as _Path

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("indicator tick must stay in-memory")

    monkeypatch.setattr(_Path, "read_text", _fail)
    monkeypatch.setattr(subprocess, "run", _fail)

    indicator = _indicator_with_clock(1007.0)
    indicator.set_running((make_running_update(started_at=1000.0),))
    indicator._on_stopwatch_tick()

    assert "0:07" in indicator._body.plain
    # History is only set explicitly; ticks never pull it.


def test_stopwatch_restarts_at_zero_for_next_update() -> None:
    now = [1000.0]
    indicator = UpdatesAvailableIndicator(clock=lambda: now[0])
    indicator.set_running(
        (
            make_running_update(
                stage="plan", profile="update-preview|everything", started_at=1000.0
            ),
        )
    )

    now[0] = 1022.0
    indicator.set_running(())

    now[0] = 2400.0
    indicator.set_running(
        (
            make_running_update(
                identity="run-2",
                stage="plan",
                profile="update-preview|everything",
                started_at=2400.0,
            ),
        )
    )

    assert "0:00" in indicator._body.plain
    assert indicator._stopwatch_view is not None
    assert indicator._stopwatch_view.started_at == 2400.0
    assert "Running 0s" in str(indicator.tooltip)

    now[0] = 2407.0
    indicator._on_stopwatch_tick()
    assert "0:07" in indicator._body.plain


def test_stopwatch_plan_then_apply_within_grace_shares_one_clock() -> None:
    now = [1000.0]
    indicator = UpdatesAvailableIndicator(clock=lambda: now[0])
    indicator.set_running(
        (
            make_running_update(
                stage="plan", profile="update-preview|everything", started_at=1000.0
            ),
        )
    )

    now[0] = 1004.0
    indicator.set_running(())

    now[0] = 1005.0
    indicator.set_running(
        (make_running_update(identity="run-apply", started_at=1005.0),)
    )

    assert indicator._stopwatch_view is not None
    assert indicator._stopwatch_view.started_at == 1000.0


def test_stopwatch_does_not_carry_estimate_into_next_update() -> None:
    from sase.ace._update_runs_model import UpdateRunHistory

    history = UpdateRunHistory(
        durations_by_profile={"comprehensive-update|sase + agent CLIs": (372.0,) * 20}
    )
    now = [1000.0]
    indicator = UpdatesAvailableIndicator(clock=lambda: now[0])
    indicator.set_running((make_running_update(identity="run-a", started_at=1000.0),))
    indicator.set_run_history(history)

    now[0] = 1100.0
    indicator.set_running(())

    now[0] = 5000.0
    indicator.set_running((make_running_update(identity="run-b", started_at=5000.0),))
    indicator.set_run_history(history)

    assert "0:00 / ~7m" in indicator._body.plain
    assert indicator._stopwatch_view is not None
    assert indicator._stopwatch_view.started_at == 5000.0
    assert indicator._stopwatch_view.overtime is False
    assert "Taking longer than" not in str(indicator.tooltip)


async def test_mounting_already_running_starts_tick_and_unmount_stops() -> None:
    from textual.app import App, ComposeResult

    seen: list[str] = []

    class _TestApp(App[None]):
        def compose(self) -> ComposeResult:
            yield UpdatesAvailableIndicator(id="updates-indicator")

    app = _TestApp()
    async with app.run_test() as pilot:
        indicator = pilot.app.query_one("#updates-indicator", UpdatesAvailableIndicator)
        indicator._clock = lambda: 1007.0
        indicator.set_running((make_running_update(started_at=1000.0),))
        await pilot.pause()
        assert indicator._stopwatch_timer is not None
        seen.append("started")

        indicator.set_running(())
        await pilot.pause()
        assert indicator._stopwatch_timer is None
        seen.append("stopped")

    assert seen == ["started", "stopped"]
