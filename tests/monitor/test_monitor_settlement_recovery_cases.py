"""Recovery for monitors that must not launch, or that another owner settles."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

import sase.monitor._settlement_followup as settlement_module
import sase.monitor.followup as followup_module
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.monitor._host_completion_shared import HostCompletionSettlement
from sase.monitor.delivery import load_delivery_records, persist_host_completion_receipt
from sase.monitor.followup import FollowupLaunchResult
from sase.monitor.models import MonitorRecord
from sase.monitor.resume import resume_monitor
from sase.monitor.store import list_monitors, reconcile_dead_supervisors

from sase.running_field import WorkspaceClaim, get_claimed_workspaces

from ._fixtures import (
    DEAD_PID,
    make_starter_agent,
    record_from_disk,
    write_project_file,
)
from ._settlement_recovery import (
    CHILD_NAME,
    COMMAND_OUTCOMES,
    CommandOutcome,
    Settlement,
    make_settlement,
)

COMPLETED, FAILED, _TIMED_OUT = COMMAND_OUTCOMES


def _sweep() -> list[str]:
    return [record.monitor_state for record in reconcile_dead_supervisors()]


def _resume(settlement: Settlement, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Run the resume command a refusal names; return what it spawned."""
    spawned: list[Any] = []

    def spawn(**kwargs: Any) -> AgentLaunchResult:
        spawned.append(kwargs)
        return AgentLaunchResult(
            pid=DEAD_PID,
            workspace_num=3,
            workspace_dir=str(kwargs["workspace_dir"]),
            output_path="",
            agent_name=CHILD_NAME,
        )

    monkeypatch.setattr(followup_module, "spawn_agent_subprocess", spawn)
    record = MonitorRecord.from_record(record_from_disk(settlement.artifacts_dir))
    result = resume_monitor(record, model="claude-sonnet-5")
    assert result.spawned is True
    return spawned


# --- The machine restarted before the settlement finished ------------------


@pytest.mark.parametrize(
    "boundary", ["final-state", "delivery-reserved", "delivery-dispatching"]
)
def test_a_followup_is_not_launched_after_a_restart(
    boundary: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch)
    settlement.finish_and_die(FAILED, boundary)
    settlement.restart_machine()

    [record] = list_monitors(project="proj")

    assert record.followup_outcome == "not-launchable"
    assert "restarted" in (record.followup_error or "")
    assert {
        item["disposition"] for item in load_delivery_records(settlement.artifacts_dir)
    } <= {"needs_attention"}

    # Nothing is left open that a later listing could pick up and launch.
    [later] = list_monitors(project="proj")
    assert later.followup_outcome == "not-launchable"
    assert settlement.spawns == []

    assert "sase monitor resume abc123 -m MODEL" in (record.followup_error or "")
    assert len(_resume(settlement, monkeypatch)) == 1


def test_a_launch_recorded_before_a_restart_stays_launched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch)
    settlement.finish_and_die(FAILED, "receipt")
    settlement.child_adopts()
    settlement.restart_machine()

    for _ in range(2):
        [record] = list_monitors(project="proj")
        assert record.followup_outcome == "launched"
        assert record.followup_agent == CHILD_NAME
    assert len(settlement.spawns) == 1


def test_a_recent_dispatch_from_before_a_restart_is_not_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch)
    settlement.child_registers = False
    settlement.finish_and_die(FAILED, "spawned")
    settlement.restart_machine()

    assert _sweep() == ["failed"]
    assert settlement.meta["monitor_followup_outcome"] == "not-launchable"


# --- Monitors with nothing to launch ---------------------------------------


@pytest.mark.parametrize("restarted", [False, True])
def test_fire_and_forget_records_no_followup(
    restarted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch, monitor_next_action=None)
    settlement.finish_and_die(FAILED, "final-state")
    if restarted:
        settlement.restart_machine()

    assert _sweep() == ["failed"]

    assert settlement.spawns == []
    assert "monitor_followup_outcome" not in settlement.done
    assert "monitor_followup_error" not in settlement.done


@pytest.mark.parametrize("restarted", [False, True])
def test_a_stopped_monitor_keeps_its_followup_suppressed(
    restarted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch)
    settlement.finish_and_die(CommandOutcome("stopped", -15), "final-state")
    if restarted:
        settlement.restart_machine()

    assert _sweep() == ["stopped"]

    assert settlement.spawns == []
    assert settlement.done["monitor_followup_outcome"] == "suppressed"


def test_a_command_with_no_recorded_exit_code_explains_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch, monitor_next_action=None)
    settlement.finish_and_die(CommandOutcome("failed", None), "final-state")

    assert _sweep() == ["failed"]

    assert "before it recorded how the command ended" in settlement.done["error"]


# --- Host completion -------------------------------------------------------

_COMPLETE_POLICY = {
    "branches": {
        "completed": {
            "action": "complete",
            "completion_ref": "local:continuation/prepared/intent.json",
        }
    }
}


def test_an_interrupted_host_completion_runs_after_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(
        tmp_path, monkeypatch, continuation_frozen_policy=_COMPLETE_POLICY
    )
    completions: list[str] = []

    def complete(artifacts_dir: str, *_args: Any, **_kw: Any) -> Any:
        completions.append(artifacts_dir)
        return HostCompletionSettlement(
            launch_result=FollowupLaunchResult(launched=False, host_completed=True)
        )

    settlement.finish_and_die(COMPLETED, "final-state")
    monkeypatch.setattr(settlement_module, "settle_host_completion", complete)

    assert _sweep() == ["completed"]
    assert _sweep() == []

    assert completions == [settlement.artifacts_dir]
    assert settlement.spawns == []
    assert settlement.done["monitor_followup_outcome"] == "host-completed"


@pytest.mark.parametrize("finalizing", [False, True])
def test_host_completion_does_not_run_after_a_restart(
    finalizing: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(
        tmp_path,
        monkeypatch,
        continuation_frozen_policy=_COMPLETE_POLICY,
        monitor_next_action=None,
    )
    settlement.finish_and_die(COMPLETED, "final-state")
    if finalizing:
        settlement.update_meta(monitor_host_completion_status="finalizing")
    settlement.restart_machine()
    monkeypatch.setattr(
        settlement_module,
        "settle_host_completion",
        lambda *_a, **_k: pytest.fail("host completion ran after a restart"),
    )

    assert _sweep() == ["completed"]

    assert settlement.spawns == []
    assert settlement.done["monitor_followup_outcome"] == "not-launchable"
    error = settlement.done["monitor_followup_error"]
    if finalizing:
        # Commits may exist, and resume refuses to retry them.
        assert settlement.done["monitor_host_completion_status"] == "needs_attention"
        assert "monitor resume" not in error
        assert "sase monitor show abc123" in error
    else:
        assert "sase monitor resume abc123 -m MODEL" in error
        assert len(_resume(settlement, monkeypatch)) == 1


def test_a_finished_host_completion_is_recorded_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(
        tmp_path, monkeypatch, continuation_frozen_policy=_COMPLETE_POLICY
    )
    settlement.finish_and_die(COMPLETED, "final-state")
    persist_host_completion_receipt(settlement.artifacts_dir, {"status": "completed"})
    settlement.restart_machine()

    assert _sweep() == ["completed"]

    assert settlement.spawns == []
    assert settlement.done["monitor_followup_outcome"] == "host-completed"


# --- Records this pass must not touch --------------------------------------


@pytest.mark.parametrize("boundary", ["final-state", "settled"])
def test_a_pending_hijack_is_left_for_the_hijack(
    boundary: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch)
    settlement.finish_and_die(FAILED, boundary)
    write_user_kill_intent(
        settlement.artifacts_dir,
        pid=os.getpid(),
        source="agent_hijack",
        mode="hijack",
        hijack_id="pending-hijack",
    )
    before = settlement.files()

    # Not reported either, or a polling reader would refresh on every pass.
    assert _sweep() == []
    assert settlement.files() == before


def test_a_dismissed_monitor_is_not_settled_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dismissing a member deletes ``done.json`` and ``workflow_state.json``."""
    settlement = make_settlement(tmp_path, monkeypatch)
    settlement.finish(FAILED)
    settlement.child_adopts()
    for name in ("done.json", "workflow_state.json"):
        (Path(settlement.artifacts_dir) / name).unlink()
    before = settlement.files()

    assert _sweep() == []
    list_monitors(project="proj")
    assert settlement.files() == before


# --- Incomplete evidence ---------------------------------------------------


def test_a_monitor_without_a_frozen_result_ends_at_its_last_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(
        tmp_path,
        monkeypatch,
        monitor_next_action=None,
        monitor_continuation_protocol="legacy",
    )
    settlement.finish_and_die(FAILED, "final-state")
    assert "continuation_monitor_result_path" not in settlement.meta
    # 90 seconds after the command started.
    last_output = 1786550490.0
    os.utime(Path(settlement.artifacts_dir) / "live_reply.md", (0, last_output))

    assert _sweep() == ["failed"]

    assert settlement.meta["stopped_at"] == "2026-08-12T16:01:30+00:00"
    assert settlement.done["monitor_elapsed_seconds"] == 90.0


def test_a_monitor_from_before_delivery_records_is_never_relaunched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(
        tmp_path, monkeypatch, monitor_continuation_protocol="legacy"
    )
    settlement.finish_and_die(FAILED, "final-state")

    assert _sweep() == ["failed"]

    assert settlement.spawns == []
    assert settlement.done["monitor_followup_outcome"] == "not-launchable"
    assert "predates" in settlement.done["monitor_followup_error"]
    assert len(_resume(settlement, monkeypatch)) == 1


def test_a_recorded_agent_proves_an_old_monitor_launched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(
        tmp_path, monkeypatch, monitor_continuation_protocol="legacy"
    )
    settlement.finish_and_die(FAILED, "agent-name")

    assert _sweep() == ["failed"]

    assert len(settlement.spawns) == 1
    assert settlement.done["monitor_followup_outcome"] == "launched"


def test_a_launch_that_raises_does_not_stop_the_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch)
    settlement.finish_and_die(FAILED, "final-state")
    other = make_starter_agent(
        "proj",
        "20260812110000",
        "beta--mon",
        agent_session="beta",
        agent_session_role="monitor",
        monitor_id="beta00001",
        monitor_state="failed",
        monitor_settled=False,
        monitor_exit_code=1,
        pid=DEAD_PID,
    )
    settlement.members.append(other)
    update_agent_artifact_index_for_marker_mutation(other)

    def refuse(**_kwargs: object) -> None:
        raise LookupError("no such\nworkspace")

    with monkeypatch.context() as patch:
        patch.setattr(followup_module, "spawn_agent_subprocess", refuse)
        assert _sweep() == ["failed", "failed"]

    assert (Path(other) / "done.json").exists()
    assert settlement.done["monitor_followup_outcome"] == "not-launchable"
    error = settlement.done["monitor_followup_error"]
    assert "no such workspace" in error
    assert settlement.delivery["disposition"] == "needs_attention"
    list_monitors(project="proj")
    assert settlement.spawns == []
    assert len(_resume(settlement, monkeypatch)) == 1


def test_a_settlement_error_is_not_blamed_on_a_missing_followup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.monitor.settlement_recovery as recovery_module

    settlement = make_settlement(tmp_path, monkeypatch, monitor_next_action=None)
    settlement.finish_and_die(FAILED, "final-state")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise LookupError("claim store unavailable")

    monkeypatch.setattr(recovery_module, "settle_claim_and_followup", fail)

    assert _sweep() == ["failed"]

    assert "monitor_followup_outcome" not in settlement.done
    assert "claim store unavailable" in settlement.done["monitor_followup_error"]


def test_the_claim_a_followup_took_over_is_left_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement = make_settlement(tmp_path, monkeypatch)
    settlement.finish_and_die(FAILED, "receipt")
    moved = WorkspaceClaim(
        3, "ace(run)-child", "acme", pid=os.getpid(), artifacts_timestamp="child"
    )
    write_project_file("proj", running_claims=[moved])

    assert _sweep() == ["failed"]

    assert settlement.done["monitor_followup_outcome"] == "launched"
    assert "monitor_followup_error" not in settlement.done
    assert [
        (claim.workflow, claim.pid, claim.pinned)
        for claim in get_claimed_workspaces(settlement.project_file)
    ] == [(moved.workflow, moved.pid, moved.pinned)]
