"""A planned restart that did not happen. Its paused agents go on, once."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent._user_kill_intent import user_kill_intent_path
from sase.agent.hijack import ledger
from sase.core.agent_hold_facade import (
    agent_hold_blocks_candidate,
    arm_agent_hold,
    peek_active_agent_holds,
)
from sase.core.machine_restart_facade import begin_planned_restart
from sase.reboot import _pause_stop, launch_hold, pause, recovery, rollback, successor
from sase.reboot.errors import RebootStateMoved
from sase.reboot.facts import pause_hijack_id, read_claims
from sase.reboot.launch_hold import LaunchHold, release_launch_hold
from sase.reboot.owner import RebootOwned, RebootOwner, own_reboot
from sase.reboot.pause import pause_turn
from sase.reboot.readiness import Readiness
from sase.reboot.recovery import RecoveryPass
from sase.reboot.rollback import SHUTDOWN_SECONDS, Rollback, roll_back
from sase.reboot.status import agent_statuses, next_step
from sase.reboot.store import RebootStore
from tests._reboot_helpers import Agents, Machine, write_json
from tests.test_reboot_successor import Interrupted, Paused, _plan_same_boot


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paused:
    """One working agent, and a restart that is about to pause it."""
    work = _plan_same_boot(tmp_path, monkeypatch)
    monkeypatch.setattr(
        successor,
        "RecoveryDeps",
        lambda: replace(work.txn.deps(), load_subject=None),
    )
    work.txn.hijack_id = pause_hijack_id("planned", work.key)
    return work


def _tick(work: Paused) -> RecoveryPass:
    """One pass of the job, which knows only what is on disk."""
    return recovery.recover(work.machine.store, seconds=30)


def _state(work: Paused) -> str:
    record = work.machine.state().record
    assert record is not None
    return str(record["state"])


def _roll_back(work: Paused, **options: Any) -> Rollback:
    with own_reboot(work.machine.store) as owner:
        return roll_back(owner, "planned", reason="you called it off", **options)


def _is_untouched(work: Paused) -> bool:
    (claim,) = read_claims(work.turn.project_file)
    return (
        claim.to_line().strip() == work.turn.claim
        and not user_kill_intent_path(work.key).exists()
        and not ledger.list_active_records()
        and not work.txn.provider_calls
    )


# --- Whose restart it is ----------------------------------------------------


def test_only_one_operation_owns_the_restart(work: Paused) -> None:
    before = work.machine.store.path.read_bytes()
    with own_reboot(work.machine.store) as owner:
        owner.check()
        with pytest.raises(RebootOwned), own_reboot(work.machine.store):
            pytest.fail("two owners")
        # However long its owner takes, the job leaves the restart alone.
        work.machine.now += 7200
        assert _tick(work) == RecoveryPass(planned=True)
        assert work.machine.store.path.read_bytes() == before
    with pytest.raises(RebootOwned):
        owner.check()
    with pytest.raises(RebootOwned):
        roll_back(owner, "planned", reason="late", seconds=1)
    assert _tick(work).canceled


_OWNER = """
import os, subprocess, sys, time
from sase.reboot.owner import own_reboot
from sase.reboot.store import RebootStore
with own_reboot(RebootStore("athena")):
    child = os.fork()
    if child == 0:
        time.sleep(60)
    other = subprocess.Popen(["sleep", "60"], close_fds=False)
    print(child, other.pid, flush=True)
    sys.stdin.read()
"""


def test_the_children_of_a_dead_owner_do_not_keep_the_restart(work: Paused) -> None:
    owner = subprocess.Popen(
        [sys.executable, "-c", _OWNER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert owner.stdin and owner.stdout
    children = [int(pid) for pid in owner.stdout.readline().split()]
    try:
        assert len(children) == 2
        with pytest.raises(RebootOwned), own_reboot(work.machine.store):
            pytest.fail("two owners")
        owner.kill()
        owner.wait(timeout=30)
        for pid in children:
            os.kill(pid, 0)
        with own_reboot(work.machine.store) as mine:
            mine.check()
    finally:
        for pid in children:
            os.kill(pid, signal.SIGKILL)
        owner.stdin.close()
        owner.stdout.close()


# --- The hold on launches ---------------------------------------------------


def _holds(machine: Machine) -> list[str]:
    return [h["armer"]["key"] for h in peek_active_agent_holds(now=machine.now)]


def _arm_other(machine: Machine) -> str:
    """Arm a hold of a person, from the same process as the restart."""
    armer = {"kind": "cli", "key": "cli:athena:1", "display": "me", "project": "proj"}
    hold = arm_agent_hold(
        armer={**armer, "pid": os.getpid()},
        names=["somebody"],
        ttl_seconds=36_000,
        now=machine.now,
    )
    return str(hold.record["armer"]["key"])


def test_the_hold_covers_the_machine_and_ends_alone(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = work.machine
    other = _arm_other(machine)
    queued = str(work.txn.root / "queued")
    monkeypatch.setattr(
        "sase.core.agent_hold_facade._capture_pending_targets",
        lambda **kw: _capture(queued),
    )
    with own_reboot(machine.store) as owner:
        hold = LaunchHold(owner, "planned")
        with pytest.raises(ValueError, match="never armed"):
            hold.renew()
        hold.arm()
        assert _holds(machine) == [other, "reboot:planned"]
        (armed,) = [
            row
            for row in peek_active_agent_holds(now=machine.now)
            if row["armer"]["key"] == "reboot:planned"
        ]
        assert armed["armer"]["pid"] == os.getpid() and armed["scope"]["kind"] == "host"
        stranger = {"project": "elsewhere", "artifact_dirs": [], "tribes": []}
        for candidate in (
            # Launched in the very second of the hold, and queued long before.
            {**stranger, "created_at": float(int(machine.now))},
            {**stranger, "created_at": 1.0, "artifact_dirs": [queued]},
        ):
            assert agent_hold_blocks_candidate(armed, candidate)

        # A long wait renews it, up to the longest hold there may be.
        start = machine.now
        while machine.now < start + 11.9 * 3600:
            machine.now += 240
            assert hold.renew()
        machine.now = start + 12 * 3600
        assert not hold.renew()
    machine.now = start + 60
    record = machine.state().record
    assert record and release_launch_hold(record) and not release_launch_hold(record)
    assert _holds(machine) == [other]


def _capture(directory: str) -> Any:
    from sase.core.agent_hold_types import PendingCapture

    return PendingCapture(
        artifact_dirs=(directory,),
        waiting_count=0,
        queued_count=1,
        skipped_running_count=0,
    )


@pytest.mark.parametrize("point", ["before", "after"])
def test_a_crash_while_arming_leaves_no_hold(
    work: Paused, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    other = _arm_other(work.machine)
    arm = launch_hold.arm_agent_hold

    def interrupt(**options: Any) -> None:
        if point == "after":
            arm(**options)
        raise Interrupted

    with own_reboot(work.machine.store) as owner, monkeypatch.context() as patch:
        patch.setattr(launch_hold, "arm_agent_hold", interrupt)
        with pytest.raises(Interrupted):
            LaunchHold(owner, "planned").arm()
    assert ("reboot:planned" in _holds(work.machine)) == (point == "after")
    assert _tick(work).canceled
    assert _holds(work.machine) == [other]
    with own_reboot(work.machine.store) as owner, pytest.raises(RebootStateMoved):
        LaunchHold(owner, "planned").arm()


def test_a_restart_that_begins_during_a_pass_keeps_its_hold(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The job looked right before the command began the restart.
    monkeypatch.setattr(recovery, "roll_back_abandoned", lambda *a, **kw: None)
    with own_reboot(work.machine.store) as owner:
        LaunchHold(owner, "planned").arm()
        assert not _tick(work).settled
        assert _holds(work.machine) == ["reboot:planned"]
    assert _state(work) == "pausing" and _is_untouched(work)


def test_agents_continue_only_after_the_hold_is_gone(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    with own_reboot(work.machine.store) as owner:
        LaunchHold(owner, "planned").arm()
    assert pause_turn(work.machine.store, "planned", work.turn).work_saved

    def busy(*args: Any, **options: Any) -> None:
        raise ValueError("the hold store is busy")

    with monkeypatch.context() as patch:
        patch.setattr(launch_hold, "release_agent_hold", busy)
        done = _tick(work)
    assert not done.canceled and "busy" in done.warnings[0]
    assert _state(work) == "canceling" and not work.txn.provider_calls

    continue_turn = rollback.continue_turn

    def check(*args: Any, **options: Any) -> Any:
        assert _holds(work.machine) == []
        return continue_turn(*args, **options)

    monkeypatch.setattr(rollback, "continue_turn", check)
    assert _tick(work).canceled
    assert len(work.txn.provider_calls) == 1


# --- Whoever ran it is gone -------------------------------------------------


def test_nothing_was_paused_yet(work: Paused) -> None:
    with work.machine.store.change("planned") as change:
        # As it is before `pausing_began`.
        assert change.state.record
        record = {**change.state.record, "state": "preparing"}
        change.state = replace(change.state, record=record)
    done = _tick(work)
    assert done.canceled and _state(work) == "canceled"
    assert _is_untouched(work) and work.row()["state"] == "listed"
    (agent,) = agent_statuses(work.machine.state()).values()
    assert (agent.status, agent.action) == ("unchanged", None)
    before = work.machine.store.path.read_bytes()
    assert _tick(work) == RecoveryPass()
    # The caller can still ask for it, if the job was faster.
    assert _roll_back(work, seconds=5) == Rollback(finished=True)
    assert work.machine.store.path.read_bytes() == before


_UNTOUCHED = ("agent_pausing", "claim_target_slot_locked", "create_record")


@pytest.mark.parametrize(
    "point",
    [
        *_UNTOUCHED,
        "write_stop_intent",
        "pin_claim",
        "begin_stop",
        "terminate_with_retry",
        "ensure_hijacked_settlement",
        "record_save",
        "confirmed_stop",
        "agent_paused",
    ],
)
def test_the_command_dies_anywhere_in_a_pause(
    work: Paused, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    from sase.agent import user_kill

    stops: list[int] = []
    terminate = user_kill.terminate_agent_processes
    monkeypatch.setattr(
        user_kill,
        "terminate_agent_processes",
        lambda pid, **kw: (stops.append(pid), terminate(pid, **kw))[1],
    )

    def dies(module: Any, name: str, when: Callable[..., bool]) -> None:
        original = getattr(module, name)

        def interrupt(*args: Any, **options: Any) -> Any:
            result = original(*args, **options)
            if when(*args):
                raise Interrupted
            return result

        patch.setattr(module, name, interrupt)

    with monkeypatch.context() as patch, pytest.raises(Interrupted):
        if point == "agent_pausing":
            dies(pause, "_checkpoint", lambda *args: True)
        elif point in {"claim_target_slot_locked", "create_record"}:
            dies(ledger, point, lambda *args: True)
        elif point in {"begin_stop", "record_save", "confirmed_stop"}:
            dies(
                ledger,
                "cas_advance_record_locked",
                lambda record, event: event["event"] == point,
            )
        elif point == "agent_paused":
            dies(pause, "_publish", lambda *args: True)
        else:
            dies(_pause_stop, point, lambda *args: True)
        pause_turn(work.machine.store, "planned", work.turn)

    signaled = len(stops)
    done = _tick(work)
    assert done.canceled and _state(work) == "canceled", (done, work.row())
    if point in _UNTOUCHED:
        assert not stops and _is_untouched(work)
        assert work.row()["state"] == "listed"
        # A person can hijack the agent right away.
        key = ledger.target_key_for(work.turn.project_file, "acme")
        assert not ledger.target_is_reserved(key)
    else:
        assert stops == [work.turn.pid] and signaled <= 1
        assert work.row()["state"] == "back" and done.back == 1
        assert len(work.txn.provider_calls) == 1
        assert "has not restarted" in work.txn.provider_calls[0]["prompt"]
    assert _tick(work) == RecoveryPass()
    assert len(work.txn.provider_calls) == int(point not in _UNTOUCHED)


def test_somebody_else_stopped_the_agent_before_the_pause_did(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(*args: Any, **options: Any) -> None:
        raise Interrupted

    # The claim is pinned, and the ledger does not say yet that a stop began.
    with monkeypatch.context() as patch, pytest.raises(Interrupted):
        patch.setattr(ledger, "cas_advance_record", interrupt)
        pause_turn(work.machine.store, "planned", work.turn)
    kill = {"mode": "kill", "pid": work.turn.pid}
    write_json(user_kill_intent_path(work.key), kill)
    assert _tick(work).canceled
    (claim,) = read_claims(work.turn.project_file)
    assert not claim.pinned and not ledger.list_active_records()
    assert user_kill_intent_path(work.key).exists() and not work.txn.provider_calls


@pytest.mark.parametrize("stop", ["bead", "kill"])
def test_a_real_stop_outlasts_the_restart(
    work: Paused, monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    assert pause_turn(work.machine.store, "planned", work.turn).work_saved
    if stop == "bead":
        monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: True)
        monkeypatch.setattr(
            "sase.reboot.facts._canceled_beads", lambda *a: {work.key: True}
        )
    else:
        kill = {"mode": "kill", "pid": work.turn.pid}
        write_json(user_kill_intent_path(work.key), kill)
    assert _tick(work).canceled
    assert work.row()["state"] == "left_alone" and not work.txn.provider_calls


# --- After the order --------------------------------------------------------


def _order(work: Paused) -> None:
    assert pause_turn(work.machine.store, "planned", work.turn).work_saved
    work.machine.advance({"event": "reboot_ordered"})


@pytest.mark.parametrize("clock", [1, -1])
def test_the_machine_gets_time_to_go_down(work: Paused, clock: int) -> None:
    _order(work)
    ordered = work.machine.now
    work.machine.now = ordered + clock * (SHUTDOWN_SECONDS - 1)
    before = work.machine.store.path.read_bytes()
    assert _tick(work) == RecoveryPass(planned=True)
    assert work.machine.store.path.read_bytes() == before
    assert "stays up" in (next_step(work.machine.state()) or "")

    work.machine.now = ordered + clock * SHUTDOWN_SECONDS
    assert _tick(work).canceled and work.row()["state"] == "back"
    record = work.machine.state().record
    assert record and record["note"] == "The machine did not restart."


def test_a_boot_always_wins(work: Paused, monkeypatch: pytest.MonkeyPatch) -> None:
    machine = work.machine
    with own_reboot(machine.store) as owner:
        LaunchHold(owner, "planned").arm()
        assert pause_turn(machine.store, "planned", work.turn).work_saved
        machine.advance({"event": "cancel_began"})
        machine.boot("b", after=30)
        with pytest.raises(RebootStateMoved):
            roll_back(owner, "planned", reason="too late", seconds=5)
        machine.store.observe_boot()
        with pytest.raises(RebootStateMoved, match="recovering"):
            roll_back(owner, "planned", reason="too late", seconds=5)
        # This is not the owner's business any more.
        work.txn.token = f"b:{work.txn.token.partition(':')[2]}"
        done = _tick(work)
    assert not done.planned and not done.canceled
    assert _holds(machine) == [] and _state(work) == "settled", done
    assert work.row()["state"] == "back" and len(work.txn.provider_calls) == 1


# --- More than one pass -----------------------------------------------------


def test_deferred_work_goes_on_later(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert pause_turn(work.machine.store, "planned", work.turn).work_saved
    with monkeypatch.context() as patch:
        patch.setattr(Readiness, "of_provider", lambda *a: "claude is not logged in")
        # The caller finds that out, and so does the job after it.
        done = _roll_back(work, seconds=30)
        assert not done.finished
        assert done.waiting == {work.key: "claude is not logged in"}
        assert _tick(work).waiting == done.waiting
    state = work.machine.state()
    assert _state(work) == "canceling" and state.has_active_restart
    assert state.record and state.record["note"] == "you called it off"
    (agent,) = agent_statuses(state).values()
    assert (agent.status, agent.action) == ("pending", "wait")
    assert agent.note == "claude is not logged in" and next_step(state)

    assert _tick(work).canceled and work.row()["state"] == "back"
    assert next_step(work.machine.state()) is None
    assert _roll_back(work, seconds=5) == Rollback(finished=True)
    assert len(work.txn.provider_calls) == 1


def test_no_time_left_is_not_a_failure(work: Paused) -> None:
    assert pause_turn(work.machine.store, "planned", work.turn).work_saved
    done = _roll_back(work, seconds=0)
    assert not done.finished and list(done.waiting) == [work.key]
    assert not work.txn.provider_calls
    assert _tick(work).canceled and len(work.txn.provider_calls) == 1


def test_a_pause_that_cannot_be_undone_says_so(work: Paused) -> None:
    assert pause_turn(work.machine.store, "planned", work.turn).work_saved
    spec = work.txn.project_file
    claimed = spec.read_text()
    spec.write_text(claimed.replace(str(work.turn.pid), "5555"))
    done = _tick(work)
    assert not done.canceled and list(done.waiting) == [work.key]
    assert _state(work) == "canceling" and not work.txn.provider_calls
    assert ledger.list_active_records()
    (agent,) = agent_statuses(work.machine.state()).values()
    assert (agent.status, agent.action) == ("needs_you", "inspect")
    assert agent.note and agent.command
    spec.write_text(claimed)
    assert _tick(work).canceled and len(work.txn.provider_calls) == 1


def test_an_unsaved_pause_waits_for_a_person(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.config.get_reboot_continue_after_unplanned", lambda: True)
    broken = work.txn.parent / "opened_siblings.json"
    broken.write_text("{}")
    failed = pause_turn(work.machine.store, "planned", work.turn)
    assert failed.custody and not failed.work_saved and failed.hold
    assert _tick(work).canceled
    assert work.row()["state"] == "held" and not work.txn.provider_calls
    assert read_claims(work.turn.project_file)[0].pinned
    (agent,) = agent_statuses(work.machine.state()).values()
    assert agent.action == "resume" and agent.save_state == "failed"
    work.hold = failed.hold
    assert work.run(resume=True).outcome == "back"


def test_the_job_and_a_person_continue_an_agent_once(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    paused = pause_turn(work.machine.store, "planned", work.turn)
    assert paused.hold
    work.hold = paused.hold
    with monkeypatch.context() as patch:
        patch.setattr(Readiness, "of_provider", lambda *a: "offline")
        assert not _tick(work).canceled
    start = Barrier(3)

    def race(who: int) -> None:
        start.wait(timeout=10)
        if who:
            work.run(resume=True)
        else:
            _tick(work)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(race, range(3)))
    _tick(work)
    assert _state(work) == "canceled" and work.row()["state"] == "back"
    assert len(work.txn.provider_calls) == len(work.txn.bundles()) == 1


# --- What the restart must not touch ----------------------------------------


def test_waiting_agents_are_not_started_again(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.reboot.facts import pause_facts, turn_of_process
    from sase.core.machine_restart_facade import judge_before_restart
    from sase.reboot.records import read_turn_records

    machine = work.machine
    others = work.txn.root / "others"
    others.mkdir()
    waiting = Agents(machine, others).waiting("waiting", project="elsewhere")
    turn = turn_of_process([read_turn_records(waiting)])
    with machine.store.change("planned") as change:
        (verdict,) = judge_before_restart([pause_facts(change.state, turn, None)])
        change.advance([{"event": "agent_listed", "verdict": verdict}], turns=[turn])
    monkeypatch.setattr(
        recovery, "bring_back", lambda *a, **kw: pytest.fail("it never stopped")
    )
    files = {path: path.read_bytes() for path in waiting.iterdir()}
    assert _tick(work).canceled and _tick(work) == RecoveryPass()
    assert machine.state().agent_row(str(waiting))["state"] == "listed"
    assert files == {path: path.read_bytes() for path in waiting.iterdir()}


def test_an_earlier_hold_survives_a_canceled_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = Paused(tmp_path, monkeypatch)
    work.pause()
    monkeypatch.setattr(successor, "RecoveryDeps", work.txn.deps)
    machine, earlier = work.machine, work.machine.state()
    with machine.store.change("boot-b") as change:
        change.begin_restart(
            begin_planned_restart(
                restart_id="planned",
                host="athena",
                boot_id="b",
                at=machine.now,
                previous=change.state.record,
            )
        )
    (agent,) = agent_statuses(machine.state()).values()
    assert (agent.status, agent.action) == ("paused", "wait")
    assert _tick(work).canceled and not work.txn.provider_calls

    state = machine.state()
    assert state.boots == earlier.boots and state.notices == earlier.notices
    assert work.row()["state"] == "held" and work.row()["hold"] == work.hold
    (agent,) = agent_statuses(state).values()
    assert (agent.status, agent.action) == ("paused", "resume")
    assert work.run(resume=True).outcome == "back"
    assert len(work.txn.provider_calls) == 1


def test_a_store_of_another_host_has_another_owner(work: Paused) -> None:
    with (
        own_reboot(work.machine.store) as mine,
        own_reboot(RebootStore(host="apollo")) as other,
    ):
        assert isinstance(mine, RebootOwner) and isinstance(other, RebootOwner)
        with pytest.raises(RebootStateMoved):
            roll_back(other, "planned", reason="wrong host", seconds=1)
