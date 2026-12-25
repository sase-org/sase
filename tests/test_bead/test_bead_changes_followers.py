"""Integrations learn how far a change got with each agent, as data."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from sase.bead.changes import bead_event_origin, followers
from sase.bead.changes.followers import AgentDelivery, ChangeDelivery, bead_followers
from sase.bead.changes.session import current_change_session
from sase.bead.changes.unread import start_finishing
from sase.bead.cli_common import bead_store_mutation
from sase.bead.model import IssueType
from tests._task_type_section_helpers import (
    SECTION_TASK_TYPE,
    install_section_task_type,
)
from tests.test_bead.bead_changes_test_helpers import (
    AGENT,
    BeadChangesWorld,
    make_bead_changes_world,
)


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> BeadChangesWorld:
    return make_bead_changes_world(tmp_path, monkeypatch, capsys)


def _bridge_note(world: BeadChangesWorld, text: str = "Task updated") -> str:
    """Add a note the way an integration does; return its change ID."""
    world.as_person()
    with bead_event_origin("bridge"), bead_store_mutation() as mutation:
        issue = mutation.project.append_note(world.bead_id, text)
        mutation.commit("add a note")
    return issue.notes[-1].id


def _delivery(world: BeadChangesWorld, change_id: str) -> ChangeDelivery:
    found = bead_followers(world.bead_id).deliveries(world.person_store, [change_id])
    assert list(found) == [change_id]
    return found[change_id]


def test_a_change_goes_from_saved_to_shown_to_read(world: BeadChangesWorld) -> None:
    world.start_turn()
    note = _bridge_note(world)
    assert _delivery(world, note).agents == (AgentDelivery(AGENT, "saved"),)

    assert "BEAD CHANGED" in world.reminder()
    assert _delivery(world, note).agents == (AgentDelivery(AGENT, "shown"),)

    world.as_agent()
    world.read()
    (agent,) = _delivery(world, note).agents
    assert (agent.agent, agent.step) == (AGENT, "read")
    assert agent.read_at is not None and agent.read_at[:2] == "20"


def test_two_agents_of_which_one_has_read_the_change(world: BeadChangesWorld) -> None:
    world.start_turn("helper")
    world.start_turn()
    note = _bridge_note(world)
    world.as_agent()
    world.read()

    helper, worker = _delivery(world, note).agents

    assert helper == AgentDelivery("helper", "saved")
    assert (worker.agent, worker.step) == (AGENT, "read")


def test_a_change_after_finishing_started_is_too_late(world: BeadChangesWorld) -> None:
    world.start_turn()
    in_time = _bridge_note(world, "In time.")
    world.as_agent()
    session = current_change_session()
    assert session is not None
    start_finishing(session)
    late = _bridge_note(world, "After that.")

    found = bead_followers(world.bead_id).deliveries(
        world.person_store, [late, in_time]
    )

    assert {change_id: found[change_id].agents[0].step for change_id in found} == {
        late: "too_late",
        in_time: "saved",
    }


def test_a_change_nobody_has_to_read_says_why(world: BeadChangesWorld) -> None:
    before = _bridge_note(world, "Before any agent.")
    assert _delivery(world, before) == ChangeDelivery(before, saved=True)

    world.as_agent()
    world.read()
    assert _delivery(world, before) == ChangeDelivery(
        before, saved=True, started_with=(AGENT,)
    )

    world.as_person()
    with bead_event_origin("host"):
        world.run("note", world.bead_id, "Bookkeeping.")
    own = world.events(world.person_store)[-1]["event_id"]
    assert _delivery(world, own) == ChangeDelivery(own, saved=True)
    assert _delivery(world, "elsewhere") == ChangeDelivery("elsewhere", saved=False)


def test_a_failed_look_raises(world: BeadChangesWorld) -> None:
    note = _bridge_note(world)
    with pytest.raises(ValueError, match="other-1"):
        bead_followers("other-1").deliveries(world.person_store, [note])

    def broken(_bead_id: str) -> None:
        raise OSError("ledger unavailable")

    world.monkeypatch.setattr(followers, "list_session_records", broken)
    with pytest.raises(OSError, match="ledger unavailable"):
        bead_followers(world.bead_id)


def test_new_text_and_its_note_in_one_commit_remind_once(
    world: BeadChangesWorld,
) -> None:
    install_section_task_type(world.monkeypatch)
    fields = {"bob_task": "Old text", "sase_block": "model: opus"}
    world.as_person()
    with bead_store_mutation() as mutation:
        world.bead_id = mutation.project.create(
            "Bob's task",
            IssueType.TASK,
            size="small",
            task_type=SECTION_TASK_TYPE,
            task_type_fields=fields,
        ).id
        mutation.commit("create a typed bead")
    _git(world.agent_store, "pull")
    world.start_turn()
    commits = _git(world.person_store, "rev-list", "HEAD").count("\n")

    world.as_person()
    with bead_store_mutation() as mutation:
        project = mutation.project
        with bead_event_origin("host"):
            project.update(
                world.bead_id, task_type_fields={**fields, "bob_task": "New text"}
            )
        with bead_event_origin("bridge"):
            note = project.append_note(world.bead_id, "Task updated").notes[-1].id
        mutation.commit("update the task")

    assert _git(world.person_store, "rev-list", "HEAD").count("\n") == commits + 1
    edit, added = world.events(world.person_store)[-2:]
    assert (edit["origin"], added["origin"]) == ("host", "bridge")
    assert added["event_id"] == note

    notice = world.reminder()
    assert "1 unread change\n" in notice
    assert "+ note from the user" in notice
    assert "task type fields" not in notice

    world.as_agent()
    out, _ = world.read()
    assert "New text" in out and "Old text" not in out
    assert _delivery(world, note).agents[0].step == "read"
    assert _delivery(world, edit["event_id"]) == ChangeDelivery(
        edit["event_id"], saved=True
    )
    assert world.reminder() == ""


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout
