"""A person who changes a bead is told what happens to the change next."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from sase.bead.changes import outlook
from sase.bead.changes.outlook import (
    NoteOutlook,
    _AgentOutlook,
    _render_outlooks,
    note_outlook,
)
from sase.bead.changes.session import current_change_session
from sase.bead.changes.unread import start_finishing
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from sase.core import time as core_time
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)
from sase.core.paths import sase_projects_dir
from sase.core.process_identity import process_identity_token
from sase.main.bead_fast_path import try_handle_bead_fast_path
from tests.main.monitor_handler_helpers import make_monitor
from tests.monitor._fixtures import DEAD_PID, make_starter_agent
from tests.test_bead.bead_changes_test_helpers import (
    AGENT,
    BeadChangesWorld,
    make_bead_changes_world,
)

NEXT_COMMAND = "Its agent will see this after its next sase command."
FINISHED = "Its agent has already finished and will not see this."
NOBODY = "No agent is running on this bead."


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> BeadChangesWorld:
    """A bead in progress for an agent that has started its first turn."""
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    world.as_person()
    world.run("update", world.bead_id, "--status", "in_progress", "--assignee", AGENT)
    world.start_turn()
    world.as_person()
    _index()
    return world


def _index() -> None:
    sase_projects_dir().mkdir(parents=True, exist_ok=True)
    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


def _alive() -> dict[str, object]:
    """Name this process, which the pinned test clock would date before boot."""
    return {
        "pid": os.getpid(),
        "process_identity": process_identity_token(os.getpid()),
    }


def _run(
    world: BeadChangesWorld, name: str = AGENT, *, hour: int = 12, **meta: object
) -> Path:
    """Record one live turn of an agent on the bead."""
    fields: dict[str, object] = {
        "bead_id": world.bead_id,
        **_alive(),
        "run_started_at": core_time.local_now().isoformat(),
        **meta,
    }
    path = Path(make_starter_agent("proj", f"20261223{hour}0000", name, **fields))
    _index()
    return path


def _finish(run: Path, outcome: str = "completed") -> None:
    (run / "done.json").write_text(json.dumps({"outcome": outcome}), encoding="utf-8")
    _index()


def _note(world: BeadChangesWorld) -> list[str]:
    """Leave a note as a person; return the reply after the first line."""
    world.as_person()
    out, _ = world.run("note", world.bead_id, "Keep the JSON shape.")
    first, *rest = out.splitlines()
    assert first == f"Noted: {world.bead_id} — Worked bead"
    return rest


def test_a_working_agent_sees_it_at_its_next_command(world: BeadChangesWorld) -> None:
    _run(world)

    assert _note(world) == [NEXT_COMMAND]


def test_a_waiting_agent_sees_it_after_the_named_monitor(
    world: BeadChangesWorld,
) -> None:
    _finish(_run(world))
    make_monitor(
        "proj",
        "20261223130000",
        f"{AGENT}--mon",
        lane=AGENT,
        monitor_id="aaa111",
        bead_id=world.bead_id,
        run_started_at=(core_time.local_now() - timedelta(minutes=8)).isoformat(),
        **_alive(),
    )
    _index()

    assert _note(world) == [
        "Its agent is waiting on a monitor (just check, 8m so far) "
        "and will see this when that finishes.",
        "To stop the monitor now, add -i to a note.",
    ]


def test_a_queued_turn_sees_it_when_it_starts(world: BeadChangesWorld) -> None:
    run = _run(world, run_started_at=None)
    (run / "waiting.json").write_text(json.dumps({"waiting_for": []}), encoding="utf-8")
    _index()

    assert _note(world) == ["Its agent will see this when its next turn starts."]


def test_a_finished_agent_does_not_see_it(world: BeadChangesWorld) -> None:
    _finish(_run(world))

    assert _note(world) == [FINISHED]


def test_an_agent_that_started_finishing_does_not_see_it(
    world: BeadChangesWorld,
) -> None:
    _run(world)
    world.as_agent()
    session = current_change_session()
    assert session is not None
    start_finishing(session)

    assert _note(world) == [FINISHED]


def test_a_dead_agent_is_not_running(world: BeadChangesWorld) -> None:
    _run(world, pid=DEAD_PID, process_identity=None)

    assert _note(world) == [NOBODY]


def test_an_agent_without_a_record_may_not_see_it(world: BeadChangesWorld) -> None:
    _run(world)
    for path in world.ledger_files():
        path.unlink()

    assert _note(world) == [
        "Its agent is running, but SASE is not tracking what it reads, "
        "so it may not see this."
    ]


def test_an_agent_this_machine_never_ran_is_elsewhere(world: BeadChangesWorld) -> None:
    for path in world.ledger_files():
        path.unlink()

    assert _note(world) == [
        "Its agent is not on this machine. If it runs on another one, "
        "it will see this after that machine syncs its beads."
    ]


def test_an_unassigned_bead_has_no_agent(world: BeadChangesWorld) -> None:
    for path in world.ledger_files():
        path.unlink()
    world.run("update", world.bead_id, "--status", "open", "--assignee", "")

    assert _note(world) == [NOBODY]


def test_every_active_agent_is_named(world: BeadChangesWorld) -> None:
    _run(world)
    world.start_turn("helper")
    _run(world, "helper", hour=13)
    world.start_turn("gone")
    _finish(_run(world, "gone", hour=14))

    assert _note(world) == [
        f"Agent {AGENT} will see this after its next sase command.",
        "Agent helper will see this after its next sase command.",
    ]


@pytest.mark.parametrize("fast", [True, False])
def test_only_a_change_an_agent_must_read_gets_a_reply(
    world: BeadChangesWorld, fast: bool
) -> None:
    _run(world)
    # An older unread change must not count as this command's.
    _note(world)

    def update(*argv: str) -> list[str]:
        if not fast:
            return world.run("update", world.bead_id, *argv)[0].splitlines()
        world.capsys.readouterr()
        assert try_handle_bead_fast_path(["update", world.bead_id, *argv]) == 0
        return world.capsys.readouterr().out.splitlines()

    assert len(update("--model", "opus")) == 1
    assert update("--title", "New title")[1:] == [NEXT_COMMAND]
    # The same title again changes nothing.
    assert NEXT_COMMAND not in update("--title", "New title")


def test_close_and_open_get_a_reply(world: BeadChangesWorld) -> None:
    _run(world)

    out, _ = world.run("close", world.bead_id, "--resolution", "superseded")
    assert out.splitlines()[-1] == NEXT_COMMAND
    out, _ = world.run("open", world.bead_id)
    assert out.splitlines()[-1] == NEXT_COMMAND


def test_a_close_that_is_not_pushed_promises_nothing(world: BeadChangesWorld) -> None:
    _run(world)

    out, _ = world.run(
        "close", world.bead_id, "--resolution", "superseded", "--no-push"
    )

    assert len(out.splitlines()) == 1


def test_an_agent_gets_no_reply(world: BeadChangesWorld) -> None:
    _run(world)
    world.as_agent("other")

    out, _ = world.run("note", world.bead_id, "From another agent.")

    assert len(out.splitlines()) == 1


def test_a_missing_index_or_ledger_leaves_the_note_alone(
    world: BeadChangesWorld,
) -> None:
    _run(world)
    default_agent_artifact_index_path().unlink()
    assert _note(world) == []

    def broken(_bead_id: str) -> None:
        raise OSError("ledger unavailable")

    world.monkeypatch.setattr(outlook, "list_session_records", broken)
    assert _note(world) == []


def _follow(world: BeadChangesWorld, name: str, hour: int, **meta: object) -> Path:
    """Record one live turn of an agent that follows the bead."""
    world.start_following(name)
    return _run(world, name, hour=hour, bead_id=None, **meta)


def test_one_or_two_agents_keep_a_sentence_each(world: BeadChangesWorld) -> None:
    _run(world)
    _follow(world, "cdx", 13)

    assert sorted(_note(world)) == [
        "Agent cdx will see this after its next sase command.",
        f"Agent {AGENT} will see this after its next sase command.",
    ]


def test_a_crowd_with_followers_gets_one_sentence(world: BeadChangesWorld) -> None:
    _run(world)
    for hour, name in enumerate(("cdx", "cld", "gem"), start=13):
        run = _follow(world, name, hour, run_started_at=None)
        (run / "waiting.json").write_text(
            json.dumps({"waiting_for": []}), encoding="utf-8"
        )
    _index()

    assert _note(world) == ["1 agent will see this now, 3 when they start."]


def test_a_summary_counts_each_way_of_seeing_a_change() -> None:
    agents = (
        _AgentOutlook("working", "a"),
        _AgentOutlook("working", "b", follows=True),
        _AgentOutlook("monitoring", "c", follows=True),
        _AgentOutlook("asking", "d", follows=True),
        _AgentOutlook("asking", "e", follows=True),
        _AgentOutlook("elsewhere", "f", follows=True),
        _AgentOutlook("working", "g", tracked=False, follows=True),
    )

    assert _render_outlooks({"x-1": agents}) == [
        "2 agents will see this now, 1 when its monitor finishes, "
        "2 when you answer them, 1 after its machine syncs. "
        "1 more may not see this: SASE is not tracking it."
    ]
    untracked = tuple(
        _AgentOutlook("working", name, tracked=False, follows=True) for name in "abc"
    )
    assert _render_outlooks({"x-1": untracked}) == [
        "3 agents may not see this: SASE is not tracking them."
    ]


def test_each_bead_with_a_crowd_gets_its_own_summary() -> None:
    crowd = tuple(_AgentOutlook("starting", name, follows=True) for name in "abc")
    owner = (_AgentOutlook("working", "d"),)

    assert _render_outlooks({"x-1": crowd, "x-2": owner}) == [
        "On x-1, 3 agents will see this when they start.",
        "The agent on x-2 will see this after its next sase command.",
    ]


def test_a_crowd_without_followers_keeps_a_sentence_each() -> None:
    agents = tuple(_AgentOutlook("working", name) for name in "abc")

    assert len(_render_outlooks({"x-1": agents})) == 3


def test_several_beads_name_only_the_ones_with_an_agent() -> None:
    working = _AgentOutlook("working", "a")
    ended = _AgentOutlook("finished", "b")

    assert _render_outlooks({"x-1": (working,), "x-2": (ended,), "x-3": (ended,)}) == [
        "The agent on x-1 will see this after its next sase command."
    ]
    assert _render_outlooks({"x-2": (ended,), "x-3": (ended,)}) == [
        "No agent is running on these beads."
    ]


def _wait_on_monitor(world: BeadChangesWorld, state: str = "running") -> None:
    _finish(_run(world))
    make_monitor(
        "proj",
        "20261223130000",
        f"{AGENT}--mon",
        lane=AGENT,
        monitor_id="aaa111",
        monitor_state=state,
        bead_id=world.bead_id,
        **_alive(),
    )
    _index()


def _wait_for_answer(world: BeadChangesWorld) -> None:
    _finish(_run(world))
    _run(
        world,
        f"{AGENT}--gate",
        hour=13,
        agent_session=AGENT,
        agent_session_role="gate",
        gate_id="gate-1",
    )


def _queue(world: BeadChangesWorld) -> None:
    run = _run(world, run_started_at=None)
    (run / "waiting.json").write_text(json.dumps({"waiting_for": []}), encoding="utf-8")
    _index()


def _forget_reads(world: BeadChangesWorld) -> None:
    for path in world.ledger_files():
        path.unlink()


def _run_untracked(world: BeadChangesWorld) -> None:
    _run(world)
    _forget_reads(world)


def _add_helper(world: BeadChangesWorld) -> None:
    _run(world)
    world.start_turn("helper")
    _run(world, "helper", hour=13)


def _before_a_note(world: BeadChangesWorld) -> NoteOutlook | None:
    """Return what the Add note dialog says before anything is written."""
    world.as_person()
    with BeadProject(world.person_store, beads_dirname=BEADS_DIRNAME_ROOT) as store:
        return note_outlook(store.beads_dir, store.show(world.bead_id))


@pytest.mark.parametrize(
    ("arrange", "expected"),
    [
        (_run, ("working", f"{AGENT} sees this after its next sase command.")),
        (
            _wait_on_monitor,
            ("monitoring", f"{AGENT} sees this when its monitor finishes."),
        ),
        (
            lambda world: _wait_on_monitor(world, "staged"),
            ("starting", f"{AGENT} sees this when its next turn starts."),
        ),
        (_wait_for_answer, ("asking", f"{AGENT} sees this when you answer it.")),
        (_queue, ("starting", f"{AGENT} sees this when its next turn starts.")),
        (
            lambda world: _finish(_run(world)),
            ("finished", f"{AGENT} has finished and will not see this."),
        ),
        (
            lambda world: _run(world, source_machine="mac"),
            ("elsewhere", f"{AGENT} sees this after mac syncs its beads."),
        ),
        (
            _forget_reads,
            ("elsewhere", f"{AGENT} sees this after its machine syncs its beads."),
        ),
        (
            _run_untracked,
            ("working", f"{AGENT} may not see this: SASE is not tracking it."),
        ),
        (
            _add_helper,
            ("working", f"{AGENT} sees this after its next sase command. (+1 more)"),
        ),
    ],
    ids=[
        "working",
        "monitoring",
        "monitor-not-started",
        "asking",
        "queued",
        "finished",
        "another-machine",
        "unknown-machine",
        "untracked",
        "several",
    ],
)
def test_a_dialog_says_who_sees_a_note_before_it_is_written(
    world: BeadChangesWorld,
    arrange: Callable[[BeadChangesWorld], object],
    expected: tuple[str, str],
) -> None:
    arrange(world)

    found = _before_a_note(world)

    assert found is not None
    assert (found.state, found.line) == expected
    assert found.agent == AGENT


def test_a_dialog_says_that_no_agent_is_there(world: BeadChangesWorld) -> None:
    _run(world, pid=DEAD_PID, process_identity=None)

    assert _before_a_note(world) == NoteOutlook(
        "none", "", "No agent is working on this bead."
    )


def test_a_dialog_says_nothing_when_sase_cannot_tell(
    world: BeadChangesWorld, tmp_path: Path
) -> None:
    _run(world)
    with BeadProject(world.person_store, beads_dirname=BEADS_DIRNAME_ROOT) as store:
        issue = store.show(world.bead_id)
    assert note_outlook(tmp_path / "sdd" / "beads", issue) is None

    default_agent_artifact_index_path().unlink()
    assert _before_a_note(world) is None

    def broken(_bead_id: str) -> None:
        raise OSError("ledger unavailable")

    world.monkeypatch.setattr(outlook, "list_session_records", broken)
    assert _before_a_note(world) is None
