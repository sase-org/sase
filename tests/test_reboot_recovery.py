"""What the host does when it starts, and the job on each tick after that.

The store, the scan, the core, the claims, the runner processes and the
notification store are real. Only the boots, the clock and what an agent needs
from outside are the test's.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from sase.agent._user_kill_intent import write_user_kill_intent
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications, mark_dismissed
from sase.reboot import notice as notice_module
from sase.reboot import recovery
from sase.reboot.launch import Launch
from sase.reboot.readiness import Readiness
from sase.reboot.recovery import RecoveryPass, look_after_boot, recover
from tests._bead_cancel_helpers import (
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._reboot_helpers import Machine
from tests._reboot_replay_helpers import DEAD_PID, Returns, dying_steps
from tests.workspace_provider.test_rescue._helpers import init_repo

pytestmark = pytest.mark.filterwarnings("ignore:.*fork:DeprecationWarning")


class Recovery(Returns):
    """A machine whose job runs, and whose agents need something from outside."""

    def __init__(
        self, machine: Machine, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        super().__init__(machine, root, monkeypatch)
        #: What is in the way of an agent, by its provider.
        self.blockers: dict[str, str] = {}
        monkeypatch.setattr(
            Readiness,
            "of_provider",
            lambda _self, provider: self.blockers.get(provider),
        )
        bring_back = recovery.bring_back

        def bring(store: object, key: str, *, seconds: float) -> object:
            # The runner of the test is told which turn is its own.
            monkeypatch.setenv("REPLAY_TURN", key)
            return bring_back(store, key, seconds=45)  # type: ignore[arg-type]

        monkeypatch.setattr(recovery, "bring_back", bring)

    def tick(self, *, seconds: float = 90.0) -> RecoveryPass:
        return recover(self.machine.store, seconds=seconds)

    def switch(self, on: bool) -> None:
        self.monkeypatch.setattr("sase.config.get_reboot_recover_agents", lambda: on)

    def record_state(self) -> str:
        record = self.machine.state().record
        assert record is not None
        return str(record["state"])

    def owner(self, turn: Path) -> str | None:
        from sase.reboot.claims import RestartClaims

        meta = json.loads((turn / "agent_meta.json").read_text(encoding="utf-8"))
        claims = RestartClaims(self.machine.store)
        return claims.owner(turn, meta["process_identity"])


def notices() -> list[Notification]:
    rows = load_notifications(include_dismissed=True)
    return [row for row in rows if row.sender == "reboot_recovery"]


@pytest.fixture
def athena(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Recovery]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.now += 3600
    athena = Recovery(machine, tmp_path, monkeypatch)
    yield athena
    athena.stop_processes()


# --- The whole way ----------------------------------------------------------


def test_the_host_looks_and_the_job_brings_back(athena: Recovery) -> None:
    init_repo(athena.agents.workspace)
    turn = athena.waiting()
    athena.agents.working("busy", workspace=13, pid=DEAD_PID)
    athena.reboot("b")

    assert look_after_boot(athena.machine.store, seconds=60) is None
    # Who comes back is known, and nobody was started yet.
    assert athena.machine.outcomes() == {
        "waiting": ("pending", "not_started"),
        "busy": ("held", "working"),
    }
    assert athena.owner(turn) == "restart" and athena.processes() == []

    done = athena.tick()

    assert (done.back, done.settled, done.notices) == (1, True, 1)
    athena.assert_runs_once(turn)
    (row,) = notices()
    assert row.notes[0].endswith("1 agent is back, 1 needs you")
    assert row.notes[1] == "Back in their place: waiting"
    assert "busy was cut off while working" in row.notes[2]
    assert row.notes[2].endswith("sase reboot resume busy")

    # Nothing is due any more, whoever asks.
    assert look_after_boot(athena.machine.store, seconds=60) is None
    assert athena.tick() == RecoveryPass()
    assert (len(athena.processes()), len(notices())) == (1, 1)


def test_an_unfinished_pause_does_not_delay_a_waiter(
    athena: Recovery, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_repo(athena.agents.workspace)
    turn = athena.waiting()
    busy = athena.agents.working("busy", workspace=13, pid=DEAD_PID)
    athena.reboot("b")
    with monkeypatch.context() as patch:
        patch.setattr(
            "sase.reboot._pause_stop.ensure_hijacked_settlement", lambda *a, **kw: None
        )
        first = athena.tick()
    assert first.warnings and not first.settled and not notices()
    assert first.back == 1 and athena.owner(busy) == "restart"
    assert athena.tick().settled
    assert len(notices()) == 1
    athena.assert_runs_once(turn)


def test_the_first_boot_brings_nobody_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    machine = Machine(monkeypatch)
    machine.boot("a")
    athena = Recovery(machine, tmp_path, monkeypatch)
    athena.waiting()
    athena.machine.boot("b")

    assert look_after_boot(machine.store, seconds=60) is None
    assert athena.tick() == RecoveryPass()
    assert machine.state().record is None and notices() == []


def test_a_restart_that_cut_nobody_off_is_no_news(athena: Recovery) -> None:
    athena.reboot("b")

    done = athena.tick()

    assert (done.settled, done.notices, notices()) == (True, 0, [])
    assert athena.record_state() == "settled"


def test_the_job_does_what_the_host_had_no_time_for(athena: Recovery) -> None:
    turn = athena.waiting()
    athena.reboot("b")
    assert not athena.machine.scan(seconds=0).complete

    # The boot is noted all the same, so no cleanup frees the claim.
    assert athena.owner(turn) == "restart"
    assert athena.tick().back == 1


# --- The start of the host --------------------------------------------------


def test_a_disk_that_does_not_answer_does_not_stop_the_host(
    athena: Recovery, monkeypatch: pytest.MonkeyPatch
) -> None:
    go_on = threading.Event()
    finished = threading.Event()

    def hang(*_args: object, **_options: object) -> list[object]:
        go_on.wait(30)
        finished.set()
        return []

    monkeypatch.setattr(recovery, "settle_launches", hang)
    athena.waiting()
    athena.reboot("b")

    began = time.monotonic()
    assert look_after_boot(athena.machine.store, seconds=0.3) == "it is not done yet"
    assert time.monotonic() - began < 10
    # The claims are kept all the same.
    assert athena.machine.state().unhandled_boot_ids == ("a",)
    go_on.set()
    assert finished.wait(30)


def test_trouble_with_the_state_does_not_stop_the_host(athena: Recovery) -> None:
    athena.machine.store.path.write_text("{", encoding="utf-8")

    problem = look_after_boot(athena.machine.store, seconds=30)

    assert problem is not None and "cannot use" in problem


# --- What an agent needs ----------------------------------------------------


def test_an_agent_that_cannot_work_yet_waits_and_keeps_nobody(athena: Recovery) -> None:
    blocked = athena.waiting("blocked", llm_provider="locked")
    ready = athena.waiting("ready", workspace=13, llm_provider="open")
    athena.reboot("b")
    athena.blockers["locked"] = "locked is not logged in"

    done = athena.tick()

    assert (done.back, done.waiting) == (1, {str(blocked): "locked is not logged in"})
    row = athena.row(blocked)
    assert (row["state"], row["note"]) == ("pending", "locked is not logged in")
    # That cost no launch, its claims are kept, and there is nothing to report yet.
    assert row["launches"] == 0 and athena.owner(blocked) == "restart"
    assert (done.settled, notices()) == (False, [])
    assert athena.row(ready)["state"] == "back"

    # Nothing is written again for the same reason.
    before = athena.machine.store.path.read_bytes()
    assert athena.tick().waiting and athena.machine.store.path.read_bytes() == before

    # Somebody logs in.
    athena.blockers.clear()
    done = athena.tick()
    assert (done.back, done.settled, done.notices) == (1, True, 1)
    athena.monkeypatch.setenv("REPLAY_TURN", str(blocked))
    assert athena.row(blocked)["note"] is None
    assert len(athena.processes("began")) == 2


def test_an_agent_that_keeps_failing_goes_behind_the_others(athena: Recovery) -> None:
    turns = [athena.waiting(name, workspace=20 + n) for n, name in enumerate("abc")]
    athena.reboot("b")
    assert athena.machine.scan().complete
    for turn in turns[:2]:
        athena.machine.now += 60
        athena.machine.advance(
            {"event": "agent_deferred", "key": str(turn), "note": "trouble"}
        )

    due = recovery.due_agents(athena.machine.state())

    assert due == [str(turns[2]), str(turns[0]), str(turns[1])]


def test_trouble_with_one_agent_does_not_keep_the_others(
    athena: Recovery, monkeypatch: pytest.MonkeyPatch
) -> None:
    odd, plain = athena.waiting("odd"), athena.waiting("plain", workspace=13)
    athena.reboot("b")
    blocker = recovery._blocker

    def fail_for_one(turn: object, readiness: Readiness) -> str | None:
        if getattr(turn, "turn_dir", "") == str(odd):
            raise OSError("no such luck")
        return blocker(turn, readiness)  # type: ignore[arg-type]

    monkeypatch.setattr(recovery, "_blocker", fail_for_one)

    done = athena.tick()

    assert done.back == 1 and athena.row(plain)["state"] == "back"
    assert any("no such luck" in warning for warning in done.warnings)
    assert athena.row(odd)["state"] == "pending"


def test_a_pass_without_time_starts_nobody(athena: Recovery) -> None:
    athena.waiting()
    athena.reboot("b")
    assert athena.machine.scan().complete

    assert athena.tick(seconds=0).back == 0
    assert athena.processes() == []


def test_a_cancel_that_arrives_with_the_beads_is_seen(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(monkeypatch, now=time.time())
    machine.restart("a")
    athena = Recovery(machine, tmp_path, monkeypatch)
    bead = world.task()
    turn = athena.waiting(launch_bead_id=bead)
    athena.reboot("b")
    assert machine.scan().complete
    assert athena.row(turn)["state"] == "pending"

    def refresh(_self: Readiness, _project: str) -> None:
        # Another machine canceled it while this one was down.
        world.cancel(bead)

    monkeypatch.setattr(Readiness, "of_beads", refresh)

    assert athena.tick().left == 1

    assert athena.machine.outcomes()["waiting"] == ("left_alone", "bead_canceled")
    assert athena.processes() == []


def test_a_stop_between_two_ticks_is_honored(athena: Recovery) -> None:
    turn = athena.waiting(llm_provider="locked")
    athena.reboot("b")
    athena.blockers["locked"] = "the network is down"
    assert athena.tick().waiting
    write_user_kill_intent(turn, pid=DEAD_PID, source="test")

    # It does not have to wait for the network to be over.
    done = athena.tick()

    assert (done.left, done.settled, athena.processes()) == (1, True, [])
    # Whoever stopped it knows, so this is no news.
    assert notices() == []


# --- The off switch ---------------------------------------------------------


def test_nobody_comes_back_while_it_is_switched_off(athena: Recovery) -> None:
    turn = athena.waiting()
    athena.reboot("b")
    athena.switch(on=False)

    assert look_after_boot(athena.machine.store, seconds=60) is None
    done = athena.tick()

    assert (done.settled, notices(), athena.processes()) == (True, [], [])
    assert athena.owner(turn) == "nobody"
    # The boot counts as handled, so nothing is made up for later.
    athena.switch(on=True)
    assert athena.tick() == RecoveryPass()
    assert athena.processes() == []


def test_switching_it_off_midway_frees_who_did_not_start(athena: Recovery) -> None:
    back = athena.waiting("back", llm_provider="open")
    down = athena.waiting("down", workspace=13, llm_provider="locked")
    athena.reboot("b")
    athena.blockers["locked"] = "the network is down"
    assert athena.tick().back == 1
    athena.switch(on=False)

    done = athena.tick()

    assert (done.left, done.settled, done.notices) == (1, True, 1)
    assert athena.machine.outcomes()["down"] == ("left_alone", "recovery_off")
    assert (athena.owner(down), athena.row(back)["state"]) == ("nobody", "back")
    (row,) = notices()
    assert any("down was not started again" in note for note in row.notes)


def test_a_started_agent_is_not_lost_when_it_is_switched_off(athena: Recovery) -> None:
    turn = athena.waiting()
    athena.reboot("b")
    assert athena.machine.scan().complete
    athena.bring_and_die(turn, *dying_steps()["granted"])
    athena.wait_for(1, "began")
    athena.switch(on=False)

    done = athena.tick()
    while not done.back:
        done = athena.tick()

    athena.assert_runs_once(turn)
    assert done.settled


def test_an_open_launch_of_an_earlier_boot_is_settled_while_off(
    athena: Recovery,
) -> None:
    turn = athena.waiting()
    athena.reboot("b")
    assert athena.machine.scan().complete
    athena.bring_and_die(turn, *dying_steps()["starting"])
    athena.reboot("c")
    athena.switch(on=False)

    assert look_after_boot(athena.machine.store, seconds=60) is None

    assert athena.machine.outcomes() == {"waiting": ("left_alone", "recovery_off")}
    assert athena.machine.state().unhandled_boot_ids == ()


# --- One summary ------------------------------------------------------------


def _fail_once(monkeypatch: pytest.MonkeyPatch) -> None:
    post = notice_module.post_restart_notice

    def fail(*_args: object) -> bool:
        monkeypatch.setattr(recovery, "post_restart_notice", post)
        raise OSError("the disk is full")

    monkeypatch.setattr(recovery, "post_restart_notice", fail)


def test_a_summary_that_could_not_be_posted_is_tried_again(
    athena: Recovery, monkeypatch: pytest.MonkeyPatch
) -> None:
    athena.waiting()
    athena.reboot("b")
    _fail_once(monkeypatch)

    done = athena.tick()
    assert (done.settled, done.notices, notices()) == (True, 0, [])
    (saved,) = athena.machine.state().notices.values()
    assert (saved.attempts, saved.error) == (1, "the disk is full")

    assert (athena.tick().notices, len(notices())) == (1, 1)
    assert athena.machine.state().pending_notices == ()


@pytest.mark.parametrize("dismissed", [False, True])
def test_a_summary_is_not_posted_twice_after_a_crash(
    athena: Recovery, monkeypatch: pytest.MonkeyPatch, dismissed: bool
) -> None:
    athena.waiting()
    athena.reboot("b")
    # The job dies between the post and the note that it arrived.
    with monkeypatch.context() as patch:
        patch.setattr(
            "sase.reboot.change.RebootChange.notice_tried",
            lambda *_args, **_options: (_ for _ in ()).throw(KeyboardInterrupt()),
        )
        with pytest.raises(KeyboardInterrupt):
            athena.tick()
    assert athena.machine.state().pending_notices == ("boot-b",)
    if dismissed:
        mark_dismissed(notices()[0].id)

    assert athena.tick().notices == 0

    (row,) = notices()
    assert row.plus_ones == [] and row.dismissed is dismissed
    assert athena.machine.state().pending_notices == ()


def test_two_restarts_give_two_summaries(athena: Recovery) -> None:
    athena.waiting()
    for boot in ("b", "c"):
        athena.reboot(boot)
        assert athena.tick().notices == 1

    assert [row.dedup_key for row in notices()] == [
        "restart:athena:boot-b",
        "restart:athena:boot-c",
    ]


def test_a_repeated_restart_starts_nobody_and_says_so(athena: Recovery) -> None:
    turn = athena.waiting()
    athena.reboot("b")
    assert athena.tick().back == 1
    athena.reboot("c", after=60)

    done = athena.tick()

    assert (done.back, done.settled, done.notices) == (0, True, 1)
    assert (len(athena.processes()), athena.owner(turn)) == (1, "user")
    row = notices()[-1]
    assert "right after a recovery" in row.notes[1]
    assert "waiting is on hold" in row.notes[2]


def test_a_launch_that_is_never_taken_up_is_left_to_the_user(athena: Recovery) -> None:
    turn = athena.waiting()
    athena.reboot("b")
    athena.runner_does("die")

    outcomes = [athena.tick() for _ in range(3)]

    assert [done.not_started for done in outcomes] == [1, 1, 0]
    assert outcomes[-1].settled and len(athena.processes()) == 3
    assert Launch(athena.row(turn)["launch_id"]).read().closed
    (row,) = notices()
    assert "could not be started 3 times" in row.notes[1]


def test_the_summary_names_a_command_that_works(athena: Recovery) -> None:
    from sase.agent.restart import plan_agent_restart

    # Without a dedicated workspace there is no pause to resume.
    known = athena.agents.working("known", workspace=None, pid=DEAD_PID)
    (known / "raw_prompt.md").write_text("Do the work", encoding="utf-8")
    athena.agents.working("forgotten", workspace=None, pid=DEAD_PID)
    athena.reboot("b")

    assert athena.tick().notices == 1

    (row,) = notices()
    forgotten, listed = row.notes[1:]
    assert listed.endswith("To start it over, run: sase agent restart known")
    assert plan_agent_restart("known").artifacts_dir == known
    # Its prompt was not kept, so the command would refuse it.
    assert forgotten.endswith("See: sase agent show forgotten")
