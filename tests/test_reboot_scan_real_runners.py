"""The scan reads what real runners leave behind when their machine goes down."""

from __future__ import annotations

import signal
import time
from pathlib import Path

import pytest

from sase.agent.cut_off import cut_off_notes
from sase.reboot.state import RebootState
from tests._cut_off_runner_helpers import EPIC, LAUNCH_TIMESTAMP, CutOffRunner
from tests._reboot_helpers import DAY, Machine, change_json
from tests._runner_start_helpers import LaunchRig


def _next_boot(monkeypatch: pytest.MonkeyPatch, state: RebootState) -> Machine:
    """Restart the machine that *state* was saved on."""
    machine = Machine(monkeypatch, now=time.time())
    machine.boot("the-next-boot", after=60)
    assert state.boot.boot_id != machine.boot_id
    return machine


def _this_boot(monkeypatch: pytest.MonkeyPatch) -> RebootState:
    """Start the service host in the boot that really runs."""
    from sase.core.process_identity import current_boot_id

    boot_id = current_boot_id()
    with monkeypatch.context() as patch:
        machine = Machine(patch, now=time.time() - DAY)
        return machine.restart(boot_id, after=0)


@pytest.mark.parametrize("power_cut", [False, True])
@pytest.mark.parametrize("mode", ["wait", "lean", "queue", "work"])
def test_a_runner_that_went_down_with_the_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, power_cut: bool
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    before = _this_boot(monkeypatch)
    runner = CutOffRunner(tmp_path)
    try:
        runner.start("wait" if mode == "lean" else mode, lean=mode == "lean")
        if mode == "lean":
            # The runner that parked itself like this says whose wait it is.
            change_json(
                runner.artifacts / "waiting.json",
                lambda wait: wait.update(timestamp=LAUNCH_TIMESTAMP),
            )
        runner.send(signal.SIGKILL if power_cut else signal.SIGTERM)
    finally:
        runner.cleanup()
    assert len(cut_off_notes()) == (0 if power_cut else 1)
    machine = _next_boot(monkeypatch, before)

    assert machine.scan().complete

    [(name, outcome)] = machine.outcomes().items()
    assert name == f"{EPIC}.1"
    if mode == "work":
        # This old runner has a numbered claim but no Git checkout to verify.
        assert outcome == ("held", "work_not_saved")
        assert machine.rows()[name]["hold"]["work_saved"] is False
        assert runner.claims()[0].pinned
        assert (runner.done() or {})["outcome"] == "hijacked"
    else:
        # This fixture launches without a start file, like an older SASE.
        assert outcome == ("needs_you", "no_saved_start")
    [turn] = machine.state().turns.values()
    assert turn.turn_dir == str(runner.artifacts)
    assert (turn.epic_id, turn.project_file) == (EPIC, runner.project_file)
    assert turn.boot_id == before.boot.boot_id


@pytest.mark.parametrize("home", [False, True])
def test_an_agent_that_was_really_launched_may_start_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: bool
) -> None:
    rig = LaunchRig(tmp_path, monkeypatch)
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    before = _this_boot(monkeypatch)
    launched = rig.launch("%id:worker\n%wait:nobody\nDo the work.", home=home)
    rig.lose_temporary_storage()
    machine = _next_boot(monkeypatch, before)

    assert machine.scan().complete

    assert machine.outcomes() == {"worker": ("pending", "not_started")}
    [turn] = machine.state().turns.values()
    assert turn.turn_dir == launched.artifacts_dir
    assert turn.boot_id == before.boot.boot_id
