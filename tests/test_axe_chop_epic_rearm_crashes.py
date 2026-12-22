"""Same-boot crash notices from the ``epic_rearm`` scheduler job.

A waiter of an open epic that died in the current boot, without a stop or a
user kill, is never relaunched. The job posts one notice per such waiter,
naming the manual recovery command and jumping to the dead row. Waiters,
the bead store, and the sase-core reducer are real; only claim submission
and the clock are faked.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.scripts._epic_rearm_state import STATE_FILENAME, read_state
from tests._axe_chop_wait_checks_helpers import seed_rearm_epic
from tests._epic_rearm_job_helpers import (
    arm_and_run,
    install_launches,
    rearm_notices,
    run_pass,
)
from tests.test_bead._epic_rearm_helpers import (
    BOOT_NOW,
    STARTED_EPOCH,
    write_slot,
)


def _crash_key(project: str, artifact_dir: Path) -> str:
    return f"rearm-crashed:{project}:{artifact_dir.resolve()}"


def test_same_boot_crash_notices_once_and_a_repeat_pass_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    crashed = write_slot(
        epic.home,
        epic.phase_id,
        epic_id=epic.epic_id,
        phase_bead_id=epic.phase_id,
        boot=BOOT_NOW,
    )
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"

    first = arm_and_run(state_dir)
    repeat = run_pass(state_dir)

    assert launches.calls == []
    assert first.counters["dead_same_boot"] == 1
    assert first.counters["slot_same_boot"] == 1
    assert first.counters["notices"] == 1
    assert repeat.counters["notices"] == 0
    assert repeat.counters["settled"] == 1
    (notice,) = rearm_notices()
    assert notice.dedup_key == _crash_key(epic.project, crashed)
    assert notice.action == "JumpToAgent"
    assert notice.action_data["cl_name"] == epic.project
    assert notice.action_data["raw_suffix"] == crashed.name
    # The dead row is pinned by its artifact dir, never by agent name.
    assert "agent_name" not in notice.action_data
    notes = "\n".join(notice.notes)
    assert epic.phase_id in notes
    assert "died while waiting" in notes
    assert "without a user kill" in notes
    assert f"sase bead work {epic.epic_id} --yes-to-all" in notes
    state = read_state(state_dir / STATE_FILENAME)
    assert state.notified == {_crash_key(epic.project, crashed): BOOT_NOW}


@pytest.mark.parametrize(
    ("stopped", "kill_intent"),
    [
        pytest.param(True, False, id="stopped"),
        pytest.param(False, True, id="user-kill-intent"),
    ],
)
def test_stopped_or_killed_same_boot_death_stays_silent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stopped: bool,
    kill_intent: bool,
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    write_slot(
        epic.home,
        epic.phase_id,
        epic_id=epic.epic_id,
        phase_bead_id=epic.phase_id,
        boot=BOOT_NOW,
        stopped=stopped,
        kill_intent=kill_intent,
    )
    launches = install_launches(monkeypatch)

    result = arm_and_run(tmp_path / "state")

    assert launches.calls == []
    assert result.counters["dead_same_boot"] == 1
    assert result.reason == "no_dead_waiters"
    assert rearm_notices() == []


def test_pre_cutoff_same_boot_crash_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    write_slot(
        epic.home,
        epic.phase_id,
        epic_id=epic.epic_id,
        phase_bead_id=epic.phase_id,
        boot=BOOT_NOW,
    )
    # The cutoff is armed after the waiter started, and no pass saw it alive.
    launches = install_launches(monkeypatch, now=STARTED_EPOCH + 60.0)

    result = arm_and_run(tmp_path / "state")

    assert launches.calls == []
    assert result.counters["dead_same_boot"] == 1
    assert result.reason == "no_dead_waiters"
    assert rearm_notices() == []


def test_pre_cutoff_runner_seen_alive_then_crashed_notices_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    waiter = write_slot(
        epic.home,
        epic.phase_id,
        epic_id=epic.epic_id,
        phase_bead_id=epic.phase_id,
        alive=True,
    )
    # The waiter started before the cutoff; decision cutoff_basis = observed.
    install_launches(monkeypatch, now=STARTED_EPOCH + 60.0)
    state_dir = tmp_path / "state"
    assert run_pass(state_dir).reason == "cutoff_armed"
    seen = run_pass(state_dir)
    assert seen.counters["dead_same_boot"] == 0
    assert rearm_notices() == []

    meta_path = waiter / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["process_identity"] = f"{BOOT_NOW}:1"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    crashed = run_pass(state_dir)

    assert crashed.counters["dead_same_boot"] == 1
    assert crashed.counters["notices"] == 1
    (notice,) = rearm_notices()
    assert notice.dedup_key == _crash_key(epic.project, waiter)


def test_crash_in_an_epic_being_rearmed_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    write_slot(
        epic.home,
        epic.phase_id,
        epic_id=epic.epic_id,
        phase_bead_id=epic.phase_id,
        boot=BOOT_NOW,
    )
    write_slot(epic.home, epic.land_name, epic_id=epic.epic_id)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"

    first = arm_and_run(state_dir)
    repeat = run_pass(state_dir)

    # The re-arm relaunches the crashed phase waiter too.
    assert launches.calls == [(epic.project, epic.epic_id, BOOT_NOW)]
    assert first.counters["slot_same_boot"] == 1
    assert first.counters["slot_previous_boot"] == 1
    assert repeat.counters["settled"] == 1
    assert repeat.counters["notices"] == 0
    (notice,) = rearm_notices()
    assert notice.dedup_key == f"rearm:{epic.project}:{epic.epic_id}:{BOOT_NOW}"


def test_crash_beside_a_live_owner_notices_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    crashed = write_slot(
        epic.home,
        epic.phase_id,
        epic_id=epic.epic_id,
        phase_bead_id=epic.phase_id,
        boot=BOOT_NOW,
    )
    write_slot(epic.home, epic.land_name, epic_id=epic.epic_id, alive=True)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"

    first = arm_and_run(state_dir)
    repeat = run_pass(state_dir)

    assert launches.calls == []
    assert first.counters["epic_no_previous_boot_waiters"] == 1
    assert first.counters["notices"] == 1
    assert repeat.counters["notices"] == 0
    (notice,) = rearm_notices()
    assert notice.dedup_key == _crash_key(epic.project, crashed)


def test_failed_crash_notice_is_retried_on_the_next_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.scripts import _epic_rearm_evaluate as rearm_evaluate

    epic = seed_rearm_epic(tmp_path, monkeypatch)
    crashed = write_slot(
        epic.home,
        epic.phase_id,
        epic_id=epic.epic_id,
        phase_bead_id=epic.phase_id,
        boot=BOOT_NOW,
    )
    install_launches(monkeypatch)
    state_dir = tmp_path / "state"
    real_post = rearm_evaluate.post_crash_notice

    def broken(*_args: object, **_kwargs: object) -> bool:
        raise OSError("notification store is read-only")

    monkeypatch.setattr(rearm_evaluate, "post_crash_notice", broken)
    failed = arm_and_run(state_dir)
    monkeypatch.setattr(rearm_evaluate, "post_crash_notice", real_post)
    retried = run_pass(state_dir)
    quiet = run_pass(state_dir)

    assert failed.counters["notices"] == 0
    assert failed.counters["settled"] == 0
    assert retried.counters["notices"] == 1
    assert quiet.counters["notices"] == 0
    assert quiet.counters["settled"] == 1
    (notice,) = rearm_notices()
    assert notice.dedup_key == _crash_key(epic.project, crashed)
