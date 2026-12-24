"""``sase bead note -i`` and the line that offers it."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.bead.changes.interrupt import (
    InterruptChoice,
    interrupt_choice,
    interrupt_for_note,
)
from sase.bead.model import BeadNote, Issue, IssueType
from sase.core import time as core_time
from sase.dev_update.code_swap_lock import guarded_exec_argv
from sase.main.parser import create_parser
from sase.main.parser_root_args import normalize_bead_note_args
from sase.monitor.interrupt import InterruptResult
from sase.monitor_interrupt import MonitorInterrupt
from tests.monitor._fixtures import make_starter_agent
from tests.monitor._interrupt import (
    kill_leftovers,
    make_interrupt_world,
    python_command,
    stubborn,
)

from .bead_changes_test_helpers import BeadChangesWorld, make_bead_changes_world

OFFER = "To stop the monitor now, add -i to a note."


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> BeadChangesWorld:
    made = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    monkeypatch.delenv("SASE_MONITOR_ID", raising=False)
    made.as_person()
    made.run("update", made.bead_id, "--assignee", "acme")
    return made


@pytest.fixture
def interrupts(monkeypatch: pytest.MonkeyPatch) -> list[MonitorInterrupt]:
    """Record interrupts instead of stopping anything."""
    seen: list[MonitorInterrupt] = []

    def interrupt(_record: Any, request: MonitorInterrupt) -> InterruptResult:
        seen.append(request)
        return InterruptResult("stopped", elapsed_seconds=494.0, agent_started=True)

    monkeypatch.setattr("sase.monitor.interrupt.interrupt_monitor", interrupt)
    return seen


def _monitor(
    world: BeadChangesWorld,
    *,
    timestamp: str = "20260812120000",
    lane: str = "acme",
    **meta: Any,
) -> None:
    make_starter_agent(
        "proj",
        timestamp,
        f"{lane}--mon",
        **{
            "agent_session": lane,
            "agent_session_role": "monitor",
            "bead_id": world.bead_id,
            "monitor_id": "abc123def456",
            "monitor_command": "just check",
            "monitor_label": "just",
            "monitor_state": "running",
            "monitor_settled": False,
            **meta,
        },
    )


def test_a_note_offers_the_interrupt(world: BeadChangesWorld) -> None:
    _monitor(world)

    out, _ = world.run("note", world.bead_id, "Keep the JSON shape.")

    assert out.splitlines()[-1] == OFFER


def test_an_interrupt_names_the_note_it_saved(
    world: BeadChangesWorld, interrupts: list[MonitorInterrupt]
) -> None:
    _monitor(world)

    out, _ = world.run("note", "-i", world.bead_id, "Use the new fixtures.")

    assert out.splitlines()[1:] == [
        "Stopped just check after 8m 14s.",
        "The agent is starting again with your note.",
    ]
    [request] = interrupts
    [event] = [
        event
        for event in world.events(world.person_store)
        if event["event_id"] == request.note_event_id
    ]
    assert "Use the new fixtures." in str(event)
    assert (request.monitor_id, request.bead_id) == ("abc123def456", world.bead_id)
    assert request.origin == "human"
    assert "fixtures" not in str(request)


@pytest.mark.parametrize("flags", [(), ("-i",)], ids=["offered", "asked"])
def test_an_agent_the_persons_clone_has_not_heard_of_is_found(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interrupts: list[MonitorInterrupt],
    flags: tuple[str, ...],
) -> None:
    """Publishing the note brings in who took the bead over a moment ago."""
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    monkeypatch.delenv("SASE_MONITOR_ID", raising=False)
    world.as_agent()
    world.run("update", world.bead_id, "--assignee", "acme")
    _monitor(world)
    world.as_person()

    out, _ = world.run("note", *flags, world.bead_id, "Use the new fixtures.")

    if flags:
        assert "Stopped just check after 8m 14s." in out
    else:
        assert out.splitlines()[-1] == OFFER
    assert len(interrupts) == len(flags)


def test_an_agent_cannot_interrupt(
    world: BeadChangesWorld, interrupts: list[MonitorInterrupt]
) -> None:
    _monitor(world)
    before = len(world.events(world.agent_store))
    world.as_agent("someone-else")

    with pytest.raises(SystemExit) as refused:
        world.run("note", "-i", world.bead_id, "Stop.")

    assert refused.value.code == 1
    assert "only a person" in world.capsys.readouterr().err
    assert interrupts == []
    assert len(world.events(world.agent_store)) == before


def test_an_agent_is_not_offered_the_interrupt(world: BeadChangesWorld) -> None:
    _monitor(world)
    world.as_agent("someone-else")

    out, _ = world.run("note", world.bead_id, "FYI")

    assert OFFER not in out


@pytest.mark.parametrize(
    "monitor",
    [
        {"lane": "helper"},
        {"bead_id": "demo-other"},
        {"monitor_state": "completed", "monitor_settled": True},
        {"monitor_state": "staged", "monitor_stage_held": True},
    ],
    ids=["another-agent", "another-bead", "finished", "held"],
)
def test_only_the_assigned_agents_running_monitor_counts(
    world: BeadChangesWorld,
    interrupts: list[MonitorInterrupt],
    monitor: dict[str, Any],
) -> None:
    _monitor(world, **monitor)

    offered, _ = world.run("note", world.bead_id, "One")
    asked, _ = world.run("note", "-i", world.bead_id, "Two")

    assert "-i" not in offered
    assert (
        "Its agent is not waiting on a monitor here, so there was nothing to stop."
        in asked.splitlines()
    )
    assert interrupts == []


def _assigned(world: BeadChangesWorld) -> Issue:
    return Issue(
        id=world.bead_id,
        title="Worked bead",
        issue_type=IssueType.PLAN,
        assignee="acme",
    )


@pytest.mark.parametrize(
    ("monitor", "command", "age"),
    [
        ({}, "just check", " (8m so far)"),
        (
            {"monitor_command": "just test tests/ace/tui/test_one_long_name.py"},
            "just test tests/ace/tui/test_one_long_name.py",
            " (8m so far)",
        ),
        ({"monitor_state": "staged"}, "just check", ""),
        ({"monitor_state": "completed", "monitor_settled": True}, None, ""),
    ],
    ids=["running", "long-command", "not-started", "finished"],
)
def test_a_dialog_names_the_monitor_it_would_stop(
    world: BeadChangesWorld, monitor: dict[str, Any], command: str | None, age: str
) -> None:
    # Through the module, because this directory pins the clock there.
    started = core_time.local_now() - timedelta(minutes=8, seconds=20)
    _monitor(world, **{"run_started_at": started.isoformat(), **monitor})

    assert interrupt_choice(_assigned(world)) == (
        command
        and InterruptChoice(
            "abc123def456", f"Stop `{command}` now{age}", command, "acme"
        )
    )


@pytest.mark.parametrize(
    ("waits_on", "reply"),
    [
        ("abc123def456", "Stopped just check after 8m 14s."),
        (
            "fedcba654321",
            "Its agent is now waiting on just check, not the monitor you chose, "
            "so nothing was stopped.",
        ),
        (
            None,
            "Its agent is no longer waiting on the monitor you chose, "
            "so nothing was stopped.",
        ),
    ],
    ids=["the-same", "another-one", "none"],
)
def test_only_the_monitor_that_was_chosen_is_stopped(
    world: BeadChangesWorld,
    interrupts: list[MonitorInterrupt],
    waits_on: str | None,
    reply: str,
) -> None:
    if waits_on is not None:
        _monitor(world, monitor_id=waits_on)
    note = BeadNote("note-1", "2026-08-12T12:00:00Z", "bryan", "Stop.")

    result = interrupt_for_note(
        None, _assigned(world), note, expected_monitor_id="abc123def456"
    )

    assert result.lines[0] == reply
    stopped = waits_on == "abc123def456"
    assert [request.monitor_id for request in interrupts] == [waits_on] * stopped
    assert result.ok and result.left_alone is not stopped


def test_a_dialog_offers_an_agent_nothing(world: BeadChangesWorld) -> None:
    _monitor(world)
    world.as_agent("someone-else")

    assert interrupt_choice(_assigned(world)) is None


def test_an_epic_launch_is_left_alone(
    world: BeadChangesWorld, interrupts: list[MonitorInterrupt]
) -> None:
    argv = guarded_exec_argv(["sase", "bead", "work", "plan.md", "--yes-to-all"])
    _monitor(world, monitor_execution_argv=argv, monitor_label="Epic launch · plan")

    offered, _ = world.run("note", world.bead_id, "One")
    asked, _ = world.run("note", "-i", world.bead_id, "Two")

    assert "-i" not in offered
    assert interrupt_choice(_assigned(world)) is None
    assert "Epic launch · plan" in asked and "was not stopped" in asked
    assert interrupts == []


def test_an_unassigned_bead_has_nothing_to_stop(world: BeadChangesWorld) -> None:
    world.run("update", world.bead_id, "--assignee", "")

    out, _ = world.run("note", "-i", world.bead_id, "Hello")

    assert "No agent is assigned" in out


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            InterruptResult("unconfirmed", error="some processes are still running"),
            "Could not confirm that just check stopped: some processes are still "
            "running.",
        ),
        (
            InterruptResult("refused", error="the monitor is gone"),
            "just check was not stopped: the monitor is gone.",
        ),
        (
            InterruptResult("stopped", agent_started=False, error="no workspace"),
            "The agent could not be started again: no workspace",
        ),
    ],
    ids=["unconfirmed", "refused", "not-restarted"],
)
def test_a_failed_interrupt_keeps_the_note_and_exits_nonzero(
    world: BeadChangesWorld,
    monkeypatch: pytest.MonkeyPatch,
    result: InterruptResult,
    expected: str,
) -> None:
    _monitor(world)
    monkeypatch.setattr(
        "sase.monitor.interrupt.interrupt_monitor", lambda *_args: result
    )

    with pytest.raises(SystemExit) as failed:
        world.run("note", "-i", world.bead_id, "Stop.")

    assert failed.value.code == 1
    out = world.capsys.readouterr().out
    assert out.startswith("Noted: ")
    assert expected in out


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (InterruptResult("skipped"), "has not started yet, so it will be skipped"),
        (InterruptResult("finished", agent_started=True), "finished before it could"),
        (InterruptResult("finished", agent_started=False), "if it runs again"),
        (InterruptResult("stopped"), "in a moment"),
    ],
    ids=["skipped", "finished", "finished-for-good", "still-settling"],
)
def test_every_other_outcome_says_what_happens_next(
    world: BeadChangesWorld,
    monkeypatch: pytest.MonkeyPatch,
    result: InterruptResult,
    expected: str,
) -> None:
    _monitor(world)
    monkeypatch.setattr(
        "sase.monitor.interrupt.interrupt_monitor", lambda *_args: result
    )

    out, _ = world.run("note", "-i", world.bead_id, "Stop.")

    assert expected in out


def test_a_broken_lookup_never_costs_the_note(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError("index is gone")

    monkeypatch.setattr("sase.monitor.store.lane_monitor_records", broken)

    out, _ = world.run("note", world.bead_id, "Still saved")

    assert out.startswith("Noted: ")


@pytest.mark.parametrize("other", [["-e", "1"], ["-x", "1"]])
def test_only_a_new_note_interrupts(
    other: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        create_parser().parse_args(["bead", "note", "demo-1", "text", "-i", *other])
    assert "not allowed with" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["-i", "--interrupt"])
def test_the_flag_may_come_before_the_text(flag: str) -> None:
    for argv in (
        ["bead", "note", flag, "demo-1", "Stop.", "Now."],
        ["bead", "note", "demo-1", flag, "Stop.", "Now."],
        ["bead", "note", "demo-1", "Stop.", "Now.", flag],
    ):
        args = create_parser().parse_args(normalize_bead_note_args(argv))
        assert (args.id, args.text, args.interrupt) == (
            "demo-1",
            ["Stop.", "Now."],
            True,
        )


def test_the_command_stops_a_real_monitor(
    world: BeadChangesWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole path: note, request, real stop, one follow-up."""
    waiting = make_interrupt_world(tmp_path, monkeypatch)
    try:
        waiting.start(python_command(stubborn("leader.pid")), bead_id=world.bead_id)
        waiting.wait_file("leader.pid")

        out, _ = world.run("note", "-i", world.bead_id, "Use tests/fixtures/new.")

        lines = out.splitlines()
        assert lines[1].startswith("Stopped just check after ")
        assert lines[2] == "The agent is starting again with your note."
        waiting.wait_settled()
        [spawn] = waiting.spawns()
        assert f"BEAD CHANGED · {world.bead_id}" in spawn["prompt"]
        assert "fixtures/new" not in spawn["prompt"]
    finally:
        kill_leftovers(waiting)
