"""Canceling a bead stops the agent working on it, with every process real.

The agent runs in the runner that ``sase run`` starts, and the person closes the
bead with ``sase bead close`` in another checkout. Only the model is scripted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
import time
from typing import Any

import pytest

from sase.agent.bead_stop.saved_work import read_saved_work
from sase.agent.process_tree import process_is_running
from sase.bead.changes import bead_event_origin
from sase.running_field import get_claimed_workspaces
from sase.scripts._bead_cancel_checks_pass import PassCounts, run_pass
from sase.scripts._bead_cancel_checks_state import CancelChecksState
from sase.workspace_provider.snapshot import restore_git_snapshot
from tests.fakey._agent_hijack_canary_support import WORKSPACE_NUM, read_json
from tests.fakey._bead_change_harness import (
    AGENT,
    BeadChangeHarness,
    git,
    open_store,
    signal,
    wait_for,
)

CANCEL = ("-R", "canceled", "-r", "Not needed")

MakeWorld = Callable[..., BeadChangeHarness]


@pytest.fixture
def make_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[MakeWorld]:
    made: list[BeadChangeHarness] = []

    def make(**options: Any) -> BeadChangeHarness:
        made.append(BeadChangeHarness(tmp_path, monkeypatch, **options))
        return made[0]

    yield make
    for world in made:
        world.close()


def _at_work(world: BeadChangeHarness) -> dict[str, Any]:
    """Start an agent that has unsaved work and would go on for long."""
    world.turn(1, world.edit(), signal("ready"), wait_for("never"))
    world.launch()
    world.wait_signal("ready")
    [run] = world.runs()
    assert process_is_running(run["pid"])
    return run


def _claimed(world: BeadChangeHarness) -> bool:
    return any(
        claim.workspace_num == WORKSPACE_NUM
        for claim in get_claimed_workspaces(str(world.project_file))
    )


def _assert_stopped(world: BeadChangeHarness, run: dict[str, Any]) -> None:
    done = read_json(run["_dir"] / "done.json")
    assert done["outcome"] == "stopped", done
    assert not process_is_running(run["pid"])
    assert not _claimed(world)
    # Nothing was restarted, retried or followed up.
    world.wait_for_all(1)
    assert world.follow_ups() == 0
    assert world.status() == "closed"


def test_a_working_agent_is_stopped_and_its_work_is_kept(
    make_world: MakeWorld, tmp_path: Path
) -> None:
    world = make_world()
    run = _at_work(world)

    reply = world.person("bead", "close", world.bead, *CANCEL)

    first, stopped, *rest = reply.stdout.splitlines()
    assert first.startswith("✓ Closed") and stopped == f"  Stopped {AGENT}."
    assert "will see this" not in reply.stdout
    _assert_stopped(world, run)
    work = read_saved_work(run["_dir"])
    assert work is not None and not work.errors
    [saved] = work.repos
    assert any(saved.ref in line for line in rest)
    restore_git_snapshot(saved.ref, tmp_path / "restored")
    text = (tmp_path / "restored" / "work.txt").read_text(encoding="utf-8")
    assert text == "done\n"


def test_an_agent_that_waits_on_a_monitor_never_continues(
    make_world: MakeWorld,
) -> None:
    world = make_world()
    world.turn(1, world.monitor(world.hold("checking", "checked")))
    world.launch()
    world.wait_running()

    reply = world.person("bead", "close", world.bead, *CANCEL)

    assert "Stopped" in reply.stdout, reply.stdout
    world.wait_for_all(1)
    assert world.follow_ups() == 0
    assert world.monitor_run()["monitor_state"] == "stopped"


def test_an_agent_that_is_finishing_may_finish(make_world: MakeWorld) -> None:
    world = make_world(holds=True)
    world.launch()
    world.wait_signal("finalizing")

    reply = world.person("bead", "close", world.bead, *CANCEL)

    assert reply.stdout.splitlines()[1:] == [
        f"  {AGENT} was already finishing, so it was left to finish."
    ]
    world.release("finalized")
    world.wait_for_all(1)
    [run] = world.runs()
    assert read_json(run["_dir"] / "done.json")["outcome"] == "completed"


def test_keeping_the_agents_keeps_them_from_the_job_too(
    make_world: MakeWorld,
) -> None:
    world = make_world()
    run = _at_work(world)
    job = _Job(world)

    reply = world.person("bead", "close", world.bead, *CANCEL, "-k")
    assert "Stopped" not in reply.stdout

    assert job.run().stopped == 0
    assert process_is_running(run["pid"])


def test_the_job_stops_an_agent_whose_cancel_did_not(make_world: MakeWorld) -> None:
    world = make_world()
    run = _at_work(world)
    job = _Job(world)
    # As if the command had died right after it saved the close.
    store = world.primary / "sase" / "repos" / "beads"
    git(store, "pull", "--rebase")
    with bead_event_origin("human"), open_store(store) as beads:
        beads.close([world.bead], reason="Not needed", resolution="canceled")
    git(store, "add", ".")
    git(store, "commit", "-m", "cancel")
    git(store, "push")

    counts = job.run()

    assert (counts.canceled, counts.stopped, counts.pending) == (1, 1, 0)
    _assert_stopped(world, run)


class _Job:
    """The scheduler job, after its first pass."""

    def __init__(self, world: BeadChangeHarness) -> None:
        self._state = CancelChecksState()
        first = self.run()
        assert world.project in self._state.stores and first.armed

    def run(self) -> PassCounts:
        counts = run_pass(
            self._state,
            lambda: None,
            now=time.time(),
            deadline=time.monotonic() + 45,
        )
        assert not counts.failed, counts.warnings
        return counts
