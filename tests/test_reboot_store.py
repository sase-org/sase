"""Tests for the saved restart state, through the real sase_core_rs binding."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from sase.core import machine_restart_facade as facade
from sase.reboot.errors import RebootStateMoved, RebootStoreBusy, RebootStoreError
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore
from tests._reboot_helpers import Machine


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> Machine:
    return Machine(monkeypatch)


def _turn(name: str, boot_id: str) -> Turn:
    turn_dir = f"/artifacts/{name}"
    return Turn(
        turn_dir=turn_dir,
        artifacts_dir=turn_dir,
        project_file="/projects/demo/demo.sase",
        pid=4242,
        process_identity=f"{boot_id}:777",
        bead_id="demo-1.2",
        epic_id="demo-1",
    )


def _decided(state: RebootState, turn: Turn, **overrides: Any) -> dict[str, Any]:
    """The core's answer about a turn, which was waiting unless told otherwise."""
    facts = {
        "key": turn.turn_dir,
        "work": "agent",
        "remote": False,
        "liveness": "dead",
        "finished": False,
        "boot_id": turn.boot_id,
        "stop_requested": False,
        "bead_canceled": False,
        "pause": "not_paused",
        "started": False,
        "start_saved": True,
        "own_workspace": True,
        **overrides,
    }
    assert state.record is not None
    [verdict] = facade.judge_after_restart(
        [facts],
        current_boot_id=state.boot.boot_id,
        ended_boot_ids=state.ended_boot_ids,
        repeated=state.record["repeated"],
    )
    return {"event": "agent_decided", "verdict": verdict, "name": turn.turn_dir[11:]}


def _launch(event: str, name: str, launch_id: str) -> dict[str, Any]:
    return {"event": event, "key": f"/artifacts/{name}", "launch_id": launch_id}


def _decide(machine: Machine, *turns: Turn, **overrides: Any) -> RebootState:
    state = _read(machine)
    events = [_decided(state, turn, **overrides) for turn in turns]
    with machine.store.change(_restart_id(state)) as change:
        change.advance(events, turns=turns)
    return change.state


def _settle(machine: Machine) -> RebootState:
    with machine.store.change(_restart_id(_read(machine))) as change:
        change.retire_boots()
        change.advance([{"event": "settled"}])
    return change.state


def _read(machine: Machine) -> RebootState:
    state = machine.store.read()
    assert state is not None
    return state


def _restart_id(state: RebootState) -> str:
    assert state.record is not None
    return str(state.record["restart_id"])


def _agent_states(state: RebootState) -> dict[str, str]:
    assert state.record is not None
    return {key[11:]: row["state"] for key, row in state.record["agents"].items()}


def _carried_states(state: RebootState) -> dict[str, str]:
    return {key[11:]: row.agent["state"] for key, row in state.carried.items()}


# --- Boots ------------------------------------------------------------------


def test_the_first_boot_is_only_noted(machine: Machine) -> None:
    assert machine.store.read() is None
    state = machine.restart("a")

    assert [boot.boot_id for boot in state.boots] == ["a"]
    assert state.record is None
    assert state.ended_boot_ids == ()
    assert not state.has_active_restart
    assert machine.store.read() == state


def test_a_new_boot_recovers_from_the_noted_one_only(machine: Machine) -> None:
    machine.restart("a")
    state = machine.restart("b")

    assert state.unhandled_boot_ids == state.ended_boot_ids == ("a",)
    assert state.has_active_restart
    assert state.record is not None
    assert state.record["restart_id"] == "boot-b"
    assert (state.record["host"], state.record["kind"]) == ("athena", "unplanned")
    assert (state.record["ended_boot_id"], state.record["boot_id"]) == ("a", "b")
    # The store never saw this turn's boot, so the turn is an old casualty.
    casualty = _decide(machine, _turn("old", "boot-of-long-ago"))
    assert _agent_states(casualty) == {"old": "left_alone"}


def test_starting_the_service_host_again_changes_nothing(machine: Machine) -> None:
    for boot_id in ("a", "b"):
        state = machine.restart(boot_id)
        saved = machine.store.path.read_bytes()
        machine.now += 5
        assert machine.store.observe_boot() == state
        assert machine.store.path.read_bytes() == saved


def test_service_hosts_that_start_together_agree(machine: Machine) -> None:
    machine.restart("a")
    machine.boot("b")
    with ThreadPoolExecutor(8) as pool:
        futures = [pool.submit(machine.store.observe_boot) for _ in range(24)]
        states = [future.result(timeout=30) for future in futures]

    assert all(state == states[0] for state in states)
    assert [boot.boot_id for boot in states[0].boots] == ["a", "b"]


def test_a_boot_without_a_service_host_recovers_nothing_itself(
    machine: Machine,
) -> None:
    machine.restart("a")
    machine.boot("unseen")
    state = machine.restart("c")
    assert state.ended_boot_ids == ("a",)


def test_an_ended_boot_does_not_come_back(machine: Machine) -> None:
    machine.restart("a")
    machine.restart("b")
    with pytest.raises(ValueError, match="boot a already ended"):
        machine.restart("a")
    assert _read(machine).boot.boot_id == "b"


@pytest.mark.parametrize("missing", ["id", "time"])
def test_an_unknown_boot_is_an_error(machine: Machine, missing: str) -> None:
    machine.boot("" if missing == "id" else "a")
    if missing == "time":
        machine.forget_boot_time()
    with pytest.raises(RebootStoreError, match="does not say"):
        machine.store.observe_boot()
    assert not machine.store.path.exists()


# --- Restarts that follow each other ----------------------------------------


def test_a_planned_restart_keeps_its_record(machine: Machine) -> None:
    machine.restart("a")
    record = facade.begin_planned_restart(
        restart_id="planned", host="athena", boot_id="a", at=machine.now, previous=None
    )
    with machine.store.change(None) as change:
        change.begin_restart(record)
    # The service host may restart while the user still looks at the preview.
    assert machine.store.observe_boot() == change.state
    with pytest.raises(ValueError, match="planned is still active"):
        with machine.store.change("planned") as change:
            change.begin_restart({**record, "restart_id": "second"})

    turn = _turn("x", "a")
    [preview] = facade.judge_before_restart(
        [{"key": turn.turn_dir, "work": "agent", "remote": False}]
    )
    with machine.store.change("planned") as change:
        change.advance([{"event": "agent_listed", "verdict": preview}], turns=[turn])

    state = machine.restart("b")
    assert state.record is not None
    assert (state.record["restart_id"], state.record["kind"]) == ("planned", "planned")
    assert (state.record["state"], state.record["boot_id"]) == ("recovering", "b")
    assert (state.earlier, state.ended_boot_ids) == ((), ("a",))
    with pytest.raises(ValueError, match="nothing is decided about /artifacts/x"):
        with machine.store.change("planned") as change:
            change.retire_boots()
    assert _agent_states(_decide(machine, turn)) == {"x": "pending"}


def test_an_interrupted_recovery_keeps_every_agent_it_owes(machine: Machine) -> None:
    machine.restart("a")
    machine.restart("b")
    waiting, launching, back = (_turn(name, "a") for name in ("w", "l", "k"))
    _decide(machine, waiting, launching, back)
    _decide(machine, _turn("s", "a"), stop_requested=True)
    _decide(machine, _turn("h", "a"), started=True, turn_phase="running")
    with machine.store.change("boot-b") as change:
        change.advance(
            [
                _launch("agent_starting", "l", "launch-1"),
                _launch("agent_starting", "k", "launch-2"),
                _launch("agent_back", "k", "launch-2"),
            ]
        )
        # The whole search was done, so only the exact turns are left to do.
        change.retire_boots()
    assert change.state.unhandled_boot_ids == ()
    # They can still be asked about again, right before their launch.
    assert change.state.ended_boot_ids == ("a",)
    assert _agent_states(_decide(machine, waiting))["w"] == "pending"

    state = machine.restart("c")
    [replaced] = state.earlier
    assert (replaced["state"], replaced["superseded_by"]) == ("superseded", "boot-c")
    assert _carried_states(state) == {"w": "pending", "l": "starting", "h": "held"}
    interrupted = state.carried[launching.turn_dir]
    assert interrupted.restart_id == "boot-b"
    assert interrupted.agent["launch_id"] == "launch-1"
    assert state.turns[launching.turn_dir] == launching
    assert state.unhandled_boot_ids == ("b",)
    assert state.ended_boot_ids == ("b", "a")

    with pytest.raises(ValueError, match="nothing is decided about /artifacts/h, "):
        _settle(machine)
    state = _decide(machine, waiting, launching)
    assert _agent_states(state) == {"w": "pending", "l": "pending"}
    assert _carried_states(state) == {"h": "held"}
    # Another restart in the middle of that loses nobody either.
    state = machine.restart("d")
    assert _carried_states(state) == {"w": "pending", "l": "pending", "h": "held"}
    assert state.carried["/artifacts/h"].restart_id == "boot-b"
    assert state.ended_boot_ids == ("b", "c", "a")


def test_a_settled_restart_still_owes_the_agents_on_hold(machine: Machine) -> None:
    machine.restart("a")
    machine.restart("b")
    _decide(machine, _turn("w", "a"), started=True, turn_phase="running")
    assert not _settle(machine).has_active_restart
    assert _read(machine).record == machine.store.observe_boot().record

    state = machine.restart("c")
    assert _carried_states(state) == {"w": "held"}
    assert [record["state"] for record in state.earlier] == ["settled"]


def test_a_restart_soon_after_a_recovery_is_repeated(machine: Machine) -> None:
    machine.restart("a")
    assert _repeated(machine.restart("b", after=60)) is False
    assert _repeated(machine.restart("c", after=500)) is True
    _settle(machine)
    assert _repeated(machine.restart("d", after=500)) is True
    assert _repeated(machine.restart("e", after=700)) is False


def _repeated(state: RebootState) -> bool:
    assert state.record is not None
    return bool(state.record["repeated"])


# --- Changes ----------------------------------------------------------------


def test_only_one_of_many_workers_starts_an_agent(machine: Machine) -> None:
    machine.restart("a")
    machine.restart("b")
    _decide(machine, _turn("w", "a"))

    def start(number: int) -> bool:
        try:
            with machine.store.change("boot-b") as change:
                change.advance([_launch("agent_starting", "w", f"launch-{number}")])
        except ValueError:
            return False
        return True

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(start, range(24))) == 1
    record = _read(machine).record
    assert record is not None
    assert record["agents"]["/artifacts/w"]["launches"] == 1


def test_a_change_needs_the_boot_restart_and_launch_it_was_made_for(
    machine: Machine,
) -> None:
    with pytest.raises(RebootStoreError):
        with machine.store.change(None):
            pytest.fail("no boot is known")
    machine.restart("a")
    machine.restart("b")
    _decide(machine, _turn("w", "a"))
    with machine.store.change("boot-b") as change:
        change.advance([_launch("agent_starting", "w", "new")])

    def refused(restart_id: str | None, launches: dict[str, str] | None = None) -> None:
        with pytest.raises(RebootStateMoved):
            with machine.store.change(restart_id, launches=launches):
                pytest.fail("the block must not run")

    refused(None)
    refused("boot-a")
    refused("boot-b", {"/artifacts/w": "old"})
    refused("boot-b", {"/artifacts/other": "new"})
    with machine.store.change("boot-b", launches={"/artifacts/w": "new"}):
        pass
    machine.boot("c")
    refused("boot-b")


def test_a_failed_block_saves_nothing(machine: Machine) -> None:
    machine.restart("a")
    machine.restart("b")
    before = machine.store.path.read_bytes()

    def refused(match: str, use: Callable[[Any], None]) -> None:
        with pytest.raises(ValueError, match=match):
            with machine.store.change("boot-b") as change:
                change.save_scan_position({"seen": 1})
                use(change)
        assert machine.store.path.read_bytes() == before

    turn = _turn("w", "a")
    decided = _decided(_read(machine), turn)
    settled = {"event": "settled"}
    refused("no turn is given for /artifacts/w", lambda c: c.advance([decided]))
    refused("no agent /artifacts/w", lambda c: c.advance([], turns=[turn]))
    refused("still being looked for", lambda c: c.advance([settled]))
    refused("illegal restart change", lambda c: c.advance([{"event": "canceled"}]))
    refused("no notice is queued", lambda c: c.notice_tried("boot-b"))
    refused("not JSON compliant", lambda c: c.save_scan_position({"at": float("nan")}))


def test_a_search_goes_on_where_it_stopped(machine: Machine) -> None:
    machine.restart("a")
    machine.restart("b")
    with machine.store.change("boot-b") as change:
        change.save_scan_position({"project": "demo", "offset": 40})
    state = _read(machine)
    assert state.scan_position == {"project": "demo", "offset": 40}
    assert state.unhandled_boot_ids == ("a",)

    # An empty search that is done differs from one that is not.
    with machine.store.change("boot-b") as change:
        change.retire_boots()
    assert _read(machine).unhandled_boot_ids == _read(machine).ended_boot_ids == ()
    assert machine.restart("c").scan_position == {}


def test_a_notice_stays_due_until_it_arrives(machine: Machine) -> None:
    machine.restart("a")
    machine.restart("b")
    _settle(machine)
    for _ in range(2):
        with machine.store.change("boot-b") as change:
            change.queue_notice()
            change.notice_tried("boot-b", error="the network is down")
    state = machine.restart("c")
    assert state.pending_notices == ("boot-b",)
    assert state.notices["boot-b"].attempts == 2
    assert state.notices["boot-b"].error == "the network is down"
    record = state.record_of("boot-b")
    assert record is not None and record["state"] == "settled"

    for _ in range(2):
        with machine.store.change("boot-c") as change:
            change.notice_tried("boot-b")
    notice = _read(machine).notices["boot-b"]
    assert (notice.attempts, notice.error) == (3, None)
    assert _read(machine).pending_notices == ()


def test_old_history_goes_but_owed_work_stays(machine: Machine) -> None:
    machine.restart("first")
    machine.restart("boot-0")
    held = _turn("held", "first")
    _decide(machine, held, started=True, turn_phase="running")
    with machine.store.change("boot-boot-0") as change:
        change.retire_boots()
        change.advance([{"event": "settled"}])
        change.queue_notice()
    for number in range(1, 45):
        machine.restart(f"boot-{number}")
    state = _read(machine)
    # No recovery got anywhere since, so all of those boots are still due.
    assert len(state.unhandled_boot_ids) == 44
    assert _carried_states(state) == {"held": "held"}
    assert state.pending_notices == ("boot-boot-0",)
    assert len(state.earlier) == 9
    assert state.record_of("boot-boot-0") is not None

    _decide(machine, held, started=True, turn_phase="running")
    with machine.store.change("boot-boot-44") as change:
        change.notice_tried("boot-boot-0")
    _settle(machine)
    state = _read(machine)
    assert len(state.boots) == 32
    assert state.boot.boot_id == "boot-44"
    assert len(state.earlier) == 8
    assert state.notices == {}
    assert state.turns == {held.turn_dir: held}


# --- Files ------------------------------------------------------------------


def test_the_files_are_private_and_belong_to_one_host(machine: Machine) -> None:
    machine.restart("a")
    path = machine.store.path
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert RebootStore(host="apollo").read() is None

    path.with_name("apollo.json").write_bytes(path.read_bytes())
    with pytest.raises(RebootStoreError, match="belongs to athena"):
        RebootStore(host="apollo").read()


def _broken(change: Callable[[dict[str, Any]], None]) -> Callable[[str], str]:
    def edit(text: str) -> str:
        saved = json.loads(text)
        change(saved)
        return json.dumps(saved)

    return edit


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda text: "", id="empty"),
        pytest.param(lambda text: text[:-40], id="cut short"),
        pytest.param(lambda text: "[]", id="not an object"),
        pytest.param(_broken(lambda s: s.update(schema_version=2)), id="newer"),
        pytest.param(_broken(lambda s: s.update(extra=1)), id="unknown field"),
        pytest.param(_broken(lambda s: s.pop("host")), id="missing field"),
        pytest.param(_broken(lambda s: s.update(boots=[])), id="no boots"),
        pytest.param(_broken(lambda s: s["boots"].reverse()), id="boots reversed"),
        pytest.param(_broken(lambda s: s.update(record=[])), id="record type"),
        pytest.param(
            _broken(lambda s: s["record"].update(state="odd")), id="record state"
        ),
        pytest.param(
            _broken(lambda s: s["record"].update(schema_version=2)), id="newer record"
        ),
        pytest.param(_broken(lambda s: s["record"].pop("agents")), id="no agents"),
        pytest.param(_broken(lambda s: s.update(turns={})), id="agent without turn"),
        pytest.param(
            _broken(lambda s: s["turns"]["/artifacts/w"].update(pid="1")), id="pid type"
        ),
    ],
)
def test_unusable_state_is_never_a_fresh_start(
    machine: Machine, edit: Callable[[str], str]
) -> None:
    machine.restart("a")
    machine.restart("b")
    _decide(machine, _turn("w", "a"))
    with machine.store.change("boot-b") as change:
        change.retire_boots()
    path = machine.store.path
    path.write_text(edit(path.read_text(encoding="utf-8")), encoding="utf-8")
    broken = path.read_bytes()

    machine.boot("c")
    with pytest.raises(RebootStoreError, match="cannot use"):
        machine.store.read()
    with pytest.raises(RebootStoreError, match="cannot use"):
        machine.store.observe_boot()
    with pytest.raises(RebootStoreError, match="cannot use"):
        with machine.store.change("boot-b"):
            pytest.fail("the block must not run")
    assert path.read_bytes() == broken


def test_a_file_that_cannot_be_read_is_not_a_first_boot(machine: Machine) -> None:
    machine.store.path.mkdir(parents=True)
    machine.boot("a")
    with pytest.raises(RebootStoreError, match="cannot read"):
        machine.store.observe_boot()


@pytest.mark.parametrize("published", [False, True])
def test_a_host_that_dies_while_saving_picks_up_the_same_restart(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, published: bool
) -> None:
    machine.restart("a")
    machine.restart("b")
    _decide(machine, _turn("w", "a"))
    before = _read(machine)
    machine.boot("c")
    really_replace = os.replace

    def die(source: Path, target: Path) -> None:
        if published:
            really_replace(source, target)
        raise SystemExit("power cut")

    with monkeypatch.context() as patch:
        patch.setattr("os.replace", die)
        with pytest.raises(SystemExit):
            machine.store.observe_boot()
    if not published:
        assert _read(machine) == before

    machine.now += 300
    state = machine.store.observe_boot()
    assert _restart_id(state) == "boot-c"
    assert [record["superseded_by"] for record in state.earlier] == ["boot-c"]
    assert _carried_states(state) == {"w": "pending"}


def test_a_failed_save_is_reported(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.restart("a")

    def full(source: Path, target: Path) -> None:
        raise OSError("disk full")

    machine.boot("b")
    with monkeypatch.context() as patch:
        patch.setattr("os.replace", full)
        with pytest.raises(RebootStoreError, match="disk full"):
            machine.store.observe_boot()
    assert _read(machine).boot.boot_id == "a"


def test_a_busy_lock_ends_the_wait(machine: Machine) -> None:
    machine.restart("a")
    with machine.store.change(None):
        with pytest.raises(RebootStoreBusy):
            machine.store.observe_boot(timeout=0)
        # Reading never waits.
        assert machine.store.read() is not None
    assert machine.store.observe_boot(timeout=0).boot.boot_id == "a"


def test_a_pause_checkpoint_survives_another_boot_and_blocks_retirement(
    machine: Machine,
) -> None:
    machine.restart("a")
    machine.restart("b")
    turn = _turn("working", "a")
    key = turn.turn_dir
    with machine.store.change("boot-b") as change:
        change.advance([{"event": "agent_pausing", "key": key}], turns=[turn])
    with pytest.raises(ValueError, match="nothing is decided"):
        _settle(machine)

    state = machine.restart("c")
    row = state.carried[key].agent
    assert row["pause_restart_id"] == "boot-b"
    event = {"event": "agent_carried", "key": key, "agent": row}
    with pytest.raises(ValueError, match="carried restart row has changed"):
        machine.advance({**event, "agent": {**row, "name": "other"}})
    machine.advance(event)
    with pytest.raises(ValueError, match="nothing is decided"):
        _settle(machine)
    assert _read(machine).unhandled_boot_ids == ("a", "b")
    # A real stop that arrived while custody was incomplete wins.
    _decide(machine, turn, started=True, turn_phase="running", stop_requested=True)
    assert _settle(machine).unhandled_boot_ids == ()


# --- Surviving a power cut --------------------------------------------------


def test_a_durable_change_flushes_the_file_and_its_name(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.restart("a")
    path = machine.store.path
    places = [path.parent, path.parent.parent]
    flushed: list[Path] = []
    broken: list[Path] = []

    def fsync(fd: int) -> None:
        inode = os.fstat(fd).st_ino
        name = next((p for p in places if p.stat().st_ino == inode), path)
        flushed.append(name)
        if name in broken:
            raise OSError("no space")

    monkeypatch.setattr("os.fsync", fsync)
    with machine.store.change(None, durable=True) as change:
        change.save_scan_position({"at": 1})
    assert flushed[-3:] == [path, path.parent, path.parent.parent]

    broken.append(path.parent)
    # An ordinary change does not mind, but this one has to know.
    with machine.store.change(None) as change:
        change.save_scan_position({"at": 2})
    with (
        pytest.raises(RebootStoreError, match="cannot flush"),
        machine.store.change(None, durable=True) as change,
    ):
        change.save_scan_position({"at": 3})
    assert machine.state().scan_position == {"at": 3}
