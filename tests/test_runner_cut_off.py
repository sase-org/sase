"""A signal that nobody asked for leaves an agent's records for the next boot.

Every test sends a real signal to a real runner or lean waiter process.
"""

from __future__ import annotations

import signal
from collections.abc import Iterator
from pathlib import Path

import pytest

from sase.ace.scheduler import _stale_running_cut_off as cut_off_sweep
from sase.ace.scheduler.stale_running_cleanup import cleanup_stale_running_entries
from sase.agent.cut_off import cut_off_notes
from sase.scripts._epic_rearm_scan import scan_epic_waiters
from tests._cut_off_runner_helpers import EPIC, PROJECT, WORKSPACE, CutOffRunner

#: How a runner can be stopped before it has a result: in process while it waits,
#: as the lean waiter, in the runner queue, and with the model at work.
_STATES = ["wait", "lean", "queue", "work"]
_WAITING = {"wait", "lean", "queue"}


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[CutOffRunner]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    created = CutOffRunner(tmp_path)
    yield created
    created.cleanup()


def _start(runner: CutOffRunner, state: str) -> None:
    runner.start("wait" if state == "lean" else state, lean=state == "lean")


def _next_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.core.process_identity.current_boot_id", lambda: "the-next-boot"
    )


def _assert_untouched(runner: CutOffRunner, state: str) -> None:
    text = runner.text()
    assert runner.done() is None, text
    assert "stopped_at" not in runner.meta()
    assert runner.has("waiting.json") == (state in _WAITING), text
    [claim] = runner.claims()
    assert claim.workspace_num == WORKSPACE
    assert runner.has("bead_claim.json") and not runner.bead_was_released()


@pytest.mark.parametrize("state", _STATES)
def test_unasked_signal_leaves_every_record(runner: CutOffRunner, state: str) -> None:
    _start(runner, state)

    runner.send()

    _assert_untouched(runner, state)
    assert "Kill source: external" in runner.text()
    assert "AGENT_RUN_COMPLETE" not in runner.text()
    [note] = cut_off_notes()
    assert note.artifacts_dir == note.turn_dir == str(runner.artifacts)


@pytest.mark.parametrize("state", _STATES)
def test_requested_stop_cleans_up_as_before(runner: CutOffRunner, state: str) -> None:
    _start(runner, state)

    runner.ask_for_stop()
    runner.send()

    text = runner.text()
    assert not runner.has("waiting.json"), text
    assert runner.claims() == []
    assert runner.bead_was_released()
    assert cut_off_notes() == []
    done = runner.done()
    if state in _WAITING:
        assert done is None
    else:
        assert done is not None
        assert (done["outcome"], done["kill_source"]) == ("killed", "user")
        assert runner.meta().get("stopped_at")


def test_result_before_the_signal_stands(runner: CutOffRunner) -> None:
    runner.start("finished")

    runner.send()

    done = runner.done()
    assert done is not None and done["outcome"] == "completed"
    assert runner.claims() == []
    assert cut_off_notes() == []


@pytest.mark.parametrize("state", ["wait", "lean"])
def test_epic_rearm_finds_a_cut_off_waiter_after_the_restart(
    runner: CutOffRunner, state: str
) -> None:
    _start(runner, state)
    runner.send()

    scan = scan_epic_waiters(runner.home / "projects", boot_id="the-next-boot")

    assert scan.dead_previous_boot == 1
    group = scan.groups[(PROJECT, EPIC)]
    assert group.names == {f"{EPIC}.1"}


def test_epic_rearm_does_not_find_a_waiter_that_was_stopped(
    runner: CutOffRunner,
) -> None:
    _start(runner, "wait")
    runner.ask_for_stop()
    runner.send()

    scan = scan_epic_waiters(runner.home / "projects", boot_id="the-next-boot")

    assert (scan.waiters, scan.groups) == (0, {})


@pytest.mark.parametrize("state", _STATES)
def test_without_a_restart_the_agent_ends_as_killed_from_outside(
    runner: CutOffRunner, state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(runner, state)
    runner.send()

    # The machine may still be going down.
    cleanup_stale_running_entries()
    _assert_untouched(runner, state)

    monkeypatch.setattr(cut_off_sweep, "CUT_OFF_GRACE_SECONDS", 0.0)
    assert cleanup_stale_running_entries() == 1

    done = runner.done()
    assert done is not None
    assert (done["outcome"], done["kill_source"]) == ("killed", "external")
    assert done["name"] == f"{EPIC}.1"
    assert ("response_path" in done) == (state == "work")
    assert runner.meta()["stopped_at"]
    assert not runner.has("waiting.json")
    assert runner.claims() == [] and cut_off_notes() == []


@pytest.mark.parametrize("state", _STATES)
def test_after_a_restart_only_an_agent_that_was_waiting_is_left_alone(
    runner: CutOffRunner, state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(runner, state)
    runner.send()
    _next_boot(monkeypatch)

    cleanup_stale_running_entries()
    cleanup_stale_running_entries()

    if state in _WAITING:
        _assert_untouched(runner, state)
        return
    done = runner.done()
    assert done is not None
    assert (done["outcome"], done["kill_source"]) == ("killed", "external")
    assert runner.claims() == []


def test_runner_that_dies_without_a_word_is_settled_too(runner: CutOffRunner) -> None:
    """The kernel's out-of-memory kill leaves no time for a note."""
    _start(runner, "work")
    runner.send(signal.SIGKILL)
    assert cut_off_notes() == [] and runner.done() is None

    assert cleanup_stale_running_entries() == 1

    done = runner.done()
    assert done is not None
    assert (done["outcome"], done["kill_source"]) == ("killed", "external")
    assert runner.claims() == []
