"""Stopping the pending gate of a canceled bead."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import (
    MemberStop,
    find_targets,
    inspect_bead_agents,
    members,
    prepare_save,
    stop_member,
)
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.process_tree import process_is_running
from sase.axe.run_agent_helpers_artifacts import update_meta_fields
from sase.finalizers._commit_expectation_member_turns import (
    settle_gate_turn_commit_expectation,
)
from sase.gate_turn.lane_lock import gate_lane_lock
from sase.notification_gates.decision import accept_gate_decision
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.models import GateError
from sase.notification_gates.service import create_gate
from sase.running_field import WorkspaceClaim
from sase.turns.followup import FollowupLaunchResult
from sase.workspace_provider.snapshot import restore_git_snapshot
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    finish,
    live_process,  # noqa: F401 (registers the process fixture)
)
from tests._bead_stop_save_helpers import (
    WORKSPACE,
    claims,
    kill,
    make_repo,
    project_file,
    write_baseline,
)
from tests.gate_turn._settlement_followup_helpers import (
    gate_spec,
    make_gate_turn_member,
)

#: A gate whose author wants an agent to start, whatever becomes of it.
TURN: dict[str, Any] = {
    "pending_status": "GATE",
    "settled_status": "GATED",
    "next": {"prompt": "Go on."},
    "branches": {"stopped": {"status": "STOPPED", "prompt": "Ask again."}},
}


@dataclass
class CarriedGate:
    """A gate that took over its creator's workspace and unfinished work."""

    bead_id: str
    member: str
    bundle: Path
    checkout: Path
    creator_pid: int
    claim: WorkspaceClaim

    @property
    def target(self) -> TurnTarget:
        [target] = [
            target
            for target in find_targets(PROJECT, [self.bead_id]).targets
            if target.turn.identity.artifacts_dir == self.member
        ]
        return target

    @property
    def state(self) -> str:
        return str(read_json(self.member, "agent_meta.json")["gate_state"])

    @property
    def is_untouched(self) -> bool:
        """Return whether the gate waits as before, with its claim as it was."""
        return (
            self.state == "pending"
            and not (self.bundle / "cancellation.json").exists()
            and claims() == [self.claim]
        )


MakeGate = Callable[..., CarriedGate]


@pytest.fixture(name="launches")
def followup_launches(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the follow-up agents that a settling gate starts."""
    started: list[str] = []

    def launch(artifacts_dir: str, *_args: Any, **_kwargs: Any) -> FollowupLaunchResult:
        started.append(artifacts_dir)
        return FollowupLaunchResult(launched=True, agent_name="lane--1")

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", launch
    )
    return started


@pytest.fixture(name="make_gate")
def gate_factory(
    world: CancelWorld, process: LiveProcess, tmp_path: Path, launches: list[str]
) -> MakeGate:
    def make(
        *, creator_lives: bool = False, named: bool = True, **spec: Any
    ) -> CarriedGate:
        creator = process()
        if not creator_lives:
            kill(creator["pid"])
        checkout = make_repo(tmp_path / "workspaces" / "proj_7")
        (checkout / "tracked.txt").write_text("carried\n", encoding="utf-8")
        task = world.task()
        clan = {"agent_clan": "old", "agent_clan_generation": "g1"}
        creator_turn = world.turn(**{"bead_id": task}, **clan, **creator)
        finish(creator_turn, "gate")
        gate = create_gate(gate_spec("gate-1", turn=TURN, **spec))
        member = make_gate_turn_member(
            "gate-1", gate.bundle_path, turn=TURN, workspace_num=WORKSPACE
        )
        update_meta_fields(
            member,
            {
                **({"launch_bead_id": task} if named else clan),
                "workspace_dir": str(checkout),
                "cl_name": PROJECT,
                "gate_creator_claim_pid": creator["pid"],
                "gate_creator_claim_workflow": "ace(run)",
                "gate_creator_claim_cl_name": PROJECT,
                "gate_creator_claim_artifacts_timestamp": Path(creator_turn).name,
                "parent_timestamp": Path(creator_turn).name,
            },
        )
        write_baseline(member, checkout)
        row = WorkspaceClaim(
            WORKSPACE, "ace-gate", PROJECT, creator["pid"], Path(member).name
        )
        Path(project_file()).write_text(
            f"RUNNING:\n{row.to_line()}\n", encoding="utf-8"
        )
        [claim] = claims()
        world.cancel(task)
        return CarriedGate(
            task, member, gate.bundle_path, checkout, creator["pid"], claim
        )

    return make


def accept(gate: CarriedGate) -> None:
    """Answer the gate, and leave its command running."""
    accept_gate_decision(gate.bundle, ["cleanup"], {}, source="test")


def after_saving(monkeypatch: pytest.MonkeyPatch, happen: Callable[[], object]) -> None:
    """Let something happen between the save and the last look before the stop."""

    def save(target: TurnTarget) -> Any:
        saved = prepare_save(target)
        happen()
        return saved

    monkeypatch.setattr(members, "prepare_save", save)


@pytest.mark.parametrize("named", [True, False], ids=["launch-bead", "older-clan"])
def test_a_pending_gate_is_canceled_and_its_carried_work_is_saved(
    make_gate: MakeGate, launches: list[str], tmp_path: Path, named: bool
) -> None:
    gate = make_gate(named=named)

    stop = stop_member(gate.target)

    assert (stop.status, stop.reason) == (
        "stopped",
        f"bead {gate.bead_id} was canceled",
    )
    assert gate.state == "stopped" and not launches
    assert stop.save is not None and not stop.save.errors
    [saved] = stop.save.saved
    restore_git_snapshot(saved.ref, tmp_path / "restored")
    assert (tmp_path / "restored" / "tracked.txt").read_text() == "carried\n"
    assert claims() == []

    report = inspect_bead_agents(PROJECT, [gate.bead_id])
    [agent] = [agent for agent in report.agents if agent.key == gate.member]
    assert (agent.outcome, agent.reason) == ("stopped", stop.reason)
    assert agent.saved == stop.save.saved and not report.remaining


def test_stopping_it_again_changes_nothing(
    make_gate: MakeGate, launches: list[str]
) -> None:
    gate = make_gate()
    first = stop_member(gate.target)
    done = read_json(gate.member, "done.json")
    assert stop_member(gate.target) == first
    assert read_json(gate.member, "done.json") == done and not launches


def test_a_canceled_gate_owes_nobody_a_commit(make_gate: MakeGate) -> None:
    gate = make_gate()
    stamp = {"mode": "required", "source": "role:code", "assignment_id": "a-1"}
    update_meta_fields(gate.member, {"commit_expectation": stamp})
    stop_member(gate.target)
    status = settle_gate_turn_commit_expectation(gate.member)
    assert status is not None and status.status == "pending"


def test_the_creator_is_never_signalled(make_gate: MakeGate) -> None:
    """It may still be committing, and gives up its files only when it is done."""
    gate = make_gate(creator_lives=True)
    identity = gate.target.turn.identity

    stop = stop_member(gate.target)

    assert (stop.status, stop.survivor_pids) == ("pending", (gate.creator_pid,))
    assert gate.state == "stopped" and process_is_running(gate.creator_pid)
    [held] = claims()
    assert held.pinned

    kill(gate.creator_pid)
    [target] = [
        target
        for target in find_targets(PROJECT, [gate.bead_id]).targets
        if target.turn.identity.artifacts_dir == identity.artifacts_dir
    ]
    assert stop_member(target).status == "stopped"
    assert claims() == []


def test_a_gate_that_is_being_created_is_left_for_later(make_gate: MakeGate) -> None:
    gate = make_gate()
    with gate_lane_lock(PROJECT, "lane"):
        stop = stop_member(gate.target)
    assert stop == MemberStop("pending", "its gate is still being created")
    assert gate.is_untouched
    assert stop_member(gate.target).status == "stopped"


def test_an_accepted_command_finishes_under_its_owner(make_gate: MakeGate) -> None:
    gate = make_gate()
    accept(gate)
    stop = stop_member(gate.target)
    assert stop == MemberStop("finishing", "its gate was already answered")
    assert gate.is_untouched


def test_an_answer_that_was_given_first_is_kept(make_gate: MakeGate) -> None:
    gate = make_gate()
    execute_gate_selection(gate.bundle, ["cleanup"], {}, source="test")
    response = (gate.bundle / "response.json").read_text(encoding="utf-8")
    assert stop_member(gate.target).status == "finishing"
    assert (gate.bundle / "response.json").read_text(encoding="utf-8") == response
    assert gate.is_untouched


@pytest.mark.parametrize("seen", [True, False], ids=["seen", "not-seen"])
def test_an_answer_that_wins_the_race_keeps_the_gate(
    make_gate: MakeGate, monkeypatch: pytest.MonkeyPatch, seen: bool
) -> None:
    gate = make_gate()
    if seen:
        after_saving(monkeypatch, lambda: accept(gate))
    else:
        # The answer lands after the last look, so only the gate's API knows.
        monkeypatch.setattr(members, "_check", _then(members._check, 2, gate))

    stop = stop_member(gate.target)

    assert (stop.status, stop.reason) == ("finishing", "its gate was already answered")
    assert gate.is_untouched


def _then(check: Any, call: int, gate: CarriedGate) -> Any:
    calls: list[int] = []

    def checked(target: TurnTarget) -> Any:
        result = check(target)
        calls.append(1)
        if len(calls) == call:
            accept(gate)
        return result

    return checked


def test_a_reopened_bead_keeps_its_gate(
    world: CancelWorld, make_gate: MakeGate, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = make_gate()
    target = gate.target
    after_saving(monkeypatch, lambda: world.store.open(gate.bead_id))
    assert stop_member(target).status == "left_alone"
    assert gate.is_untouched


def test_a_hold_that_a_crash_left_goes_when_the_bead_is_reopened(
    world: CancelWorld, make_gate: MakeGate
) -> None:
    gate = make_gate()
    target = gate.target
    assert prepare_save(target).ok and not gate.is_untouched
    world.store.open(gate.bead_id)
    assert stop_member(target).status == "left_alone"
    assert gate.is_untouched


def test_an_ordinary_agent_turn_is_refused(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    worker = process()
    world.turn(task, **worker, **RUNNING)
    world.cancel(task)
    [target] = find_targets(PROJECT, [task]).targets
    with pytest.raises(ValueError, match="neither a gate nor a monitor"):
        stop_member(target)
    assert process_is_running(worker["pid"])


def test_a_gate_whose_accepted_command_failed_can_still_be_canceled(
    make_gate: MakeGate, launches: list[str]
) -> None:
    """Otherwise it would wait for a person who no longer wants it."""
    gate = make_gate(failing_options=("cleanup",))
    with pytest.raises(GateError):
        execute_gate_selection(gate.bundle, ["cleanup"], {}, source="test")
    assert stop_member(gate.target).status == "stopped"
    assert gate.state == "stopped" and not launches


@pytest.mark.parametrize(
    "broken",
    [
        "sase.gate_turn.cancel.settle_gate_turn",
        "sase.agent.bead_stop.members.finish_save",
    ],
)
def test_a_crash_after_the_cancel_is_picked_up_by_the_next_call(
    make_gate: MakeGate, launches: list[str], broken: str
) -> None:
    gate = make_gate()
    target = gate.target
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(broken, _crash)
        assert stop_member(target).status == "pending"
    [held] = claims()
    assert held.pinned

    stop = stop_member(gate.target)

    assert stop.status == "stopped" and stop.save is not None and stop.save.saved
    assert claims() == [] and not launches


def _crash(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("the process died here")


def test_another_gate_in_the_same_directory_is_not_canceled(
    make_gate: MakeGate,
) -> None:
    gate = make_gate()
    target = gate.target
    update_meta_fields(gate.member, {"gate_id": "gate-2"})
    assert stop_member(target).status == "pending"
    assert gate.is_untouched
