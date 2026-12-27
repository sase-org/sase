"""Restarts at a bad time, and agents that a restart does not bring back.

Every process is real, as in :mod:`tests.fakey.test_reboot_e2e`.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.fakey._reboot_harness import RebootHarness

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/environ").exists(), reason="finds its processes in /proc"
)

#: Where a job can die while it starts an agent, each right before the next step.
_STEPS = (
    "sase.reboot.replay:_save_start",
    "sase.reboot.replay:_create_process",
    "sase.reboot.launch:Launch.note_process",
    "sase.running_field:transfer_workspace_claim",
    "sase.reboot.launch:Launch.grant",
    "sase.reboot.replay:_await_return",
)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RebootHarness]:
    world = RebootHarness(tmp_path, monkeypatch)
    yield world
    world.close()


def test_only_restarts_that_the_host_saw_count(world: RebootHarness) -> None:
    world.launch_prompts("%id:casualty\n%wait:anchor\nDo the work.")
    world.wait_until_waiting("casualty")
    # This machine never ran the service before.
    world.restart(power_cut=True)
    world.tick()
    assert world.outcomes() == {} and world.summaries() == []

    world.launch_prompts("%id:waiter\n%wait:anchor\nDo the work.")
    world.wait_until_waiting("waiter")
    before = world.identity("waiter")
    # An agent that is back can wait through the next restart as well.
    for number in (1, 2):
        world.restart(power_cut=number == 2)
        world.busy_tick()
        assert world.outcomes() == {"waiter": ("back", "not_started")}
        world.assert_is_back(before)
        assert len(world.runners("waiter")) == number + 1
        assert len(world.summaries()) == number
        world.let_hours_pass(1)

    # Now the machine goes down again right after a recovery.
    world.restart()
    world.tick()
    world.assert_is_back(before)
    world.restart()
    for _ in range(2):
        world.busy_tick()

    assert world.outcomes() == {"waiter": ("held", "repeated_restart")}
    assert len(world.runners("waiter")) == 4 and world.alive_runners("waiter") == []
    assert world.identity("waiter") == before
    assert len(world.summaries()) == 4
    assert world.summaries()[-1].notes[-1].endswith("run: sase agent restart waiter")
    assert len(world.runners("casualty")) == 1 and world.model_turns() == []


@pytest.mark.parametrize("down_again", [False, True], ids=["next-tick", "next-boot"])
def test_a_job_that_dies_anywhere_starts_nobody_twice(
    world: RebootHarness, down_again: bool
) -> None:
    world.start_host()
    names = [f"waiter{number}" for number in range(len(_STEPS))]
    world.launch_prompts(*(f"%id:{name}\n%wait:anchor\nDo the work." for name in names))
    world.wait_until_waiting(*names)
    before = {name: world.identity(name) for name in names}
    world.restart(power_cut=True)

    for step in _STEPS:
        world.tick_that_dies(before=step)
    if down_again:
        world.let_hours_pass(1)
        world.restart(power_cut=True)
    # Several jobs and a new host look at what is left, all at the same time.
    world.restart_host()

    def are_back() -> bool:
        world.busy_tick()
        return {state for state, _ in world.outcomes().values()} == {"back"}

    world.wait_until(are_back, "all agents to be back")
    for name in names:
        world.assert_is_back(before[name])
    assert len(world.summaries()) == 1

    world.launch_prompts("%id:anchor\nGo first.")
    world.wait_until_done("anchor", *names)
    assert sorted(world.model_turns()) == ["anchor", *names]


def test_nobody_comes_back_while_it_is_switched_off(world: RebootHarness) -> None:
    world.start_host()
    world.busy_tick()
    epic = world.epic("First", "Second")
    world.keep_busy(f"{epic}.1")
    world.person("bead", "work", epic, "--yes-to-all")
    world.wait_until_working(f"{epic}.1")
    world.wait_until_waiting(f"{epic}.2", f"{epic}.land")
    world.go_down()
    world.configure(recover_agents=False)
    world.boot()
    for _ in range(2):
        world.busy_tick()
    assert world.claims() == {}

    # Nothing is made up for later, not even by a relaunch of the epic.
    world.configure(recover_agents=True)
    for _ in range(2):
        world.busy_tick()

    assert world.outcomes() == {} and world.summaries() == []
    assert all(len(world.runners(name)) == 1 for name in world.agents())
    assert world.model_turns() == [f"{epic}.1"]


def test_an_epic_from_an_older_sase_is_relaunched_once(world: RebootHarness) -> None:
    world.configure(limit=1)
    world.start_host()
    # The job only counts agents that it saw, or that started after it did.
    world.busy_tick()
    world.keep_busy("anchor")
    world.launch_prompts("%id:anchor\nGo first.")
    world.wait_until_working("anchor")
    # So the first phase has to queue, and the whole epic waits.
    epic = world.epic("First", "Second")
    first, *others = names = [f"{epic}.{role}" for role in (1, 2, "land")]
    world.person("bead", "work", epic, "--yes-to-all")
    world.wait_until_waiting(*names)
    cut_off = {name: world.turn_dir(name) for name in names}
    world.go_down()
    world.as_from_an_older_sase(*names)
    world.boot()

    def is_relaunched() -> bool:
        world.busy_tick()
        agents = world.agents()
        return all(agents.get(name) not in (None, cut_off[name]) for name in names)

    world.wait_until(is_relaunched, "the epic to be relaunched")
    relaunched = {name: world.turn_dir(name) for name in names}
    world.wait_until_done(first)
    world.wait_until_waiting(*others)
    for _ in range(2):
        world.busy_tick()

    # The restart brought nobody back itself, and said who takes care of it.
    assert set(world.outcomes().values()) == {
        ("held", "working"),
        ("needs_you", "no_saved_start"),
    }
    (summary,) = world.summaries()
    assert any("SASE relaunches epic" in note for note in summary.notes)
    assert {name: world.turn_dir(name) for name in names} == relaunched
    assert all(len(world.runners(name)) == 1 for name in names)
    assert world.model_turns() == ["anchor", first]
