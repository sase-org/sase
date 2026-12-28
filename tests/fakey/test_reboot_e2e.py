"""Agents come back after a restart of the machine, with every process real.

See :mod:`tests.fakey._reboot_harness` for what a restart is in here. The
``tests/test_reboot_*`` files cover each part of the recovery alone, with every
case.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from sase.agent._agent_session_promotion import agent_session_root_role_suffix
from sase.agent.cut_off import cut_off_notes
from tests.fakey._reboot_harness import RebootHarness

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/environ").exists(), reason="finds its processes in /proc"
)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RebootHarness]:
    world = RebootHarness(tmp_path, monkeypatch)
    yield world
    world.close()


@pytest.mark.parametrize("power_cut", [False, True], ids=["shutdown", "power-cut"])
def test_everybody_comes_back_in_their_place(
    world: RebootHarness, power_cut: bool
) -> None:
    world.configure(limit=1)
    world.start_host()
    epic = world.epic("First", "Second", "Third")
    working, *siblings, land = [f"{epic}.{role}" for role in (1, 2, 3, "land")]
    world.keep_busy(working)
    world.person("bead", "work", epic, "--yes-to-all")
    world.wait_until_working(working)
    world.launch_prompts(
        "%id:queued\nTake your turn.",
        "%id:timer\n%wait(time=1h)\nDo it later.",
        "%id:plain\n%wait:anchor\nGo second.",
        f"%id(dropped, bead={world.bead})\n%wait:anchor\nDo the work.",
    )
    world.launch_swarm(
        "%clan:swarm\n%id:swarm.a\n%wait:anchor\nLook around.",
        "%id(b, clan=swarm)\n%wait\n#_ask",
        macros={"_ask": "Sum it all up."},
    )
    returning = [*siblings, land, "queued", "timer", "plain", "swarm.a", "swarm.b"]
    world.wait_until_waiting(*returning, "dropped")
    before = {name: world.identity(name) for name in returning}
    place = world.wait_marker("queued")["slot_requested_at"]

    world.go_down(power_cut=power_cut)
    assert bool(cut_off_notes()) is not power_cut
    world.let_timer_expire("timer")
    world.cancel_elsewhere(world.bead)
    world.boot()

    # The host knows who was cut off, and starts nobody.
    assert world.outcomes() == {
        working: ("held", "working"),
        **dict.fromkeys([*returning, "dropped"], ("pending", "not_started")),
    }
    assert all(len(world.runners(name)) == 1 for name in world.agents())

    # Somebody else takes the only slot before the others are back.
    world.keep_busy("anchor")
    world.launch_prompts("%id:anchor\nGo first.")
    world.wait_until_working("anchor")
    for _ in range(2):
        world.busy_tick()

    for name in returning:
        world.assert_is_back(before[name])
        assert len(world.runners(name)) == 2
    assert world.wait_marker("queued")["slot_requested_at"] == place
    assert world.outcomes()["dropped"] == ("left_alone", "bead_canceled")
    for name in ("dropped", working):
        assert len(world.runners(name)) == 1 and world.alive_runners(name) == []
    # Nobody was let go too early.
    assert world.model_turns() == [working, "anchor"]
    (summary,) = world.summaries()
    assert summary.notes[0].endswith("8 agents are back, 1 needs you")
    assert f"{working} was cut off while working" in summary.notes[2]
    assert summary.notes[2].endswith(f"sase reboot resume {working}")
    assert not any("sase bead work" in note for note in summary.notes)
    if power_cut:
        # The rest does not depend on how the machine went down.
        return

    world.let_finish("anchor")
    world.wait_until_done("anchor", "queued", "timer", "plain", "swarm.a", "swarm.b")
    turns = world.model_turns()
    assert turns[:3] == [working, "anchor", "queued"]
    assert sorted(turns[3:]) == ["plain", "swarm.a", "swarm.b", "timer"]
    assert "Sum it all up." in world.prompt_of("swarm.b")

    # The old runner stays stopped. Its phase continues in the same workspace
    # and its siblings wait for the bead to close.
    original = world.turn_dir(working)
    root = working + agent_session_root_role_suffix(world.meta(working))
    claim = world.claims()[original.name]
    assert claim.pinned
    assert len(world.runners(working)) == 1
    world.let_finish(working)
    world.race_resumes(working)
    successor = f"{working}--1"
    world.wait_until_done(successor)
    assert len(world.runners(successor)) == 1
    assert world.meta(successor)["workspace_num"] == claim.workspace_num
    assert world.meta(successor)["bead_id"] == working
    assert world.turn_dir(root) == original
    assert world.state()["record"]["agents"][str(original)]["launches"] == 1
    assert world.model_turns() == [*turns, successor]
    assert not any(map(world.is_done, siblings))
    world.person("bead", "close", working, "-n", "It is done.")
    world.wait_until_done(*siblings)
    assert sorted(world.model_turns()[len(turns) :]) == [successor, *siblings]
    assert len(world.alive_runners(land)) == 1 and not world.is_done(land)
    assert all(len(world.runners(name)) == 2 for name in (*siblings, land))
    assert "nothing_to_recover" in world.tick() and len(world.summaries()) == 1


def test_nobody_starts_before_everything_is_ready(world: RebootHarness) -> None:
    world.start_host()
    world.launch_prompts("%id:waiter\n%wait:anchor\nDo the work.")
    world.wait_until_waiting("waiter")
    before = world.identity("waiter")
    world.restart()

    with world.without_provider():
        assert "fakey is not installed" in world.tick()
    with world.without_git():
        assert "waiting=1" in world.tick()
        # Its claim is kept for as long as that takes.
        world.busy_tick()
        assert world.identity("waiter") == before
    assert len(world.runners("waiter")) == 1 and world.summaries() == []
    (row,) = world.state()["record"]["agents"].values()
    assert (row["state"], row["launches"]) == ("pending", 0)

    world.tick()

    world.assert_is_back(before)
    assert len(world.summaries()) == 1


@pytest.mark.parametrize("power_cut", [False, True], ids=["shutdown", "power-cut"])
def test_a_cut_off_command_is_handed_over_once(
    world: RebootHarness, power_cut: bool
) -> None:
    world.start_host()
    world.script(
        "builder",
        world.watches("echo half way; sleep 600", next_step="Report the build."),
    )
    world.script("quiet", world.watches("echo collecting; sleep 600"))
    world.launch_prompts("%id:builder\nBuild it.", "%id:quiet\nLook around.")
    world.wait_until_watching("builder", "quiet")
    held = world.claims()[world.turn_dir("builder--mon").name].workspace_num

    world.go_down(power_cut=power_cut)
    world.boot()

    # The host knows what was cut off, and starts nobody.
    assert world.outcomes() == {
        "builder--mon": ("pending", "command_cut_off"),
        "quiet--mon": ("needs_you", "no_follow_up"),
    }
    turns = world.model_turns()
    # Whoever looks first settles the monitors. That starts nobody either, and
    # keeps the workspace.
    world.person("monitor", "list", "--all")
    for name in ("builder--mon", "quiet--mon"):
        assert world.meta(name)["monitor_state"] == "lost"
    with world.without_provider():
        assert "waiting=1" in world.busy_tick()["reboot_recovery"]
    assert world.model_turns() == turns and "builder--1" not in world.agents()
    assert world.claims()[world.turn_dir("builder--mon").name].workspace_num == held

    for _ in range(2):
        world.busy_tick()

    world.wait_until_done("builder--1")
    assert world.model_turns() == [*turns, "builder--1"]
    assert world.meta("builder--1")["workspace_num"] == held
    prompt = world.prompt_of("builder--1")
    assert "The machine restarted while this command was running" in prompt
    assert "half way" in prompt and "Report the build." in prompt
    assert world.outcomes()["builder--mon"] == ("back", "command_cut_off")
    assert world.meta("builder--mon")["monitor_followup_outcome"] == "launched"
    (summary,) = world.summaries()
    assert summary.notes[0].endswith("1 agent is back, 1 needs you")
    assert summary.notes[1].endswith("builder--mon to builder--1")
    assert "sase monitor show" in summary.notes[2]
