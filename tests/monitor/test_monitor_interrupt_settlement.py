"""What a settlement does with a saved interrupt, and what recovery finishes."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import sase.monitor.interrupt_settlement as interrupt_settlement_module
import sase.monitor.supervise_finish as supervise_finish_module
from sase.continuation_capture._disposition import CAPTURE_DISPOSITION_NEEDS_RECOVERY
from sase.monitor.interrupt import InterruptResult, interrupt_monitor
from sase.monitor.models import MonitorState
from sase.monitor.output import OutputCapture
from sase.monitor.settlement import settle_claim_and_followup
from sase.monitor.store import read_monitor_marker, reconcile_dead_supervisors
from sase.monitor.transaction import MONITOR_GO_MARKER
from sase.monitor_interrupt import (
    finish_interrupted_command,
    load_interrupt,
    load_interrupted_group,
    save_interrupt,
    withdraw_interrupt,
)
from sase.running_field import WorkspaceClaim, get_claimed_workspaces

from ._interrupt import MONITOR_ID, interrupt_request
from ._settlement_recovery import CommandOutcome, Settlement, make_settlement
from ._supervise import _run_supervisor_subprocess

STOPPED = CommandOutcome("stopped", -15)


@pytest.fixture
def settlement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settlement:
    return make_settlement(tmp_path, monkeypatch)


@pytest.fixture
def survivor() -> Iterator[int]:
    """A process group of its own that is still running; yields its ID."""
    child = subprocess.Popen(["sleep", "600"], start_new_session=True)
    yield child.pid
    child.kill()
    child.wait()


def _request(settlement: Settlement, note: str = "note-1") -> None:
    assert save_interrupt(settlement.artifacts_dir, interrupt_request(note))


def _claim(settlement: Settlement) -> WorkspaceClaim | None:
    claims = get_claimed_workspaces(settlement.project_file)
    return next((claim for claim in claims if claim.workspace_num == 3), None)


def _record_group(settlement: Settlement, pgid: int, *, empty: bool) -> None:
    path = Path(settlement.artifacts_dir) / "monitor_interrupt_stop.json"
    payload = {"monitor_id": MONITOR_ID, "group_empty": empty, "pgid": pgid}
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_the_first_request_wins_and_names_one_monitor(settlement: Settlement) -> None:
    root = settlement.artifacts_dir
    _request(settlement)

    assert not save_interrupt(root, interrupt_request("note-2"))
    withdraw_interrupt(root, interrupt_request("note-2"))
    assert load_interrupt(root, MONITOR_ID) == interrupt_request("note-1")
    assert load_interrupt(root, "another-monitor") is None

    withdraw_interrupt(root, interrupt_request("note-1"))
    assert load_interrupt(root, MONITOR_ID) is None
    assert not [path for path in Path(root).iterdir() if path.suffix == ".tmp"]


def test_a_damaged_request_is_an_ordinary_stop(settlement: Settlement) -> None:
    Path(settlement.artifacts_dir, "monitor_interrupt.json").write_text("{", "utf-8")

    settlement.finish(STOPPED)

    assert settlement.spawns == []
    assert settlement.meta["monitor_followup_outcome"] == "suppressed"


def test_an_ordinary_stop_records_no_group(settlement: Settlement) -> None:
    finish_interrupted_command(settlement.artifacts_dir, MONITOR_ID, pgid=None)

    assert load_interrupted_group(settlement.artifacts_dir, MONITOR_ID) is None


def test_a_finished_command_keeps_its_own_follow_up(settlement: Settlement) -> None:
    _request(settlement)

    settlement.finish(CommandOutcome("completed", 0))

    [spawn] = settlement.spawns
    assert "# Monitored command finished" in spawn["prompt"]
    assert "Report that it finished." in spawn["prompt"]
    assert "monitor_interrupt" not in settlement.meta


@pytest.mark.parametrize("outcome", ["completed", "failed", "timeout"])
def test_a_finished_command_with_no_next_step_still_restarts_its_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch, monitor_next_action=None)
    _request(settlement)

    settlement.finish(CommandOutcome(outcome, 0))

    [spawn] = settlement.spawns
    assert spawn["prompt"].index("◈ BEAD CHANGED") < spawn["prompt"].index("finished")
    assert "proves nothing" not in spawn["prompt"]
    assert settlement.meta["monitor_interrupt"]["stopped"] is False
    assert settlement.done["status_label"] == "TESTED"


@pytest.mark.parametrize("protocol", ["records", "legacy"])
@pytest.mark.parametrize("next_action", [None, "Report that it finished."])
def test_an_interrupt_after_the_decision_is_told_so_and_saves_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    next_action: str | None,
    protocol: str,
) -> None:
    """The lane is free before the monitor is marked settled, so one can land there."""
    settlement = make_settlement(tmp_path, monkeypatch, monitor_next_action=next_action)
    if protocol == "legacy":
        settlement.update_meta(monitor_continuation_protocol=None)
    settle = supervise_finish_module.settle_claim_and_followup_under_lane_lock
    answers: list[InterruptResult] = []

    def settle_then_interrupt(*args: Any, **kwargs: Any) -> object:
        settled = settle(*args, **kwargs)
        assert settlement.meta["monitor_settled"] is False
        record = read_monitor_marker("proj", settlement.artifacts_dir)
        assert record is not None
        answers.append(interrupt_monitor(record, interrupt_request("too-late")))
        return settled

    def signalled(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the settling supervisor was signalled")

    monkeypatch.setattr(
        supervise_finish_module,
        "settle_claim_and_followup_under_lane_lock",
        settle_then_interrupt,
    )
    monkeypatch.setattr("sase.monitor.store.stop_monitor", signalled)

    settlement.finish(CommandOutcome("completed", 0))

    started = next_action is not None
    assert answers == [InterruptResult("finished", agent_started=started)]
    assert load_interrupt(settlement.artifacts_dir, MONITOR_ID) is None
    assert len(settlement.spawns) == (1 if started else 0)


def test_a_finished_command_does_not_run_its_prepared_completion(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person asked for the agent, so its commit must wait for the agent."""

    def completes(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the prepared completion ran")

    monkeypatch.setattr(
        "sase.monitor._settlement_followup.settle_host_completion", completes
    )
    settlement.update_meta(
        monitor_next_action=None,
        monitor_completion_ref="local:completion/intent.json",
        continuation_frozen_policy={
            "branches": {
                "completed": {
                    "action": "complete",
                    "completion_ref": "local:completion/intent.json",
                }
            }
        },
    )
    _request(settlement)

    settlement.finish(CommandOutcome("completed", 0))

    [spawn] = settlement.spawns
    assert "The completion you prepared did not run" in spawn["prompt"]


def test_a_surviving_process_keeps_the_workspace_and_starts_nothing(
    settlement: Settlement, survivor: int
) -> None:
    _request(settlement)
    _record_group(settlement, survivor, empty=False)

    settlement.finish(STOPPED)

    assert settlement.spawns == []
    assert settlement.meta["monitor_followup_outcome"] == "not-launchable"
    assert f"group {survivor}" in settlement.done["monitor_followup_error"]
    assert settlement.done["status_label"] == "TESTED"
    assert settlement.meta["monitor_interrupt"]["stopped"] is False
    held = _claim(settlement)
    assert held is not None and held.pinned

    # Stale-claim cleanup settles held workspaces again and must not free it.
    from sase.monitor._settlement_retention import release_monitor_claim

    release_monitor_claim(
        settlement.meta, project_name="proj", artifacts_dir=settlement.artifacts_dir
    )
    held = _claim(settlement)
    assert held is not None and held.pinned


def test_a_missing_group_record_is_checked_again(
    settlement: Settlement, survivor: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(interrupt_settlement_module, "_PROBE_SECONDS", 0.1)
    settlement.update_meta(monitor_pgid=survivor)
    _request(settlement)

    settlement.finish(STOPPED)

    assert settlement.spawns == []
    assert _claim(settlement) is not None


def test_a_started_command_with_no_known_group_is_not_confirmed(
    settlement: Settlement,
) -> None:
    Path(settlement.artifacts_dir, MONITOR_GO_MARKER).write_text("{}", "utf-8")
    _request(settlement)

    settlement.finish(STOPPED)

    assert settlement.spawns == []
    assert "could not tell" in settlement.meta["monitor_followup_error"]


@pytest.mark.parametrize("state", ["running", "succeeded", None])
def test_a_joined_tool_run_has_to_be_over_too(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch, state: str | None
) -> None:
    def load_run(run_id: str) -> dict[str, object]:
        assert run_id == "run-1"
        if state is None:
            raise OSError("ledger is gone")
        return {"run_id": run_id, "state": state}

    monkeypatch.setattr("sase.tool._control_shared.load_run", load_run)
    settlement.update_meta(monitor_tool_run_id="run-1", monitor_tool_run_joined=True)
    _request(settlement)
    _record_group(settlement, 0, empty=True)

    settlement.finish(STOPPED)

    assert len(settlement.spawns) == (1 if state == "succeeded" else 0)


def _settle(settlement: Settlement, state: MonitorState) -> str | None:
    """Settle without rewriting the captured result first; return the error."""
    return settle_claim_and_followup(
        settlement.artifacts_dir,
        settlement.meta | {"monitor_state": state},
        monitor_state=state,
        exit_code=None,
        elapsed_seconds=1.0,
        capture=OutputCapture(),
        timeout_kind=None,
        project_name="proj",
    ).error


def _sweep() -> list[str]:
    return [record.monitor_state for record in reconcile_dead_supervisors()]


def test_recovery_finishes_a_stop_its_supervisor_did_not(
    settlement: Settlement,
) -> None:
    _request(settlement)

    assert _sweep() == ["stopped"]

    [spawn] = settlement.spawns
    assert "stopped early" in spawn["prompt"]
    assert settlement.meta["monitor_followup_outcome"] == "launched"
    assert settlement.done["status_label"] == "INTERRUPTED"
    assert _sweep() == []


def test_a_confirmed_stop_is_labelled_interrupted(settlement: Settlement) -> None:
    _request(settlement)

    settlement.finish(STOPPED)

    assert settlement.meta["monitor_state"] == "stopped"
    assert settlement.meta["monitor_stop_status"] == "INTERRUPTED"
    assert settlement.done["status_label"] == "INTERRUPTED"


def test_a_crash_before_the_launch_still_starts_one_agent(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Died(BaseException):
        pass

    def die(*_args: object, **_kwargs: object) -> None:
        raise Died

    _request(settlement)
    with monkeypatch.context() as patch:
        patch.setattr(supervise_finish_module, "launch_followup_agent", die)
        with pytest.raises(Died):
            settlement.finish(STOPPED)
    assert settlement.spawns == []

    assert _sweep() == ["stopped"]
    assert len(settlement.spawns) == 1
    assert _sweep() == []


def test_a_restart_of_the_machine_starts_nothing(settlement: Settlement) -> None:
    _request(settlement)
    settlement.update_meta(monitor_state="stopped")
    settlement.restart_machine()

    assert _sweep() == ["stopped"]

    assert settlement.spawns == []
    error = settlement.meta["monitor_followup_error"]
    assert "machine restarted" in error
    assert "sase monitor resume" not in error


def test_blocked_context_starts_nothing_and_says_what_to_do(
    settlement: Settlement,
) -> None:
    settlement.update_meta(
        continuation_capture_disposition=CAPTURE_DISPOSITION_NEEDS_RECOVERY,
        continuation_capture_error="capture failed",
    )
    _request(settlement)

    _settle(settlement, "stopped")

    assert settlement.spawns == []
    assert "start the agent again yourself" in settlement.meta["monitor_followup_error"]


def test_the_settlement_entry_point_ignores_a_request_for_a_lost_command(
    settlement: Settlement,
) -> None:
    _request(settlement)

    error = _settle(settlement, "lost")

    assert settlement.spawns == []
    assert error is not None and "unknown" in error


def test_the_older_supervisor_skips_an_interrupted_command(
    settlement: Settlement, tmp_path: Path
) -> None:
    ran = tmp_path / "ran"
    settlement.update_meta(monitor_command=f"touch {ran}", agent_session="")
    Path(settlement.artifacts_dir, MONITOR_GO_MARKER).write_text("{}", "utf-8")
    _request(settlement)

    _run_supervisor_subprocess(settlement.artifacts_dir)

    assert not ran.exists()
    assert settlement.meta["monitor_state"] == "stopped"
    group = load_interrupted_group(settlement.artifacts_dir, MONITOR_ID)
    assert group is not None and group.empty
