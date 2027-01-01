"""A swarm member that follows a bead hears what people change on it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.agent.bead_binding import bind_turn_bead
from sase.assigned_bead import (
    TrackedBead,
    resolve_assigned_bead_id,
    resolve_tracked_bead,
)
from sase.bead.changes import bead_event_origin
from sase.bead.changes.followers import AgentDelivery, bead_followers, bead_readers
from sase.bead.changes.gates import refuse_unread_changes
from sase.bead.changes.session import (
    agent_turn_session_env,
    current_change_session,
    start_change_session,
)
from sase.bead.changes.unread import start_finishing, unread_bead_changes
from sase.core.bead_changes_facade import BeadSessionRecord
from sase.finalizers.bead_changes import bead_changes_context
from sase.finalizers.declaration_format import _bead_change_lines
from sase.main.bead_change_reminder import remind_of_bead_changes
from tests.test_bead.bead_changes_test_helpers import (
    AGENT,
    BeadChangesWorld,
    make_bead_changes_world,
)

HELPER = "helper"


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> BeadChangesWorld:
    """A bead with one follower that has started its turn."""
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    world.start_following()
    return world


def _heading(world: BeadChangesWorld, count: str) -> str:
    return f"◈ BEAD CHANGED · {world.bead_id} (the bead you follow) · {count}"


def _reminder(world: BeadChangesWorld) -> str:
    """Return what the follower's next ``sase`` command ends with."""
    world.as_follower()
    world.capsys.readouterr()
    with agent_turn_session_env():
        remind_of_bead_changes(0)
    return world.capsys.readouterr().err


def _record() -> BeadSessionRecord:
    session = current_change_session()
    assert session is not None
    record = session.record()
    assert record is not None
    return record


def _agent_notes(world: BeadChangesWorld, name: str, text: str) -> str:
    world.as_agent(name)
    world.run("note", world.bead_id, text)
    return str(world.note_event(world.agent_store, text)["event_id"])


# --- Who follows ------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "meta", "expected"),
    [
        ({}, {"follows": ["demo-7", "demo-8"]}, TrackedBead("demo-7", "follower")),
        ({}, {"follows": ["demo-7"], "bead_id": "demo-9"}, ("demo-9", "owner")),
        ({"SASE_BEAD_ID": "demo-9"}, {"follows": ["demo-7"]}, ("demo-9", "owner")),
        # A coder turn works for a bead that names no follower or assignee.
        ({}, {"launch_bead_id": "demo-7", "swarm_owner": "demo-7.plan"}, None),
        ({}, {"follows": "demo-7"}, None),
        ({}, {"follows": [7, " "]}, None),
        ({}, {}, None),
    ],
)
def test_an_agent_tracks_its_assigned_bead_or_else_one_it_follows(
    tmp_path: Path,
    env: dict[str, str],
    meta: dict[str, object],
    expected: tuple[str, str] | None,
) -> None:
    (tmp_path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    assert resolve_tracked_bead(env=env, artifacts_dir=tmp_path) == expected
    # Following never makes the bead the agent's own.
    owned = expected[0] if expected and expected[1] == "owner" else None
    assert resolve_assigned_bead_id(env=env, artifacts_dir=tmp_path) == owned


def test_a_coder_turn_of_the_owner_does_not_follow(world: BeadChangesWorld) -> None:
    artifacts = world.as_follower("demo.plan--code")
    meta = {"name": "demo.plan--code", "launch_bead_id": world.bead_id}
    path = artifacts / "agent_meta.json"
    path.write_text(json.dumps(meta), encoding="utf-8")
    assert current_change_session() is None

    path.write_text(json.dumps({**meta, "bead_id": world.bead_id}), encoding="utf-8")
    session = current_change_session()
    assert session is not None and session.is_owner


# --- What a follower hears --------------------------------------------------


@pytest.mark.parametrize("origin", ["human", "bridge"])
def test_a_persons_note_reminds_a_follower_until_it_reads(
    world: BeadChangesWorld, origin: str
) -> None:
    world.as_person()
    with bead_event_origin(origin):  # type: ignore[arg-type]
        world.run("note", world.bead_id, "Order by date.")

    assert _reminder(world).startswith(f"{_heading(world, '1 unread change')}\n")
    assert _reminder(world).count("\n") == 1

    out, _ = world.read()
    assert "Order by date." in out
    assert _reminder(world) == ""
    assert _record().role == "follower"


def test_another_agents_note_does_not_wake_a_follower(world: BeadChangesWorld) -> None:
    note = _agent_notes(world, "other", "My finding.")

    assert _reminder(world) == ""
    assert not refuse_unread_changes("sase final submit")
    session = current_change_session()
    assert session is not None
    assert start_finishing(session, cwd=world.agent_store) == ()
    # Nobody waits for the follower to read it either.
    delivery = bead_readers(world.bead_id).deliveries(world.agent_store, [note])[note]
    assert delivery.agents == ()


def test_a_missing_note_from_an_agent_is_not_fetched_for_a_follower(
    world: BeadChangesWorld,
) -> None:
    world.as_agent("other")
    world.active_store = world.person_store
    world.run("note", world.bead_id, "From another clone.")
    world.as_follower()
    world.monkeypatch.setattr(
        "sase.bead.changes.unread._refresh",
        lambda *_args: pytest.fail("a follower has nothing to fetch"),
    )

    _, err = world.read()

    assert "could not fetch" not in err


def test_a_follower_is_refused_until_it_reads(world: BeadChangesWorld) -> None:
    world.person_notes("Order by date.")
    world.as_follower()

    assert refuse_unread_changes("sase final submit")
    lines = world.capsys.readouterr().err.splitlines()
    assert lines[0].endswith(
        f"Someone changed {world.bead_id} (the bead you follow) and you have not read it."
    )
    assert lines[1] == _heading(world, "1 unread change")

    world.read()
    assert not refuse_unread_changes("sase final submit")


def test_the_final_context_tells_a_follower_what_it_missed(
    world: BeadChangesWorld,
) -> None:
    world.person_notes("Order by date.")
    world.as_follower(run_started_at="2026-01-01T00:00:00+00:00")
    world.monkeypatch.setattr(
        "sase.agent.identity.resolve_observation_window_start",
        lambda: "2026-01-01T00:00:00+00:00",
    )

    section = bead_changes_context()

    assert section is not None and section["role"] == "follower"
    assert _heading(world, "1 unread change") in _bead_change_lines(section)


def test_a_cancel_reaches_a_follower_that_was_kept(world: BeadChangesWorld) -> None:
    world.as_person()
    world.run("close", world.bead_id, "-R", "canceled", "-r", "Not needed")

    notice = _reminder(world)

    assert notice.startswith(f"◈ BEAD CANCELED · {world.bead_id} (the bead you follow)")
    assert "✗ canceled by the user" in notice


def test_a_later_turn_keeps_what_the_session_has_not_read(
    world: BeadChangesWorld,
) -> None:
    session = current_change_session()
    assert session is not None
    start_finishing(session, cwd=world.agent_store)
    world.person_notes("Order by date.")

    artifacts = world.as_follower()
    start_change_session(artifacts_dir=artifacts, workspace_dir=world.agent_store)

    record = _record()
    assert not record.has_cutoff and record.role == "follower"
    assert _heading(world, "1 unread change") in _reminder(world)


# --- Taking the bead over ---------------------------------------------------


def test_a_follower_that_takes_the_bead_over_becomes_its_owner(
    world: BeadChangesWorld,
) -> None:
    own = _agent_notes_as_follower(world, "What I found.")
    other = _agent_notes(world, "other", "Something else.")
    artifacts = world.as_follower()
    assert _reminder(world) == ""

    bind_turn_bead(artifacts, world.bead_id, env={})

    # An owner also reads other agents' notes, but never its own.
    assert _record().role == "owner"
    session = current_change_session()
    assert session is not None
    unread = unread_bead_changes(session, cwd=world.agent_store)
    assert [change.event_id for change in unread] == [other]
    notice = _reminder(world)
    assert notice.startswith(f"◈ BEAD CHANGED · {world.bead_id} · 1 unread change\n")
    owners = bead_followers(world.bead_id).deliveries(world.agent_store, [own, other])
    assert owners[own].agents == ()
    assert owners[other].agents == (AgentDelivery(HELPER, "shown"),)


def _agent_notes_as_follower(world: BeadChangesWorld, text: str) -> str:
    world.as_follower()
    world.run("note", world.bead_id, text)
    return str(world.note_event(world.agent_store, text)["event_id"])


def test_a_takeover_that_was_not_recorded_is_corrected_on_the_next_turn(
    world: BeadChangesWorld,
) -> None:
    artifacts = world.as_follower()

    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError("ledger down")

    with world.monkeypatch.context() as patch:
        patch.setattr("sase.bead.changes.session.update_session_record", broken)
        assert bind_turn_bead(artifacts, world.bead_id, env={}).changed
    assert _record().role == "follower"

    start_change_session(artifacts_dir=artifacts, workspace_dir=world.agent_store)

    assert _record().role == "owner"


def test_the_owner_and_its_followers_are_told_apart(world: BeadChangesWorld) -> None:
    world.start_turn()
    note = _agent_notes(world, "other", "A finding.")
    world.person_notes("Order by date.")
    person = str(world.note_event(world.person_store, "Order by date.")["event_id"])

    found = bead_readers(world.bead_id).deliveries(world.person_store, [note, person])

    owner = AgentDelivery(AGENT, "saved")
    assert found[note].agents == (owner,)
    assert found[person].agents == (
        AgentDelivery(HELPER, "saved", role="follower"),
        owner,
    )
