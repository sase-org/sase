"""``sase bead work`` never relaunches an agent that a restart brings back.

Until such an agent runs again, it looks like any other dead agent: bead work
would delete it and start its phase a second time.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agent._user_kill_intent import write_user_kill_intent
from sase.bead import cli as bead_cli
from sase.bead._recovery_submit_rearm import _rearm_proc_request
from sase.bead.cli_work_cleanup_apply import (
    prepare_selected_bead_work_force_reuse,
    revalidate_bead_work_launch_selection,
)
from sase.bead.cli_work_cleanup_selection import select_bead_work_launch
from sase.bead.cli_work_cleanup_types import BeadWorkSlot
from sase.bead.cli_work_name_cleanup import ForcedReuseCleanupError
from sase.bead.recovery_submit import RecoveryGuardError, check_recovery_close_token
from sase.bead.zombie import load_zombie_report

from ._epic_rearm_helpers import BOOT_NOW, PROJECT, land_name, write_slot
from ._restart_helpers import LEGACY, ON_HOLD, RETURNS, Restart
from .cli_work_helpers import make_args, seed_diamond
from .test_epic_rearm_guard import _route_zombie_ownership_to_disk, _seed_landing_epic
from .test_recovery_cli_launch import (  # noqa: F401 (registers the fixtures)
    _run_proc,
    _Spawns,
    home,
    spawns,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def _write_waiters(home: Path, epic_id: str, names: list[str]) -> list[Path]:  # noqa: F811
    return [
        write_slot(
            home,
            name,
            epic_id=epic_id,
            phase_bead_id=None if name == land_name(epic_id) else name,
        )
        for name in names
    ]


def test_a_relaunch_by_hand_waits_for_the_search(
    project_dir: Path,
    home: Path,  # noqa: F811
    spawns: _Spawns,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    names = [*phase_ids, land_name(epic_id)]
    waiting = _write_waiters(home, epic_id, names)
    Restart(monkeypatch, noted=False)

    bead_cli.handle_bead_work(make_args(epic_id, yes_to_all=True))

    assert spawns.names == set()
    assert all(path.is_dir() for path in waiting)
    captured = capsys.readouterr()
    assert f"PRESERVE (RETURNING) {names[0]}" in captured.err
    assert f"sase agent kill {names[0]}" in captured.err
    assert f"held for recovery: {', '.join(names)}" in captured.out


def test_a_relaunch_by_hand_takes_only_what_does_not_come_back(
    project_dir: Path,
    home: Path,  # noqa: F811
    spawns: _Spawns,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    names = [*phase_ids, land_name(epic_id)]
    waiting = _write_waiters(home, epic_id, names)
    returning, legacy, *on_hold = waiting
    Restart(monkeypatch).decide(
        {returning: RETURNS, legacy: LEGACY} | dict.fromkeys(on_hold, ON_HOLD),
        epic_id=epic_id,
    )

    bead_cli.handle_bead_work(make_args(epic_id, yes_to_all=True))

    # An agent on hold waits for the user, and this is the user.
    assert spawns.names == set(names[1:])
    assert [path for path in waiting if path.is_dir()] == [returning]


def test_a_stopped_agent_is_free_to_be_replaced(
    project_dir: Path,
    home: Path,  # noqa: F811
    spawns: _Spawns,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    names = [*phase_ids, land_name(epic_id)]
    waiting = _write_waiters(home, epic_id, names)
    Restart(monkeypatch)
    write_user_kill_intent(waiting[0], pid=1, source="test")

    bead_cli.handle_bead_work(make_args(epic_id, yes_to_all=True))

    assert spawns.names == {names[0]}


def test_a_late_rearm_proc_stops_before_any_cleanup(
    project_dir: Path,
    home: Path,  # noqa: F811
    spawns: _Spawns,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    waiting = _write_waiters(home, epic_id, [*phase_ids, land_name(epic_id)])
    request = _rearm_proc_request(project=PROJECT, epic_id=epic_id, boot_id=BOOT_NOW)
    restart = Restart(monkeypatch)

    def refuse() -> None:
        with pytest.raises(SystemExit):
            _run_proc(monkeypatch, request)
        assert spawns.names == set()
        assert all(path.is_dir() for path in waiting)

    refuse()
    restart.decide(dict.fromkeys(waiting, RETURNS), epic_id=epic_id)
    refuse()
    restart.bring_back(*waiting)
    restart.settle()
    refuse()


def _slot(name: str) -> BeadWorkSlot:
    return BeadWorkSlot(
        slot_id=name, owner_name=name, expected_bead_id=name, launch_name=name
    )


def test_a_restart_that_is_noticed_during_the_launch_stops_the_cleanup(
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    phase = "alpha-1.1"
    waiting = write_slot(home, phase, epic_id="alpha-1", phase_bead_id=phase)
    selection = select_bead_work_launch(slots=(_slot(phase),), bead_assignees={})
    assert selection.launch_names == {phase}

    Restart(monkeypatch)

    current = revalidate_bead_work_launch_selection(selection, bead_assignees={})
    assert current.launch_names == frozenset()
    with pytest.raises(ForcedReuseCleanupError, match="no longer eligible"):
        prepare_selected_bead_work_force_reuse(
            f"%id(!{phase})", selection=selection, bead_assignees={}
        )
    assert waiting.is_dir()


def test_a_returning_retry_keeps_the_phase_that_it_works_on(
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    phase = "alpha-1.1"
    write_slot(
        home, phase, epic_id="alpha-1", phase_bead_id=phase, waiting=False, done=True
    )
    write_slot(home, f"{phase}.r1", epic_id="alpha-1", phase_bead_id=phase)
    Restart(monkeypatch)

    selection = select_bead_work_launch(
        slots=(_slot(phase),), bead_assignees={phase: f"{phase}.r1"}
    )

    assert selection.launch_names == frozenset()
    (target,) = selection.held_targets
    assert target.name == phase
    assert target.detail.startswith(f"retry {phase}.r1 comes back by itself")


def test_zombie_recovery_leaves_a_returning_land_agent_alone(
    project_dir: Path,
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id = _seed_landing_epic(project_dir)
    _route_zombie_ownership_to_disk(monkeypatch)
    # It had its place in the queue already, so no wait is left to show for it.
    land = write_slot(home, land_name(epic_id), epic_id=epic_id, waiting=False)
    (row,) = load_zombie_report(PROJECT).report.rows
    assert (row.state, row.recovery_eligible) == ("zombie", True)
    token = str(row.close_token)
    check_recovery_close_token(PROJECT, epic_id, token)

    restart = Restart(monkeypatch)
    for decision in (None, ON_HOLD):
        if decision is not None:
            restart.decide({land: decision}, epic_id=epic_id)
        (row,) = load_zombie_report(PROJECT).report.rows
        assert (row.state, row.ownership_reason) == ("owned", "recovery")
        with pytest.raises(RecoveryGuardError, match="no longer an eligible zombie"):
            check_recovery_close_token(PROJECT, epic_id, token)

    # The user stopped it, so nothing comes back any more.
    write_user_kill_intent(land, pid=1, source="test")
    check_recovery_close_token(PROJECT, epic_id, token)
