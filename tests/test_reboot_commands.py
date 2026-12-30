"""Commands that a restart cut off, from the first look to the follow-up agent.

``tests/fakey/test_reboot_e2e.py`` does the same with real supervisors, runners
and jobs. Here are the cases, and what happens when something dies midway.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent._user_kill_intent import write_user_kill_intent
from sase.bead._stranded_facts_members import member_facts
from sase.monitor.continuation_delivery import adopt_ordinary_continuation_delivery
from sase.monitor.resume import MonitorResumeError, resume_monitor
from sase.monitor_interrupt import MonitorInterrupt, save_interrupt
from sase.notification_gates.models import GateError
from sase.reboot import handover
from sase.reboot.claims import RestartClaims
from sase.reboot.recovery import look_after_boot
from sase.reboot.returns import Fate
from sase.reboot.state import Turn
from tests._reboot_command_helpers import (
    MONITOR_ID,
    RESUME,
    SHOW,
    WORKSPACE,
    Commands,
    commands,  # noqa: F401 (registers the fixture)
    meta_of,
    notices,
    result_of,
)
from tests._reboot_replay_helpers import DEAD_PID, in_other_process
from tests.monitor._fixtures import record_from_disk

pytestmark = pytest.mark.filterwarnings("ignore:.*fork:DeprecationWarning")

NONE = {"action": "none"}
AGAIN = {"action": "continue", "next_action": "Look again."}
SEALED = "file:explicit:sealed"


@pytest.fixture
def athena(commands: Commands) -> Commands:  # noqa: F811
    """A machine whose service host runs, and has seen this boot."""
    commands.machine.store.observe_boot()
    return commands


def _notes() -> str:
    (summary,) = notices("reboot_recovery")
    return "\n".join(summary.notes)


# --- The whole way ----------------------------------------------------------


@pytest.mark.parametrize("settled_first", [False, True])
def test_a_cut_off_command_is_handed_over_once(
    athena: Commands, settled_first: bool
) -> None:
    monitor = athena.watch()
    athena.machine.boot("b")
    if settled_first:
        # Somebody looked at the monitor before the service host was up.
        athena.settle(monitor)

    assert look_after_boot(athena.machine.store, seconds=60) is None
    assert athena.outcome() == ("pending", "command_cut_off")
    record = athena.settle(monitor)

    # It is known who comes next, and nobody has started.
    assert athena.launches() == []
    assert "starts once the machine is ready" in (record.followup_error or "")
    claim = athena.claim(monitor)
    assert claim is not None and (claim.workspace_num, claim.pinned) == (12, True)
    (notice,) = notices("monitor")
    assert RESUME in notice.notes[2] and "once the machine is ready" in notice.notes[2]

    done = athena.tick()

    assert (done.back, done.settled, done.notices) == (1, True, 1)
    (launch,) = athena.launches()
    assert (launch["name"], launch["workspace"]) == ("acme--1", WORKSPACE)
    assert "The machine restarted" in launch["prompt"]
    assert athena.outcome() == ("back", "command_cut_off")
    assert "acme--mon to acme--1" in _notes() and "1 agent is back" in _notes()
    assert result_of(monitor)["monitor_followup_agent"] == "acme--1"

    # A second look finds nothing to do, whoever takes it.
    assert look_after_boot(athena.machine.store, seconds=60) is None
    athena.tick()
    assert athena.resume(monitor).agent_name == "acme--1"
    assert (len(athena.launches()), len(notices("reboot_recovery"))) == (1, 1)


def test_the_next_restart_leaves_it_alone(athena: Commands) -> None:
    athena.watch()
    athena.machine.boot("b")
    athena.tick()
    athena.machine.boot("c")

    athena.tick()

    assert len(athena.launches()) == 1
    assert "acme--mon" not in athena.machine.rows()


def test_a_command_from_before_the_first_boot_stays_down(
    commands: Commands,  # noqa: F811
) -> None:
    monitor = commands.watch()
    commands.machine.restart("b")

    commands.tick()

    record = commands.settle(monitor)
    assert commands.launches() == []
    assert "start its follow-up agent with" in (record.followup_error or "")


def test_a_person_can_be_faster(athena: Commands) -> None:
    monitor = athena.watch(llm_provider="claude")
    athena.machine.boot("b")
    athena.blockers["claude"] = "claude is not logged in"
    assert athena.tick().waiting == {str(monitor): "claude is not logged in"}
    claim = athena.claim(monitor)
    assert claim is not None and athena.launches() == []

    assert athena.resume(monitor).spawned
    athena.blockers.clear()
    athena.tick()

    assert len(athena.launches()) == 1
    assert athena.machine.rows()["acme--mon"]["state"] in ("back", "left_alone")


# --- Who is not handed over -------------------------------------------------


def _stop(monitor: Path) -> None:
    write_user_kill_intent(monitor, pid=DEAD_PID, source="monitor_stop")


def _hijack(monitor: Path) -> None:
    write_user_kill_intent(monitor, pid=DEAD_PID, source="hijack", mode="hijack")


def _damage_policy(monitor: Path) -> None:
    (monitor / "continuation" / "monitor_outcome_policy.json").write_text("{")


@pytest.mark.parametrize(
    ("options", "change", "outcome", "command"),
    [
        ({"next_action": None}, None, ("needs_you", "no_follow_up"), SHOW),
        (
            {
                "next_action": None,
                "freeze": {
                    "profile": "verify",
                    "prepared_completion_ref": SEALED,
                },
                "monitor_completion_ref": SEALED,
            },
            None,
            ("needs_you", "commits_on_success"),
            RESUME,
        ),
        (
            {
                "freeze": {
                    "explicit_policy": {
                        "completed": NONE,
                        "failed": AGAIN,
                        "timeout": NONE,
                        "lost": NONE,
                    }
                }
            },
            None,
            ("needs_you", "no_follow_up"),
            SHOW,
        ),
        ({"command": "sleep 600"}, None, ("left_alone", "plain_sleep"), None),
        ({}, _stop, ("left_alone", "stop_requested"), None),
        ({}, _hijack, ("left_alone", "paused_by_person"), None),
    ],
    ids=["no-follow-up", "commits", "policy", "sleep", "stopped", "hijacked"],
)
def test_who_is_left(
    athena: Commands,
    options: dict[str, Any],
    change: Callable[[Path], None] | None,
    outcome: tuple[str, str],
    command: str | None,
) -> None:
    monitor = athena.watch(**options)
    if change is not None:
        change(monitor)
    athena.machine.boot("b")

    athena.tick()

    assert athena.outcome() == outcome
    assert athena.launches() == []
    if command is not None:
        assert command in _notes()
        assert ("Nothing was committed" in _notes()) is (
            outcome[1] == "commits_on_success"
        )


def test_a_policy_with_its_own_action_for_lost_is_handed_over(athena: Commands) -> None:
    policy = {"completed": NONE, "failed": NONE, "timeout": NONE, "lost": AGAIN}
    athena.watch(freeze={"explicit_policy": policy})
    athena.machine.boot("b")

    athena.tick()

    assert "Look again." in athena.prompt()


def test_an_interrupted_command_still_gets_its_agent(athena: Commands) -> None:
    """Whoever interrupts a command wants its agent to go on right away."""
    monitor = athena.watch()
    save_interrupt(
        monitor,
        MonitorInterrupt(
            monitor_id=MONITOR_ID,
            bead_id="proj-1",
            note_event_id="event",
            actor="bryan",
            origin="human",
            noted_at="2027-01-15T12:30:00+00:00",
        ),
    )
    athena.machine.boot("b")

    athena.tick()

    assert len(athena.launches()) == 1


def test_a_canceled_bead_keeps_its_command_down(
    athena: Commands, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = athena.watch(launch_bead_id="proj-1", bead_id="proj-1")
    canceled = SimpleNamespace(reason="proj-1 was canceled")
    monkeypatch.setattr("sase.agent.bead_cancel.canceled_start", lambda _dir: canceled)
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: True)
    monkeypatch.setattr(
        "sase.reboot.facts._canceled_beads",
        lambda _project, asked: dict.fromkeys(asked, True),
    )
    athena.machine.boot("b")

    athena.tick()

    assert athena.outcome() == ("left_alone", "bead_canceled")
    assert athena.launches() == []
    record = athena.settle(monitor)
    assert record.followup_outcome == "suppressed"
    assert athena.claim(monitor) is None


@pytest.mark.parametrize("settled_first", [False, True])
def test_a_repeated_restart_asks_first(athena: Commands, settled_first: bool) -> None:
    early = athena.agents.waiting("early", workspace=20)
    athena.machine.boot("b")
    athena.machine.scan()
    # The first recovery began to start somebody, and the machine went down.
    athena.machine.advance(
        {"event": "agent_starting", "key": str(early), "launch_id": "first"}
    )
    monitor = athena.watch()
    athena.machine.boot("c", after=60)
    if settled_first:
        athena.settle(monitor)
        assert "once the machine is ready" in meta_of(monitor)["monitor_followup_error"]

    athena.tick()

    assert athena.outcome() == ("held", "repeated_restart")
    assert athena.launches() == []
    record = athena.settle(monitor)
    # Nothing promises any more that the agent starts by itself.
    assert "start its follow-up agent with" in (record.followup_error or "")
    assert result_of(monitor)["monitor_followup_error"] == record.followup_error
    assert athena.claim(monitor) is None
    assert athena.resume(monitor).spawned


@pytest.mark.parametrize("settled_first", [False, True])
def test_nobody_starts_while_recovery_is_off(
    athena: Commands, monkeypatch: pytest.MonkeyPatch, settled_first: bool
) -> None:
    monitor = athena.watch()
    monkeypatch.setattr("sase.config.get_reboot_recover_agents", lambda: False)
    athena.machine.boot("b")
    if settled_first:
        athena.settle(monitor)

    athena.tick()

    record = athena.settle(monitor)
    assert athena.launches() == [] and athena.claim(monitor) is None
    assert "start its follow-up agent with" in (record.followup_error or "")
    assert athena.resume(monitor).spawned


def test_switching_it_off_midway_frees_the_workspace(
    athena: Commands, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = athena.watch()
    athena.machine.boot("b")
    look_after_boot(athena.machine.store, seconds=60)
    athena.settle(monitor)
    assert athena.claim(monitor) is not None
    monkeypatch.setattr("sase.config.get_reboot_recover_agents", lambda: False)

    athena.tick()

    assert athena.outcome() == ("held", "recovery_off")
    assert athena.launches() == [] and athena.claim(monitor) is None


# --- When something goes wrong ----------------------------------------------


def _dies_at(target: str) -> Callable[[Commands], None]:
    """Return a tick in another process that dies when it calls *target*."""
    module, _, name = target.partition(":")

    def tick(athena: Commands) -> None:
        def die() -> None:
            setattr(
                importlib.import_module(module), name, lambda *_a, **_k: os._exit(9)
            )
            athena.tick()

        assert in_other_process(die)() == 9

    return tick


STEPS = {
    "decided": "sase.reboot.handover:save_start",
    "marked": "sase.monitor.hand_over:resume_monitor",
    "settled": "sase.monitor.resume:launch_followup_agent",
    "started": "sase.monitor.resume:_record_successful_resume",
    "resumed": "sase.reboot.handover:save_fate",
}


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("restarts", [False, True], ids=["same-boot", "next-boot"])
def test_a_recovery_that_dies_starts_nobody_twice(
    athena: Commands, step: str, restarts: bool
) -> None:
    monitor = athena.watch()
    athena.machine.boot("b")
    _dies_at(STEPS[step])(athena)
    started = step in ("started", "resumed")
    assert len(athena.launches()) == int(started)
    if restarts:
        athena.machine.boot("c")

    athena.tick()
    athena.tick()

    assert len(athena.launches()) == 1
    state = athena.machine.rows()["acme--mon"]["state"]
    # If the agent went down again, it is found as an agent, and not here.
    assert state == ("left_alone" if restarts and started else "back")
    assert meta_of(monitor)["monitor_state"] == "lost"


def test_a_launch_without_a_trace_is_left_to_the_user(
    athena: Commands, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = athena.watch()
    athena.machine.boot("b")
    _dies_at("sase.monitor.followup:mark_receiver_spawned")(athena)
    assert len(athena.launches()) == 1

    # The agent may still be on its way.
    athena.tick()
    assert athena.machine.rows()["acme--mon"]["state"] == "starting"
    monkeypatch.setattr(
        "sase.monitor.launch_evidence.FOLLOWUP_DISPATCH_GRACE_SECONDS", 0.0
    )
    athena.tick()

    assert athena.machine.rows()["acme--mon"]["state"] == "needs_you"
    assert len(athena.launches()) == 1
    assert "It may already have run, so look at it first" in _notes()
    assert f"{RESUME} -m MODEL" in _notes()
    assert (
        RestartClaims(athena.machine.store).owner(
            monitor, meta_of(monitor)["monitor_supervisor_identity"]
        )
        == "user"
    )


def _start_another(athena: Commands, monitor: Path) -> None:
    """Check that the command in the summary works, and that only it does."""
    record = athena.settle(monitor)
    assert f"{RESUME} -m MODEL" in (record.followup_error or "")
    assert result_of(monitor)["monitor_followup_error"] == record.followup_error
    before = len(athena.launches())
    with pytest.raises(MonitorResumeError):
        resume_monitor(record)

    assert resume_monitor(record, model="opus").spawned

    assert len(athena.launches()) == before + 1
    assert "The machine restarted" in athena.launches()[-1]["prompt"]


def test_the_agent_without_a_trace_is_locked_out(
    athena: Commands, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = athena.watch()
    athena.machine.boot("b")
    _dies_at("sase.monitor.followup:mark_receiver_spawned")(athena)
    monkeypatch.setattr(
        "sase.monitor.launch_evidence.FOLLOWUP_DISPATCH_GRACE_SECONDS", 0.0
    )
    athena.tick()
    (late,) = athena.launches()

    # If it shows up after all, it does not get to work.
    with pytest.raises(ValueError, match="cannot adopt it"):
        adopt_ordinary_continuation_delivery(env=late["env"], agent_name="acme--1")
    assert athena.claim(monitor) is None
    _start_another(athena, monitor)


def test_a_launch_that_fails_is_reported_with_its_reason(athena: Commands) -> None:
    monitor = athena.watch()
    athena.machine.boot("b")
    athena.launch_error = RuntimeError("the disk is full")

    athena.tick()

    assert athena.machine.rows()["acme--mon"]["state"] == "needs_you"
    assert "the disk is full" in _notes() and f"{RESUME} -m MODEL" in _notes()
    assert athena.launches() == [] and athena.claim(monitor) is None
    athena.launch_error = None
    _start_another(athena, monitor)


def test_two_recoveries_at_once_start_one_agent(athena: Commands) -> None:
    athena.watch()
    athena.machine.boot("b")
    look_after_boot(athena.machine.store, seconds=60)

    codes = [in_other_process(athena.tick) for _ in range(3)]
    for wait in codes:
        # Whoever is slower may give up. The next tick goes on.
        assert wait() in (0, 1)
    athena.tick()

    assert len(athena.launches()) == 1
    assert athena.outcome()[0] == "back"


def test_a_second_recovery_leaves_a_hand_over_under_way_alone(
    athena: Commands, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = athena.watch()
    athena.machine.boot("b")
    look_after_boot(athena.machine.store, seconds=60)
    start = handover._start_agent
    meanwhile: list[object] = []

    def start_beside_another(turn: Turn) -> Fate:
        # The start is saved, and no receipt says yet that it goes on.
        store = athena.machine.store
        meanwhile.append(handover.settle_hand_overs(store))
        meanwhile.append(handover.hand_over_command(store, str(monitor)).outcome)
        meanwhile.append(athena.outcome()[0])
        return start(turn)

    monkeypatch.setattr(handover, "_start_agent", start_beside_another)

    assert athena.tick().back == 1

    assert meanwhile == [[], "starting", "starting"]
    assert len(athena.launches()) == 1
    assert athena.outcome()[0] == "back"


def test_a_recovery_that_dies_with_the_lock_does_not_keep_it(
    athena: Commands,
) -> None:
    athena.watch()
    athena.machine.boot("b")
    _dies_at("sase.reboot.handover:_start_agent")(athena)
    assert athena.outcome()[0] == "starting" and athena.launches() == []

    assert athena.tick().back == 1

    assert len(athena.launches()) == 1
    assert athena.outcome()[0] == "back"


def test_only_a_busy_lock_is_passed_over(
    athena: Commands, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_options: object) -> None:
        raise GateError("lock_failed", "x", "no locks on this disk")

    monkeypatch.setattr(handover, "file_lock", broken)

    with pytest.raises(GateError, match="no locks"):
        handover.settle_hand_overs(athena.machine.store)


# --- What others must not do meanwhile --------------------------------------


def test_nothing_else_takes_over_while_the_agent_is_due(athena: Commands) -> None:
    monitor = athena.watch()
    athena.machine.boot("b")
    look_after_boot(athena.machine.store, seconds=60)
    athena.settle(monitor)
    assert member_facts(record_from_disk(monitor))["recovery_in_flight"] is True

    athena.tick()
    assert member_facts(record_from_disk(monitor))["recovery_in_flight"] is False


def test_a_lost_command_that_nobody_continues_is_stranded(
    commands: Commands,  # noqa: F811
) -> None:
    monitor = commands.watch()
    commands.machine.boot("b")
    commands.settle(monitor)

    assert member_facts(record_from_disk(monitor))["recovery_in_flight"] is False


def test_damaged_records_are_left_to_the_user(athena: Commands) -> None:
    monitor = athena.watch()
    _damage_policy(monitor)
    athena.agents.touch(monitor)
    athena.machine.boot("b")

    athena.tick()

    assert athena.machine.rows()["acme--mon"]["state"] == "needs_you"
    assert athena.launches() == []
    record = athena.settle(monitor)
    assert "start its follow-up agent with" in (record.followup_error or "")
    # A person who has looked at it can still go on.
    assert athena.resume(monitor).spawned
