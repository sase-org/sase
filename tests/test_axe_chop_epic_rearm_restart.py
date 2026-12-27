"""``epic_rearm`` never competes with a restart that brings agents back itself.

The waiters, the bead store, the restart state and both core rules are real. Only
claim submission and the clock are faked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.bead.epic_rearm import check_rearm_guard
from sase.bead.recovery_submit import RecoveryGuardError
from sase.reboot.store import RebootStore
from sase.scripts._epic_rearm_state import STATE_FILENAME, read_state
from tests._axe_chop_wait_checks_helpers import (
    RearmEpic,
    make_reboot_killed_epic_waiters,
)
from tests._epic_rearm_job_helpers import (
    FakeLaunches,
    arm_and_run,
    install_launches,
    rearm_notices,
    run_pass,
)
from tests.test_bead._epic_rearm_helpers import BOOT_NOW, write_slot
from tests.test_bead._restart_helpers import (
    CANCELED,
    DAMAGED,
    LEGACY,
    ON_HOLD,
    RETURNS,
    STOPPED,
    WORKING,
    Decision,
    Restart,
)

type Waiters = tuple[RearmEpic, Path, Path]


@pytest.fixture
def waiters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[RearmEpic, Path, Path]:
    """An epic whose phase and land agent were waiting when the machine went down."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return make_reboot_killed_epic_waiters(tmp_path, monkeypatch)


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> FakeLaunches:
    return install_launches(monkeypatch)


def _assert_refused(epic: RearmEpic, reason: str) -> None:
    with pytest.raises(RecoveryGuardError, match=reason):
        check_rearm_guard(epic.project, epic.epic_id, BOOT_NOW)


@pytest.mark.parametrize("noted", [False, True], ids=["boot-not-noted", "searching"])
def test_an_unfinished_search_defers_the_epic_and_spends_nothing(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    noted: bool,
) -> None:
    epic, _phase, _land = waiters
    Restart(monkeypatch, noted=noted)
    state_dir = tmp_path / "state"

    results = [arm_and_run(state_dir), *(run_pass(state_dir) for _ in range(12))]

    assert launches.calls == [] and rearm_notices() == []
    assert {result.counters["epic_restart_active"] for result in results} == {1}
    assert {result.counters["deferred"] for result in results} == {1}
    state = read_state(state_dir / STATE_FILENAME)
    assert state.settled == {} and state.deferrals == {}
    _assert_refused(epic, "restart_active")


def test_only_legacy_waiters_relaunch_once_the_restart_is_over(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    epic, phase, land = waiters
    restart = Restart(monkeypatch)
    restart.decide({phase: LEGACY, land: LEGACY}, epic_id=epic.epic_id)
    state_dir = tmp_path / "state"

    assert arm_and_run(state_dir).counters["epic_restart_active"] == 1
    _assert_refused(epic, "restart_active")
    assert launches.calls == []

    restart.settle()
    assert run_pass(state_dir).counters["submitted"] == 1
    assert launches.calls == [(epic.project, epic.epic_id, BOOT_NOW)]
    assert check_rearm_guard(epic.project, epic.epic_id, BOOT_NOW).action == "rearm"


@pytest.mark.parametrize(
    "decision",
    [RETURNS, DAMAGED, STOPPED, CANCELED, WORKING, ON_HOLD],
    ids=["back", "damaged", "stopped", "canceled", "working", "on-hold"],
)
def test_one_agent_that_the_restart_dealt_with_keeps_the_whole_epic(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    decision: Decision,
) -> None:
    epic, phase, land = waiters
    restart = Restart(monkeypatch)
    restart.decide({phase: decision, land: LEGACY}, epic_id=epic.epic_id)
    if decision is RETURNS:
        restart.bring_back(phase)
    restart.settle()
    state_dir = tmp_path / "state"

    first = arm_and_run(state_dir)
    second = run_pass(state_dir)

    assert launches.calls == [] and rearm_notices() == []
    assert first.counters["epic_left_to_restart"] == 1
    assert second.counters["settled"] == 1
    # Even a job that lost its own state knows, and so does a late proc.
    assert arm_and_run(tmp_path / "other").counters["epic_left_to_restart"] == 1
    _assert_refused(epic, "left_to_restart")


def test_an_agent_that_is_back_at_work_is_no_reason_for_a_notice(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    epic, phase, land = waiters
    restart = Restart(monkeypatch)
    write_slot(
        epic.home,
        f"{epic.epic_id}.9",
        epic_id=epic.epic_id,
        waiting=False,
        alive=True,
    )
    restart.decide({phase: RETURNS, land: RETURNS}, epic_id=epic.epic_id)

    arm_and_run(tmp_path / "state")

    assert launches.calls == [] and rearm_notices() == []


def test_a_session_member_of_the_epic_counts(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    epic, phase, land = waiters
    member = write_slot(epic.home, f"{epic.phase_id}--code", epic_id=epic.epic_id)
    restart = Restart(monkeypatch)
    restart.decide({phase: LEGACY, land: LEGACY, member: WORKING}, epic_id=epic.epic_id)
    restart.settle()

    result = arm_and_run(tmp_path / "state")

    assert launches.calls == []
    assert result.counters["epic_left_to_restart"] == 1


def test_a_repeated_restart_relaunches_nothing(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    epic, phase, land = waiters
    restart = Restart(monkeypatch, repeated=True)
    state = RebootStore().read()
    assert state is not None and state.record is not None and state.record["repeated"]
    restart.decide({phase: LEGACY, land: LEGACY}, epic_id=epic.epic_id)
    restart.settle()

    assert arm_and_run(tmp_path / "state").counters["epic_left_to_restart"] == 1
    assert launches.calls == []
    _assert_refused(epic, "left_to_restart")


def _switch(monkeypatch: pytest.MonkeyPatch, *, on: bool) -> None:
    monkeypatch.setattr("sase.config.get_reboot_recover_agents", lambda: on)


def test_the_off_switch_covers_the_fallback_and_leaves_no_backlog(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    epic, _phase, _land = waiters
    _switch(monkeypatch, on=False)
    assert arm_and_run(tmp_path / "state").counters["epic_recovery_off"] == 1
    _assert_refused(epic, "recovery_off")

    # The service passes over the boot, and the user turns recovery on again.
    Restart(monkeypatch).decide({}, epic_id=epic.epic_id)
    _switch(monkeypatch, on=True)
    assert arm_and_run(tmp_path / "other").counters["epic_left_to_restart"] == 1
    _assert_refused(epic, "left_to_restart")
    assert launches.calls == []


def test_an_unreadable_restart_state_relaunches_nothing(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    epic, _phase, _land = waiters
    Restart(monkeypatch)
    RebootStore().path.write_text("{", encoding="utf-8")

    assert arm_and_run(tmp_path / "state").counters["epic_restart_active"] == 1
    _assert_refused(epic, "restart_active")
    assert launches.calls == []


def test_a_crash_after_the_restart_still_gets_its_notice(
    waiters: Waiters,
    launches: FakeLaunches,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    epic, phase, land = waiters
    restart = Restart(monkeypatch)
    restart.decide({phase: RETURNS, land: ON_HOLD}, epic_id=epic.epic_id)
    restart.bring_back(phase)
    restart.settle()
    meta: dict[str, Any] = {"suffix": "slot-crashed", "boot": BOOT_NOW}
    write_slot(epic.home, epic.phase_id, epic_id=epic.epic_id, **meta)

    arm_and_run(tmp_path / "state")

    (notice,) = rearm_notices()
    assert notice.dedup_key.startswith(f"rearm-crashed:{epic.project}:")
    assert launches.calls == []
