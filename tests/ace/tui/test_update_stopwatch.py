"""Tests for the updates-badge stopwatch state."""

from __future__ import annotations

from sase.ace._update_runs_model import UpdateRunHistory
from sase.ace.tui.update_stopwatch import (
    RunningUpdate,
    UpdateStopwatch,
    build_clock_pill,
    stopwatch_tooltip_lines,
)


def _history(durations: list[float], profile: str = "p|a") -> UpdateRunHistory:
    return UpdateRunHistory(durations_by_profile={profile: tuple(durations)})


def _run(
    identity: str = "a",
    *,
    started_at: float = 1000.0,
    stage: str = "apply",
    profile: str = "p|a",
    label: str = "comprehensive update",
) -> RunningUpdate:
    return RunningUpdate(
        identity=identity,
        label=label,
        profile=profile,
        stage=stage,
        started_at=started_at,
    )


def test_hold_rule_target_does_not_move_until_passed() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "p|a"))
    sw.observe([_run(started_at=1000.0)], 1000.0)
    first = sw.view(1100.0)
    assert first is not None and first.target == 420.0
    second = sw.view(1200.0)
    assert second is not None and second.target == 420.0
    assert second.expected_finish_at == first.expected_finish_at


def test_overtime_keeps_deadline_when_gates_fail() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "p|a"))
    sw.observe([_run(started_at=1000.0)], 1000.0)
    on_track = sw.view(1100.0)
    assert on_track is not None and on_track.reason == "ok"
    # Past the 1420 deadline with history that now reports too_few.
    sw.set_history(_history([], "p|a"))
    late = sw.view(1500.0)
    assert late is not None
    assert late.reason == "overtime"
    assert late.target == 420.0


def test_soon_after_expiry_stays_overtime() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "p|a"))
    sw.observe([_run(started_at=1000.0)], 1000.0)
    assert sw.view(1100.0).reason == "ok"  # type: ignore[union-attr]
    sw.set_history(_history([6.0, 7.0, 8.0], "p|a"))
    late = sw.view(1500.0)
    assert late is not None
    assert late.reason == "overtime"


def test_plan_empty_apply_within_grace_bridges() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "comprehensive-update|sase + agent CLIs"))
    sw.observe(
        [_run(identity="plan", stage="plan", profile="update-preview|everything")],
        1000.0,
    )
    assert sw.view(1003.0).reason == "planning"  # type: ignore[union-attr]
    sw.observe([], 1005.0)
    assert sw.view(1005.0) is None
    sw.observe(
        [
            RunningUpdate(
                identity="apply",
                label="comprehensive update",
                profile="comprehensive-update|sase + agent CLIs",
                stage="apply",
                started_at=1005.0,
            )
        ],
        1005.0,
    )
    bridged = sw.view(1005.0)
    assert bridged is not None
    # 5s planning + 372s p75 rounds once to the 420s episode total.
    assert bridged.target == 420.0
    assert bridged.started_at == 1000.0


def test_unrelated_retry_inside_grace_starts_fresh() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "p|a"))
    sw.observe([_run(identity="old")], 1000.0)
    assert sw.view(1002.0) is not None
    sw.observe([], 1003.0)
    sw.observe([_run(identity="new", started_at=1004.0)], 1004.0)
    fresh = sw.view(1004.0)
    assert fresh is not None
    # New unrelated run inside the grace still starts fresh because the
    # previous episode had no plan stage to bridge from.
    assert fresh.started_at == 1004.0


def test_longer_gap_starts_fresh() -> None:
    sw = UpdateStopwatch()
    sw.observe([_run(stage="plan", profile="update-preview|everything")], 1000.0)
    sw.observe([], 1000.0)
    sw.observe([_run(started_at=1020.0)], 1020.0)
    assert sw.view(1020.0).started_at == 1020.0  # type: ignore[union-attr]


def test_reused_proc_id_with_new_start_rekeys() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "p|a"))
    sw.observe([_run(identity="dup", started_at=1000.0)], 1000.0)
    first = sw.view(1100.0)
    assert first is not None
    # The lane never went empty, so the episode origin stays while the held
    # key rekeys on (identity, start, profile) and adopts a later deadline.
    sw.observe([_run(identity="dup", started_at=2000.0)], 2000.0)
    second = sw.view(2000.0)
    assert second is not None
    assert second.started_at == 1000.0
    assert second.target == 1380.0


def test_planning_loading_and_missing_targets() -> None:
    sw = UpdateStopwatch()
    sw.observe([_run(stage="plan", profile="x|y")], 1000.0)
    assert sw.view(1005.0).reason == "planning"  # type: ignore[union-attr]

    sw2 = UpdateStopwatch()
    sw2.observe([_run()], 1000.0)
    assert sw2.view(1005.0).reason == "loading"  # type: ignore[union-attr]

    sw3 = UpdateStopwatch()
    sw3.set_history(_history([], "p|a"))
    sw3.observe([_run()], 1000.0)
    assert sw3.view(1007.0).reason == "too_few"  # type: ignore[union-attr]


def test_mixed_runs_missing_target_explains_blocker() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "good"))
    sw.observe(
        [
            _run(identity="good", profile="good"),
            _run(identity="thin", profile="thin"),
        ],
        1000.0,
    )
    view = sw.view(1010.0)
    assert view is not None
    assert view.target is None
    assert view.reason in ("too_few", "too_varied", "soon")


def test_earlier_overdue_does_not_force_overtime() -> None:
    sw = UpdateStopwatch()
    sw.set_history(
        UpdateRunHistory(
            durations_by_profile={"early": (200.0,) * 20, "late": (500.0,) * 20}
        )
    )
    sw.observe(
        [
            _run(identity="early", profile="early", started_at=1000.0),
            _run(identity="late", profile="late", started_at=1100.0),
        ],
        1000.0,
    )
    early_view = sw.view(1100.0)
    assert early_view is not None and early_view.reason == "ok"
    # Early deadline is 1240, late deadline is 1600; at 1300 the early run is
    # past its held deadline but the episode follows the latest deadline.
    view = sw.view(1300.0)
    assert view is not None
    assert view.reason == "ok"
    assert view.overtime is False
    assert view.expected_finish_at == 1600.0


def test_chosen_format_and_fill() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "p|a"))
    sw.observe([_run(started_at=1000.0)], 1000.0)
    empty = sw.view(1000.0)
    assert empty is not None
    assert build_clock_pill(empty).plain == " 0:00 / ~7m "
    mid = sw.view(1000.0 + 168.0)
    assert mid is not None
    assert build_clock_pill(mid).plain == " 2:48 / ~7m "
    assert 0.39 < mid.fraction < 0.41
    late = sw.view(1500.0)
    assert late is not None
    assert late.reason == "overtime"
    assert build_clock_pill(late).plain == " 8:20 / ~7m "
    assert late.fraction == 1.0


def test_three_second_planning_plus_p75_example() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "comprehensive-update|sase + agent CLIs"))
    sw.observe(
        [_run(identity="plan", stage="plan", profile="update-preview|everything")],
        1000.0,
    )
    sw.observe([], 1003.0)
    sw.observe(
        [
            RunningUpdate(
                identity="apply",
                label="comprehensive update",
                profile="comprehensive-update|sase + agent CLIs",
                stage="apply",
                started_at=1003.0,
            )
        ],
        1003.0,
    )
    view = sw.view(1003.0)
    assert view is not None
    assert view.target == 420.0


def test_tooltip_lines_for_states() -> None:
    sw = UpdateStopwatch()
    sw.set_history(_history([372.0] * 20, "p|a"))
    sw.observe([_run(started_at=1000.0)], 1000.0)
    view = sw.view(1134.0)
    assert view is not None
    running, state = stopwatch_tooltip_lines(view)
    assert running.startswith("Running 2m14s")
    assert "based on 20 similar installs" in state
