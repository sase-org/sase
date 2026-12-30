"""A launch settles who has the bead before it takes a workspace."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent._runner_start_values import launch_value_fits
from sase.agent.bead_takeover import (
    BeadTakeoverPermission,
    BeadTakeoverRefusedError,
    consume_bead_takeover_permission,
)
from sase.agent.launch_executor import (
    LaunchExecutionContext,
    LaunchSpawnRequest,
    execute_launch_plan,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.bead.model import Status
from sase.bead.relaunch_hold import (
    acquire_relaunch_bead_holds,
    attach_relaunch_hold_procs,
    transition_relaunch_holds_to_launching,
)
from sase.core.agent_launch_facade import plan_fake_fanout
from tests._bead_cancel_helpers import PROJECT
from tests._bead_queue_helpers import QueuedLaunch, bead_unit
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    index_turns,
    live_process,  # noqa: F401 (registers the process fixture)
    write_marker,
)
from tests._bead_takeover_helpers import (
    TakeoverWorld,
    takeover_world,  # noqa: F401 (registers the world fixture)
)
from tests._launch_admission_helpers import add_proc_record, agent_result


def test_a_bead_of_a_dead_agent_may_be_taken_over(world: TakeoverWorld) -> None:
    world.ended_turn("old", outcome="killed")
    bead = world.held_bead("old")

    permission = world.launch(bead)

    assert permission is not None
    assert (permission.bead_id, permission.assignee) == (bead, "old")


def test_a_running_agent_keeps_its_bead(
    world: TakeoverWorld, process: LiveProcess
) -> None:
    world.turn(name="old", **RUNNING, **process())
    index_turns()
    bead = world.held_bead("old")

    assert world.refused(bead) == (
        f"Nothing was started for bead {bead}: old is working on it.\n"
        "To stop it first: sase agent kill -n old\n"
        "Then try again two minutes later."
    )


def test_an_unanswered_plan_keeps_the_bead_of_its_planner(
    world: TakeoverWorld,
) -> None:
    world.ended_turn("old", outcome="gate", agent_session="old")
    world.turn(
        name="old--gate",
        agent_session="old",
        agent_session_role="gate",
        turn_kind="gate",
        gate_id="gate-1",
        gate_kind="plan",
        gate_state="pending",
    )
    index_turns()
    bead = world.held_bead("old")

    refusal = world.refused(bead)

    assert "old--gate is waiting for you to answer its gate" in refusal
    assert "sase agent kill -n old--gate" in refusal


def test_a_parked_hijack_keeps_its_bead(world: TakeoverWorld) -> None:
    world.ended_turn("old", outcome="hijacked")
    world.monkeypatch.setattr(
        "sase.agent.hijack.custody.held_record_for_agent",
        lambda name: {"state": "held"} if name == "old" else None,
    )
    bead = world.held_bead("old")

    # ``sase agent kill`` refuses a hijacked agent and names the same command.
    assert world.refused(bead) == (
        f"Nothing was started for bead {bead}: "
        "old was hijacked and is parked with its work.\n"
        "Choose how it goes on with: sase agent recover old\n"
        "Or give it up with: sase agent recover old -a dismiss"
    )


def test_a_reboot_pause_keeps_its_bead_and_is_no_hijack(world: TakeoverWorld) -> None:
    world.ended_turn("old", outcome="hijacked")
    record = {"state": "held", "origin": "reboot", "restart_id": "restart-1"}
    world.monkeypatch.setattr(
        "sase.agent.hijack.custody.held_record_for_agent",
        lambda name: record if name == "old" else None,
    )
    bead = world.held_bead("old")

    assert world.refused(bead) == (
        f"Nothing was started for bead {bead}: "
        "a restart paused old, and it is parked with its work.\n"
        "Continue it with: sase reboot resume old\n"
        "Or give it up with: sase agent recover old -a dismiss"
    )


@pytest.mark.parametrize(
    ("state", "why"),
    [
        ("held", "old was hijacked and is parked with its work"),
        ("resolving", "old is being recovered"),
    ],
)
def test_a_hijack_with_a_pending_recovery_says_who_acts_next(
    world: TakeoverWorld, state: str, why: str
) -> None:
    """A real hijack writes ``recovery`` beside its outcome, unlike the case above."""
    turn = world.ended_turn("old", outcome="hijacked")
    done = Path(turn) / "done.json"
    recovery = {"kind": "hijack", "hijack_id": "hijack-old", "state": "pending"}
    done.write_text(json.dumps({**json.loads(done.read_text()), "recovery": recovery}))
    index_turns()
    world.monkeypatch.setattr(
        "sase.agent.hijack.custody.held_record_for_agent",
        lambda name: {"state": state} if name == "old" else None,
    )

    assert why in world.refused(world.held_bead("old"))


def test_an_agent_that_just_ended_keeps_its_bead_for_two_minutes(
    world: TakeoverWorld,
) -> None:
    world.ended_turn("old", ago=30)
    bead = world.held_bead("old")

    refusal = world.refused(bead)

    assert "old ended less than two minutes ago" in refusal
    [seconds] = re.findall(r"Try again in (\d+) seconds", refusal)
    assert 60 < int(seconds) <= 90


def test_an_agent_of_another_machine_keeps_its_bead(world: TakeoverWorld) -> None:
    world.ended_turn("old", source_machine="apollo")
    bead = world.held_bead("old")

    refusal = world.refused(bead)

    assert "old ran on another machine" in refusal
    assert f"sase bead open {bead}" in refusal


def test_an_agent_nobody_knows_keeps_its_bead(world: TakeoverWorld) -> None:
    index_turns()
    bead = world.held_bead("somebody")

    refusal = world.refused(bead)

    assert "nothing here proves that this agent has ended" in refusal
    assert f"sase bead open {bead}" in refusal


def test_an_agent_that_waits_to_start_keeps_the_bead_it_reserved(
    world: TakeoverWorld, process: LiveProcess
) -> None:
    turn = world.turn(name="old", **process())
    write_marker(turn, "waiting.json", {"waiting_for": ["builder"]})
    index_turns()
    bead = world.held_bead("old", Status.CLAIMED)

    assert "old is waiting to start" in world.refused(bead)


def test_an_unfinished_close_keeps_the_bead(world: TakeoverWorld) -> None:
    bead = world.failed_close("old")
    assert world.store.show(bead).status is Status.OPEN

    refusal = world.refused(bead)

    assert "old finished its work on it, but the work could not be" in refusal
    assert "Its work is in: /evidence/work.patch" in refusal
    assert f"%id(@, session=old, bead={bead}) #fork:old" in refusal
    assert f"sase bead update {bead} -s in_progress -a ''" in refusal


def test_an_automatic_restart_never_takes_a_bead_over(world: TakeoverWorld) -> None:
    world.ended_turn("new")
    bead = world.held_bead("new")

    refusal = world.refused(bead, "old", SASE_AUTO_RESTART_PROVENANCE='{"by": "x"}')

    assert "an automatic restart never takes a bead over" in refusal


@pytest.mark.parametrize("ago", [30, 3600])
def test_the_agent_itself_and_its_session_keep_working(
    world: TakeoverWorld, ago: float
) -> None:
    world.ended_turn("old", ago=ago)
    held = world.held_bead("old")
    unfinished = world.failed_close("old")

    for bead in (held, unfinished):
        assert world.launch(bead, "old") is None
        assert world.launch(bead, "old--2") is None


def test_beads_that_nobody_holds_need_no_permission(world: TakeoverWorld) -> None:
    free = world.task()
    closed = world.held_bead("old")
    world.store.close([closed])

    assert world.launch(free) is None
    assert world.launch(closed) is None
    assert world.launch("beads-99") is None


def test_callers_that_settle_ownership_themselves_are_left_alone(
    world: TakeoverWorld,
) -> None:
    bead = world.held_bead("somebody")
    index_turns()

    assert world.launch(bead, SASE_BEAD_ID=bead) is None
    assert world.launch(bead, SASE_ESCALATION_LINEAGE_JSON="{}") is None
    # A forced reuse of one name says nothing about a bead of another agent.
    world.refused(bead, SASE_BEAD_ID=bead, SASE_AGENT_FORCE_REUSE_BEAD="{}")


def test_an_inherited_permission_is_dropped(world: TakeoverWorld) -> None:
    bead = world.task()
    env = BeadTakeoverPermission(bead, "old").env()

    assert world.launch(bead, **env) is None


def test_the_hold_of_a_relaunch_does_not_stop_that_relaunch(
    world: TakeoverWorld,
) -> None:
    world.ended_turn("old")
    bead = world.held_bead("old")
    add_proc_record("proc-1")
    assert acquire_relaunch_bead_holds("op", [(PROJECT, bead)])
    assert transition_relaunch_holds_to_launching("op", launch_id="launch-1")
    assert attach_relaunch_hold_procs("op", launch_id="launch-1", proc_ids=["proc-1"])

    assert "old is being relaunched" in world.refused(bead)
    world.monkeypatch.setenv("SASE_PROC_ID", "proc-1")
    permission = world.launch(bead)

    assert permission is not None
    assert permission.launch_proc_id == "proc-1"


def _execute(world: TakeoverWorld, bead: str) -> list[LaunchSpawnRequest]:
    spawned: list[LaunchSpawnRequest] = []

    def spawn(request: LaunchSpawnRequest) -> AgentLaunchResult:
        spawned.append(request)
        return agent_result(world.root)

    execute_launch_plan(
        plan_fake_fanout("single", [f"%id(newcomer, bead={bead}) Do it"]),
        LaunchExecutionContext(
            cl_name="change", project_file="/project.sase", project_name=PROJECT
        ),
        spawn=spawn,
    )
    return spawned


def test_a_refused_launch_takes_no_workspace(world: TakeoverWorld) -> None:
    index_turns()
    bead = world.held_bead("somebody")
    with (
        patch("sase.running_field.claim_next_axe_workspace") as workspace,
        pytest.raises(BeadTakeoverRefusedError),
    ):
        _execute(world, bead)
    workspace.assert_not_called()


def test_an_allowed_launch_hands_the_permission_to_its_runner(
    world: TakeoverWorld,
) -> None:
    # The launch gives names as short as "old" a longer spelling.
    world.ended_turn("earlier_agent")
    bead = world.held_bead("earlier_agent")
    with (
        patch("sase.running_field.claim_next_axe_workspace", return_value=10),
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/workspace/10", None),
        ),
    ):
        [request] = _execute(world, bead)

    env = request.extra_env
    assert env is not None
    assert launch_value_fits(
        "SASE_AGENT_BEAD_TAKEOVER", env["SASE_AGENT_BEAD_TAKEOVER"]
    )
    assert consume_bead_takeover_permission(env, bead) == BeadTakeoverPermission(
        bead, "earlier_agent"
    )
    assert "SASE_AGENT_BEAD_TAKEOVER" not in env


def test_a_queued_launch_that_is_refused_ends_with_the_reason(
    world: TakeoverWorld,
) -> None:
    bead = world.held_bead("somebody")
    queue = QueuedLaunch(world.root, (bead_unit("one", bead),), waited=True)

    def dispatch(*_args: object) -> object:
        raise BeadTakeoverRefusedError("somebody has it")

    queue.admit(dispatch)

    assert queue.phases() == {"one": "launch_error"}
    assert queue.journal()[-1]["message"] == "somebody has it"
