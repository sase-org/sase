"""A restart can die at any step of taking custody. The next call must converge."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from sase.agent._user_kill_intent import user_kill_intent_path
from sase.agent.hijack import ledger
from sase.agent.hijack._latch_reconcile import reconcile_latched_records
from sase.agent.user_kill import AgentTerminationResult
from sase.core.machine_restart_facade import (
    begin_planned_restart,
    judge_before_restart,
    judge_restart_hold,
)
from sase.reboot import _pause_stop, pause
from sase.reboot.facts import pause_facts, read_claims, turn_of_process
from sase.reboot.pause import pause_turn
from sase.reboot.records import read_record, read_turn_records
from sase.reboot.state import Turn
from tests._reboot_helpers import PID, Agents, Machine, change_json, write_json
from tests.workspace_provider.test_rescue._helpers import init_repo, redirect_state


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    redirect_state(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.restart("a")
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    return machine


@pytest.fixture
def agents(machine: Machine, tmp_path: Path) -> Agents:
    agents = Agents(machine, tmp_path)
    init_repo(agents.workspace)
    (agents.workspace / "unsaved").write_text("keep this")
    return agents


def _turn(agents: Agents, *, later: bool = False, **meta: Any) -> Turn:
    options = dict(
        name="family--work",
        agent_session="family",
        model="opus",
        llm_provider="claude",
        workspace_dir=str(agents.workspace),
        **meta,
    )
    launch = agents.working(**options)
    records = [read_turn_records(launch)]
    if later:
        options["name"] = "family--next"
        current = agents.working(**options, launched=False, process_identity="a:1001")
        records.append(read_turn_records(current))
    turn = turn_of_process(records)
    (claim,) = read_claims(turn.project_file)
    return replace(turn, claim=claim.to_line().strip())


def _plan(machine: Machine, turn: Turn, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Model only the process table and the signal. All custody writes are real."""
    signals: list[int] = []
    monkeypatch.setattr(
        "sase.agent.process_tree.process_is_running", lambda pid: not signals
    )
    monkeypatch.setattr(
        "sase.reboot._facts_reader.process_identity_token",
        lambda pid: turn.process_identity,
    )
    monkeypatch.setattr(
        "sase.agent.user_kill.surviving_agent_processes",
        lambda pid, **kw: () if signals else (pid,),
    )

    def terminate(pid: int, **kwargs: Any) -> AgentTerminationResult:
        assert kwargs["artifacts_dir"] == turn.turn_dir
        intent = read_record(user_kill_intent_path(turn.turn_dir))
        assert (intent["pid"], intent["mode"], intent["restart_id"]) == (
            PID,
            "hijack",
            "planned",
        )
        assert machine.state().agent_row(turn.turn_dir)["state"] == "pausing"
        assert read_claims(turn.project_file)[0].pinned
        signals.append(pid)
        return AgentTerminationResult(True, "killed", pid, pid)

    monkeypatch.setattr("sase.agent.user_kill.terminate_agent_processes", terminate)
    _agree(machine, turn)
    return signals


def _agree(machine: Machine, turn: Turn) -> None:
    with machine.store.change(None) as change:
        change.begin_restart(
            begin_planned_restart(
                restart_id="planned",
                host="athena",
                boot_id="a",
                at=machine.now,
                previous=None,
            )
        )
        (before,) = judge_before_restart([pause_facts(change.state, turn, None)])
        assert before["verdict"] == "pause"
        change.advance(
            [
                {"event": "agent_listed", "verdict": before, "name": "family--work"},
                {"event": "pausing_began"},
            ],
            turns=[turn],
        )


def test_a_cleanup_in_the_middle_of_a_pause_keeps_out_of_it(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cleanup starts when a runner dies, and every pause makes one die."""
    turn = _turn(agents)
    _plan(machine, turn, monkeypatch)
    read_back = pause.recheck_pause_save
    seen: list[str] = []

    def clean_up_meanwhile(record: dict[str, Any]) -> dict[str, Any] | None:
        reconcile_latched_records(log_fn=lambda message, _style: seen.append(message))
        assert ledger.load_record(record["hijack_id"]) == record
        return read_back(record)

    monkeypatch.setattr(pause, "recheck_pause_save", clean_up_meanwhile)
    paused = pause_turn(machine.store, "planned", turn)

    assert paused.custody and paused.work_saved, paused
    assert seen == []


def test_planned_pause_and_same_boot_cancel(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    first = pause_turn(machine.store, "planned", turn)
    assert first.work_saved and first.custody and first.hijack_id, first
    assert pause_turn(machine.store, "planned", turn) == first
    assert signals == [PID]
    row = machine.state().agent_row(turn.turn_dir)
    assert (
        row["hold"] == first.hold
        and row["continue_agreed"]
        and row["state"] == "paused"
    )
    machine.advance({"event": "cancel_began", "note": "called off"})
    state = machine.state()
    assert state.record
    decision = judge_restart_hold(
        state.record,
        {
            "turn": asdict(turn),
            "hijack": ledger.load_record(first.hijack_id),
            "pinned_claim": read_claims(turn.project_file)[0].to_line(),
            "agent": {**pause_facts(state, turn, None), "pause": "restart"},
        },
    )
    assert decision["verdict"]["consent"] == "planned"
    machine.advance({"event": "agent_decided", "verdict": decision["verdict"]})
    assert machine.state().agent_row(turn.turn_dir)["how"] == "continue"


def test_dead_finalizer_keeps_exact_member_and_launch_claim(
    machine: Machine,
    agents: Agents,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = _turn(agents, later=True, lifecycle_phase="finalizing", bead_id="proj-7")
    other = agents.working(
        "family--mon", agent_session="family", turn_kind="monitor", workspace=18
    )
    machine.restart("b")
    monkeypatch.setattr("sase.agent.process_tree.process_is_running", lambda pid: True)
    monkeypatch.setattr(
        _pause_stop, "terminate_with_retry", lambda *a, **kw: pytest.fail("old PID")
    )
    result = pause_turn(machine.store, "boot-b", turn)
    assert result.custody and result.work_saved and result.hijack_id, result
    assert result.hold and result.hold["finishing"]
    assert pause_turn(machine.store, "boot-b", turn) == result
    record = ledger.load_record(result.hijack_id)
    assert record and record["state"] == "held" and record["scope"] == "processless"
    assert record["interrupted_turn"]["artifacts_dir"] == turn.artifacts_dir
    assert record["artifacts_dir"] == turn.turn_dir
    assert (record["agent_name"], record["session"]) == ("family--next", "family")
    assert Path(record["save_result"]["snapshots"][0]["manifest"]).is_file()
    assert (
        read_record(Path(turn.turn_dir, "done.json"))["recovery"]["hijack_id"]
        == result.hijack_id
    )
    assert read_record(user_kill_intent_path(turn.turn_dir))["pid"] == 0
    assert (
        not (other / "done.json").exists()
        and not Path(turn.artifacts_dir, "done.json").exists()
    )
    assert (agents.workspace / "unsaved").read_text() == "keep this"
    assert [row.pinned for row in read_claims(turn.project_file)] == [True, False]
    state = machine.state()
    assert state.turns[turn.turn_dir] == turn
    assert state.agent_row(turn.turn_dir)["state"] == "pausing"


def test_overlapping_callers_converge(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(
            lambda _: pause_turn(machine.store, "planned", turn), range(2)
        )
    assert first == second and first.work_saved
    assert len(ledger.list_active_records()) == 1 and signals == [PID]


def test_save_failure_is_held_but_never_agreed(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    with monkeypatch.context() as patch:

        def fail(record: Any) -> None:
            with machine.store.change("planned", timeout=0):
                raise OSError("corrupt pack")

        patch.setattr(pause, "verify_workspace_snapshots", fail)
        result = pause_turn(machine.store, "planned", turn)
    assert result.custody and not result.work_saved and result.reason == "corrupt pack"
    assert result.hijack_id and result.hold and not result.hold["work_saved"]
    assert read_claims(turn.project_file)[0].pinned
    record = ledger.load_record(result.hijack_id)
    assert (
        record
        and record["state"] == "held"
        and record["save_result"]["reason"] == result.reason
    )
    assert not machine.state().agent_row(turn.turn_dir)["continue_agreed"]
    again = pause_turn(machine.store, "planned", turn)
    assert again.hijack_id == result.hijack_id and again.work_saved and signals == [PID]


@pytest.mark.parametrize(
    "changed", ["claim", "ledger", "marker", "identity", "session"]
)
def test_custody_rechecked_after_readback(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    turn = _turn(agents)
    machine.restart("b")
    verify = pause.verify_workspace_snapshots

    def race(record: Any) -> Any:
        result = verify(record)
        assert result.work_saved
        if changed == "claim":
            project = Path(turn.project_file)
            project.write_text(project.read_text().replace(str(PID), "5555"))
        elif changed == "marker":
            write_json(Path(turn.turn_dir, "done.json"), {"outcome": "completed"})
        elif changed in {"identity", "session"}:
            key = "process_identity" if changed == "identity" else "agent_session"
            change_json(
                Path(turn.turn_dir, "agent_meta.json"),
                lambda meta: meta.update({key: "a:98"}),
            )
        else:
            ledger.cas_advance_record(
                record,
                {
                    "event": "record_save",
                    "save_result": {"state": "failed", "reason": "changed"},
                },
            )
        return result

    monkeypatch.setattr(pause, "verify_workspace_snapshots", race)
    result = pause_turn(machine.store, "boot-b", turn)
    assert not result.custody and not result.work_saved
    (record,) = ledger.list_active_records()
    assert (record.get("save_result") or {}).get("state") != "verified"
    assert machine.state().agent_row(turn.turn_dir)["state"] == "pausing"


@pytest.mark.parametrize(
    "conflict",
    ["claim", "identity", "handoff", "finish", "personal", "stop", "canceled"],
)
def test_revalidate_before_effects(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch, conflict: str
) -> None:
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    root = Path(turn.turn_dir)
    if conflict == "claim":
        project = Path(turn.project_file)
        project.write_text(project.read_text().replace("ace(run)", "someone-else"))
    if conflict == "identity":
        change_json(
            root / "agent_meta.json", lambda meta: meta.update(process_identity="a:222")
        )
    if conflict == "finish":
        write_json(
            root / ".sase_turn_finishing.json",
            {"pid": PID, "process_identity": "a:1001"},
        )
    if conflict == "handoff":
        write_json(root / ".sase_handoff_staged.json", {})
    if conflict == "stop":
        write_json(user_kill_intent_path(root), {"pid": PID, "source": "user"})
    if conflict == "canceled":
        monkeypatch.setattr(
            "sase.reboot.facts._add_canceled_beads",
            lambda looks: looks[0].facts.update(bead_canceled=True),
        )
    if conflict == "personal":
        ledger.create_record(
            ledger.new_requested_record(
                hijack_id="personal",
                agent_name="family--gate",
                session="family",
                artifacts_dir="/someone",
                project_file=turn.project_file,
                target_key=ledger.target_key_for(turn.project_file, "family"),
            )
        )
    before = ledger.list_active_records()
    assert not pause_turn(machine.store, "planned", turn).custody
    assert not signals and not read_claims(turn.project_file)[0].pinned
    assert ledger.list_active_records() == before and not (root / "done.json").exists()
    assert user_kill_intent_path(root).exists() == (conflict == "stop")
    assert machine.state().agent_row(turn.turn_dir)["state"] == "listed"
    machine.advance({"event": "cancel_began", "note": "refused"}, {"event": "canceled"})


@pytest.mark.parametrize("pinned", [True, False])
def test_finished_first_restores_only_own_pin(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    turn = _turn(agents)
    if pinned:
        project = Path(turn.project_file)
        project.write_text(project.read_text().rstrip() + " | PINNED\n")
        turn = replace(turn, claim=read_claims(turn.project_file)[0].to_line().strip())
    signals = _plan(machine, turn, monkeypatch)
    done = Path(turn.turn_dir, "done.json")
    pin = _pause_stop.pin_claim

    def race(*args: Any, **kwargs: Any) -> bool:
        assert pin(*args, **kwargs)
        write_json(done, {"outcome": "completed"})
        return True

    monkeypatch.setattr(_pause_stop, "pin_claim", race)
    result = pause_turn(machine.store, "planned", turn)
    assert not result.custody and not signals
    assert read_record(done) == {"outcome": "completed"}
    assert not user_kill_intent_path(turn.turn_dir).exists()
    assert read_claims(turn.project_file)[0].pinned == pinned
    assert result.hijack_id
    assert (ledger.load_record(result.hijack_id) or {})["state"] == "finished_first"


class _Crash(BaseException):
    pass


@pytest.mark.parametrize(
    "point",
    [
        "claim_target_slot_locked",
        "create_record",
        "write_stop_intent",
        "pin_claim",
        "begin_stop",
        "ensure_hijacked_settlement",
        "attach_evidence",
        "record_save",
        "confirmed_stop",
    ],
)
def test_fresh_process_repairs_each_checkpoint(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    turn = _turn(agents)
    machine.restart("b")
    module: ModuleType
    if point in {"begin_stop", "record_save", "confirmed_stop"}:
        module, name = ledger, "cas_advance_record_locked"
    elif point in {"claim_target_slot_locked", "create_record"}:
        module, name = ledger, point
    elif point == "attach_evidence":
        module, name = pause, point
    else:
        module, name = _pause_stop, point
    original = getattr(module, name)

    def interrupt(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        if name != "cas_advance_record_locked" or args[1]["event"] == point:
            raise _Crash
        return result

    with monkeypatch.context() as patch:
        patch.setattr(module, name, interrupt)
        with pytest.raises(_Crash):
            pause_turn(machine.store, "boot-b", turn)

    assert machine.state().agent_row(turn.turn_dir)["state"] == "pausing"
    before = ledger.list_active_records()
    # No in-memory locks, decisions or facts can be passed to the second call.
    script = """
import json, sys
from sase.reboot import store
from sase.reboot.pause import pause_turn
from sase.reboot.state import Turn
store.current_boot_id = lambda: "b"
turn = Turn(**json.loads(sys.argv[1]))
result = pause_turn(store.RebootStore("athena"), "boot-b", turn)
assert result.custody and result.work_saved, result
"""
    subprocess.run(
        [sys.executable, "-c", script, json.dumps(asdict(turn))], check=True, timeout=60
    )
    (record,) = ledger.list_active_records()
    if before:
        assert record["hijack_id"] == before[0]["hijack_id"]
    assert record["state"] == "held" and record["save_result"]["state"] == "verified"
    assert read_claims(turn.project_file)[0].pinned
    again = pause_turn(machine.store, "boot-b", turn)
    assert (
        again.revision == record["revision"] and again.hijack_id == record["hijack_id"]
    )


def test_runner_observes_intent_before_stop_begins(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent._staged_handoff_store import (
        StagedHandoffError,
        acquire_stage_write_locks,
    )
    from sase.agent._user_kill_intent import pending_hijack_recovery
    from sase.turns.finish_boundary import TurnStoppedError, begin_finish

    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    with monkeypatch.context() as patch:

        def interrupt(*args: Any) -> None:
            raise _Crash

        patch.setattr(_pause_stop, "pin_claim", interrupt)
        with pytest.raises(_Crash):
            pause_turn(machine.store, "planned", turn)

    monkeypatch.setattr("sase.axe.runner_signals.mark_killed", lambda: None)
    with pytest.raises(TurnStoppedError):
        begin_finish(turn.turn_dir)
    with (
        pytest.raises(StagedHandoffError),
        acquire_stage_write_locks(Path(turn.turn_dir)),
    ):
        pytest.fail("a stopped turn cannot stage a handoff")
    write_json(
        Path(turn.turn_dir, "done.json"),
        {"outcome": "hijacked", "recovery": pending_hijack_recovery(turn.turn_dir)},
    )
    monkeypatch.setattr("sase.agent.process_tree.process_is_running", lambda pid: False)
    monkeypatch.setattr(
        "sase.agent.user_kill.surviving_agent_processes", lambda *a, **kw: ()
    )
    result = pause_turn(machine.store, "planned", turn)
    assert result.work_saved and result.custody and not signals, result
    assert read_claims(turn.project_file)[0].pinned


def test_crash_after_live_stop_does_not_signal_twice(
    machine: Machine,
    agents: Agents,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    with monkeypatch.context() as patch:
        terminate = _pause_stop.terminate_with_retry

        def interrupt(*args: Any, **kwargs: Any) -> None:
            terminate(*args, **kwargs)
            raise _Crash

        patch.setattr(_pause_stop, "terminate_with_retry", interrupt)
        with pytest.raises(_Crash):
            pause_turn(machine.store, "planned", turn)
    assert pause_turn(machine.store, "planned", turn).work_saved
    assert signals == [PID]


def test_second_boot_keeps_the_restart_that_began_the_pause(
    machine: Machine,
    agents: Agents,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = _turn(agents)
    machine.restart("b")
    with monkeypatch.context() as patch:
        patch.setattr(_pause_stop, "pin_claim", lambda target: False)
        result = pause_turn(machine.store, "boot-b", turn)
        assert not result.custody and result.hijack_id
    machine.restart("c")
    stale = pause_turn(machine.store, "boot-b", turn)
    assert not stale.custody
    repaired = pause_turn(machine.store, "boot-c", turn)
    assert repaired.hijack_id == result.hijack_id and repaired.work_saved
    assert repaired.hold and repaired.hold["restart_id"] == "boot-b"


def test_stale_cleanup_cannot_publish_partial_custody(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.ace.scheduler import _stale_running_hijack as sweep

    turn = _turn(agents)
    machine.restart("b")
    with monkeypatch.context() as patch:
        patch.setattr(
            _pause_stop, "ensure_hijacked_settlement", lambda *args, **kwargs: None
        )
        result = pause_turn(machine.store, "boot-b", turn)
    assert not result.custody
    (record,) = ledger.list_active_records()
    assert record["state"] == "stopping"
    machine.now += 3600
    (claim,) = read_claims(turn.project_file)
    assert claim.pinned
    monkeypatch.setattr(
        sweep,
        "_reconcile_abandoned_stop_record",
        lambda *a, **kw: pytest.fail("ordinary stop repair"),
    )
    assert sweep.apply_hijack_custody(
        turn.project_file, claim, record, held_ttl_days=3
    ) == (False, 3)
    assert ledger.load_record(record["hijack_id"]) == record
    assert pause_turn(machine.store, "boot-b", turn).work_saved


def test_survivor_blocks_save_until_a_later_verified_stop(
    machine: Machine,
    agents: Agents,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    with monkeypatch.context() as patch:
        blocked = AgentTerminationResult(False, "survivors", PID, PID, survivors=(PID,))
        patch.setattr(_pause_stop, "terminate_with_retry", lambda *a, **kw: blocked)
        patch.setattr(
            pause, "verify_workspace_snapshots", lambda *a: pytest.fail("live snapshot")
        )
        result = pause_turn(machine.store, "planned", turn)
    assert not result.custody and result.hijack_id
    assert read_claims(turn.project_file)[0].pinned
    assert (ledger.load_record(result.hijack_id) or {})["state"] == "stop_blocked"
    assert not Path(turn.turn_dir, "done.json").exists()
    repaired = pause_turn(machine.store, "planned", turn)
    assert repaired.hijack_id == result.hijack_id and repaired.work_saved
    assert signals == [PID]


@pytest.mark.skipif(
    not Path("/proc/self/stat").exists(), reason="uses Linux process identities"
)
def test_verified_live_tree_is_stopped_before_readback(
    machine: Machine, agents: Agents
) -> None:
    from sase.core.process_identity import process_identity_token

    with subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(90)"], start_new_session=True
    ) as child:
        try:
            turn = _turn(
                agents,
                pid=child.pid,
                process_identity=process_identity_token(child.pid),
            )
            _agree(machine, turn)
            result = pause_turn(machine.store, "planned", turn)
            assert result.work_saved, result
            assert child.poll() is not None
            assert read_claims(turn.project_file)[0].pinned
        finally:
            if child.poll() is None:
                child.kill()


@pytest.mark.parametrize("change", ["revision", "claim", "marker"])
def test_accepting_a_failed_save_rechecks_the_exact_hold(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    marker = Path(turn.turn_dir, "opened_siblings.json")
    marker.write_text("{}")
    failed = pause_turn(machine.store, "planned", turn)
    assert failed.custody and failed.hold and not failed.work_saved
    assert failed.hijack_id
    if change == "revision":
        record = ledger.load_record(failed.hijack_id)
        assert record
        ledger.cas_advance_record(
            record,
            {
                "event": "record_save",
                "save_result": {"state": "failed", "reason": "changed"},
            },
        )
    elif change == "claim":
        project = Path(turn.project_file)
        project.write_text(project.read_text().replace(str(PID), "5555"))
    else:
        write_json(Path(turn.turn_dir, "done.json"), {"outcome": "completed"})
    before = machine.state()
    monkeypatch.setattr(
        pause, "verify_workspace_snapshots", lambda *a: pytest.fail("readback")
    )
    accepted = pause_turn(machine.store, "planned", turn, accept_unsaved=failed.hold)
    assert not accepted.custody and machine.state() == before
    assert signals == [PID]
    with pytest.raises(ValueError, match="unsettled"):
        machine.advance({"event": "reboot_ordered"})


def test_an_unstarted_pause_cannot_signal_during_cancellation(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    machine.advance(
        {"event": "agent_pausing", "key": turn.turn_dir}, {"event": "cancel_began"}
    )
    assert not pause_turn(machine.store, "planned", turn).custody
    assert not signals and not ledger.list_active_records()
    assert not read_claims(turn.project_file)[0].pinned
    machine.advance({"event": "canceled"})
