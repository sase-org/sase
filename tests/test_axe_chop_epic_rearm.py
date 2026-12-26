"""Eligibility coverage for the ``epic_rearm`` scheduler job.

Waiters are real agent artifact dirs, the bead store is real, and the
sase-core reducer decides; only claim submission and the clock are faked.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.bead.project import BeadProject
from sase.bead.zombie import ZombieReport
from sase.core.zombie_facade import ZombieEvaluationReport, ZombieVerdict
from sase.scripts._epic_rearm_state import STATE_FILENAME, read_state
from tests._axe_chop_wait_checks_helpers import (
    make_reboot_killed_epic_waiters,
    seed_rearm_epic,
)
from tests._epic_rearm_job_helpers import (
    arm_and_run,
    install_launches,
    rearm_notices,
    run_pass,
)
from tests.test_bead._epic_rearm_helpers import (
    BOOT_NOW,
    BOOT_OLD,
    STARTED_EPOCH,
    pin_boot,
    write_slot,
)
from tests.test_bead._hijack_hold_helpers import hold_agent


def test_foreign_boot_epic_rearms_once_and_the_second_pass_submits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic, _phase_dir, _land_dir = make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"

    first = arm_and_run(state_dir)
    second = run_pass(state_dir)

    assert launches.calls == [(epic.project, epic.epic_id, BOOT_NOW)]
    assert first.counters["submitted"] == 1
    assert first.counters["epic_eligible"] == 1
    assert first.counters["slot_previous_boot"] == 2
    assert second.counters["submitted"] == 0
    assert second.counters["settled"] == 1
    (notice,) = rearm_notices()
    assert notice.dedup_key == f"rearm:{epic.project}:{epic.epic_id}:{BOOT_NOW}"
    assert notice.action == "JumpToAgent"
    assert notice.action_data["cl_name"] == epic.project
    assert notice.action_data["agent_name"] == epic.land_name
    notes = "\n".join(notice.notes)
    assert f"sase bead work {epic.epic_id} --yes-to-all" in notes
    assert f"epic-rearm-{epic.epic_id}" in notes


def test_a_held_phase_does_not_keep_the_other_waiters_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic, phase_dir, _land_dir = make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    hold_agent(phase_dir, epic.phase_id)
    launches = install_launches(monkeypatch)

    result = arm_and_run(tmp_path / "state")

    assert launches.calls == [(epic.project, epic.epic_id, BOOT_NOW)]
    assert result.counters["slot_previous_boot"] == 1


@pytest.mark.parametrize(
    ("stopped", "kill_intent"),
    [
        pytest.param(True, False, id="stopped"),
        pytest.param(False, True, id="user-kill-intent"),
    ],
)
def test_stopped_or_killed_slot_never_rearms(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stopped: bool,
    kill_intent: bool,
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    write_slot(
        epic.home,
        epic.land_name,
        epic_id=epic.epic_id,
        stopped=stopped,
        kill_intent=kill_intent,
    )
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"

    result = arm_and_run(state_dir)
    repeat = run_pass(state_dir)

    assert launches.calls == []
    assert result.counters["epic_no_previous_boot_waiters"] == 1
    assert result.counters["slot_stopped"] == 1
    assert repeat.counters["settled"] == 1
    assert rearm_notices() == []


def test_same_boot_death_never_rearms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    write_slot(epic.home, epic.land_name, epic_id=epic.epic_id, boot=BOOT_NOW)
    launches = install_launches(monkeypatch)

    result = arm_and_run(tmp_path / "state")

    assert launches.calls == []
    assert result.counters["dead_same_boot"] == 1
    assert result.counters["dead_previous_boot"] == 0
    assert result.counters["epic_eligible"] == 0
    # Only a crash notice (see test_axe_chop_epic_rearm_crashes.py), no re-arm.
    (notice,) = rearm_notices()
    assert notice.dedup_key.startswith(f"rearm-crashed:{epic.project}:")


def test_pre_cutoff_history_never_rearms_and_the_first_pass_only_arms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch, now=STARTED_EPOCH + 60.0)
    state_dir = tmp_path / "state"

    armed = run_pass(state_dir)
    assert armed.reason == "cutoff_armed"
    assert armed.counters["waiters"] == 0
    state = read_state(state_dir / STATE_FILENAME)
    assert state.armed_at == STARTED_EPOCH + 60.0
    assert state.armed_boot_id == BOOT_NOW

    history = run_pass(state_dir)
    settled = run_pass(state_dir)

    assert launches.calls == []
    assert history.counters["epic_pre_cutoff"] == 1
    assert history.counters["slot_pre_cutoff"] == 2
    assert settled.counters["settled"] == 1
    assert settled.counters["epic_pre_cutoff"] == 0
    assert rearm_notices() == []


@pytest.mark.parametrize("observed", [True, False], ids=["observed", "unobserved"])
def test_pre_cutoff_runner_seen_alive_after_the_cutoff_rearms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, observed: bool
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    # The waiter started before the cutoff, in the boot before the reboot.
    pin_boot(monkeypatch, BOOT_OLD)
    write_slot(epic.home, epic.land_name, epic_id=epic.epic_id, alive=True)
    launches = install_launches(monkeypatch, now=STARTED_EPOCH + 60.0)
    state_dir = tmp_path / "state"
    assert run_pass(state_dir).reason == "cutoff_armed"
    if observed:
        seen = run_pass(state_dir)
        assert seen.counters["waiters"] == 1
        assert seen.counters["dead_previous_boot"] == 0
        assert len(read_state(state_dir / STATE_FILENAME).observed) == 1

    pin_boot(monkeypatch, BOOT_NOW)
    after_reboot = run_pass(state_dir)

    if observed:
        assert launches.calls == [(epic.project, epic.epic_id, BOOT_NOW)]
        assert after_reboot.counters["submitted"] == 1
    else:
        assert launches.calls == []
        assert after_reboot.counters["epic_pre_cutoff"] == 1


def test_closed_epic_never_rearms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic, _phase_dir, _land_dir = make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    with BeadProject(epic.repo) as project:
        project.close([epic.phase_id], reason="done")
        project.close([epic.epic_id], reason="done")
    launches = install_launches(monkeypatch)
    view_loads: list[int] = []

    def load_view() -> None:
        view_loads.append(1)
        pytest.fail("closed epics need no slots")

    monkeypatch.setattr(
        "sase.bead.cli_work_cleanup_targets.load_agent_owner_view", load_view
    )
    state_dir = tmp_path / "state"

    result = arm_and_run(state_dir)
    repeat = run_pass(state_dir)

    assert launches.calls == []
    assert result.counters["epic_epic_closed"] == 1
    assert repeat.counters["settled"] == 1
    assert rearm_notices() == []
    # The full agent-artifact scan behind the owner view never ran.
    assert view_loads == []


def test_zombie_epic_is_deferred_to_epic_liveness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic, _phase_dir, _land_dir = make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    report = ZombieReport(
        report=ZombieEvaluationReport(
            rows=(
                ZombieVerdict(
                    plan_id=epic.epic_id,
                    title="Rearm epic",
                    tier="epic",
                    state="zombie",
                    zombie=True,
                ),
            )
        ),
        project=epic.project,
        titles={},
        generated_at=0.0,
    )
    monkeypatch.setattr("sase.bead.zombie.load_zombie_report", lambda _p: report)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"

    result = arm_and_run(state_dir)
    repeat = run_pass(state_dir)

    assert launches.calls == []
    assert result.counters["epic_zombie_deferred"] == 1
    # epic_liveness owns a zombie; re-arm keeps looking instead of settling.
    assert repeat.counters["epic_zombie_deferred"] == 1
    assert rearm_notices() == []


def test_live_current_boot_owner_is_skipped_with_exactly_one_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    write_slot(
        epic.home, epic.phase_id, epic_id=epic.epic_id, phase_bead_id=epic.phase_id
    )
    write_slot(epic.home, epic.land_name, epic_id=epic.epic_id, alive=True)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"

    result = arm_and_run(state_dir)
    repeat = run_pass(state_dir)

    assert launches.calls == []
    assert result.counters["epic_live_owner"] == 1
    assert result.counters["notices"] == 1
    assert repeat.counters["settled"] == 1
    assert repeat.counters["notices"] == 0
    (notice,) = rearm_notices()
    assert notice.dedup_key == (
        f"rearm-live-owner:{epic.project}:{epic.epic_id}:{BOOT_NOW}"
    )
    notes = "\n".join(notice.notes)
    assert epic.phase_id in notes
    assert f"Still alive: {epic.land_name}" in notes
    assert f"sase bead work {epic.epic_id} --yes-to-all" in notes
