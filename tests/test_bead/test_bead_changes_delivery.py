"""``sase bead show`` says how far each change got with the bead's agents."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sase.bead.changes import followers
from sase.bead.changes.session import current_change_session
from sase.bead.changes.unread import start_finishing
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
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    world.person_notes("Written before the agent started.")
    world.as_agent()
    world.read()
    world.start_turn()
    return world


def _show(world: BeadChangesWorld) -> str:
    world.as_person()
    out, _ = world.run("show", world.bead_id, "--no-links", "-p", "never")
    return out


def _note_line(world: BeadChangesWorld, ordinal: int) -> str:
    """Return the heading of one note, from its author on."""
    (line,) = [
        line
        for line in _show(world).splitlines()
        if line.startswith(f"  #{ordinal} · ")
    ]
    return " · ".join(line.split(" · ")[3:])


def _finish(world: BeadChangesWorld) -> None:
    world.as_agent()
    session = current_change_session()
    assert session is not None
    start_finishing(session)


def test_a_note_goes_from_saved_to_shown_to_read(world: BeadChangesWorld) -> None:
    world.person_notes("Keep the JSON shape.")
    assert _note_line(world, 2).endswith(" · Saved")

    assert "BEAD CHANGED" in world.reminder()
    assert _note_line(world, 2).endswith(" · Shown")

    world.as_agent()
    world.read()
    assert _note_line(world, 2).split(" · ")[-1].startswith("Read ")
    # The agent started with this one, so there was nothing to deliver.
    assert " · " not in _note_line(world, 1)


def test_a_note_after_finishing_started_is_too_late(world: BeadChangesWorld) -> None:
    world.person_notes("In time.")
    _finish(world)
    world.person_notes("After that.")

    assert _note_line(world, 2).endswith(" · Saved")
    assert _note_line(world, 3).endswith(" · Too late")


def test_an_edited_note_shows_how_far_the_edit_got(world: BeadChangesWorld) -> None:
    world.person_notes("First wording.")
    world.as_agent()
    world.read()
    world.as_person()
    world.run("note", world.bead_id, "--edit", "2", "Second wording.")

    assert _note_line(world, 2).endswith(" · Saved")


def test_edits_without_a_note_get_their_own_section(world: BeadChangesWorld) -> None:
    assert "CHANGES" not in _show(world)
    world.run("update", world.bead_id, "--description", "New scope.")
    world.as_agent()
    world.read()
    world.as_person()
    world.run("close", world.bead_id, "--resolution", "canceled")

    out = _show(world)

    section = out.split("CHANGES\n")[1].split("\n\n")[0].splitlines()
    assert len(section) == 2
    assert section[0].startswith("  ~ description edited")
    assert " · Read " in section[0]
    assert section[1].startswith("  ✗ canceled by the user")
    assert section[1].endswith(" · Saved")


def test_several_agents_get_a_line_each(world: BeadChangesWorld) -> None:
    world.start_turn("helper")
    world.person_notes("For both of you.")
    world.as_agent()
    world.read()

    lines = _show(world).splitlines()

    heading = next(i for i, line in enumerate(lines) if line.startswith("  #2 · "))
    assert not lines[heading].endswith("Saved")
    assert lines[heading + 1] == "     helper: Saved"
    assert lines[heading + 2].startswith(f"     {AGENT}: Read ")


def _follower_reads(world: BeadChangesWorld, name: str) -> None:
    world.as_follower(name)
    world.read()


def test_followers_are_counted_on_the_notes_own_line(
    world: BeadChangesWorld,
) -> None:
    for name in ("cdx", "cld", "gem"):
        world.start_following(name)
    world.as_follower("gem")
    session = current_change_session()
    assert session is not None
    start_finishing(session)
    world.person_notes("For everyone.")
    world.as_agent()
    world.read()
    _follower_reads(world, "cld")

    lines = _show(world).splitlines()

    heading = next(i for i, line in enumerate(lines) if line.startswith("  #2 · "))
    step, *counts = lines[heading].split(" · ")[-3:]
    assert step.startswith("Read ")
    assert counts == ["Read by 1 of 3 followers", "1 finished before it"]
    assert lines[heading + 1] == "     For everyone."


def test_edits_without_a_note_count_followers_too(world: BeadChangesWorld) -> None:
    world.start_following("cdx")
    world.as_person()
    world.run("update", world.bead_id, "--title", "New title")

    section = _show(world).split("CHANGES\n")[1].split("\n\n")[0].splitlines()

    assert len(section) == 1
    assert section[0].endswith(" · Saved · Read by 0 of 1 follower")


def test_a_retried_follower_counts_once(world: BeadChangesWorld) -> None:
    world.start_following("cdx")
    world.start_following("cdx.r0")
    world.person_notes("For everyone.")
    _follower_reads(world, "cdx.r0")

    assert _note_line(world, 2).endswith(" · Saved · Read by 1 of 1 follower")


def test_a_follower_that_started_with_a_note_is_not_counted(
    world: BeadChangesWorld,
) -> None:
    world.person_notes("Before the follower.")
    # A read brings the note into the agents' clone, so "late" starts with it.
    world.as_agent()
    world.read()
    world.start_following("late")

    assert _note_line(world, 2).split(" · ")[-1].startswith("Read ")
    assert "follower" not in _note_line(world, 2)


def test_only_the_assigned_owner_is_named_next_to_followers(
    world: BeadChangesWorld,
) -> None:
    # An earlier agent of the bead keeps its record.
    world.start_turn("earlier")
    world.as_person()
    world.run("update", world.bead_id, "--status", "in_progress", "--assignee", AGENT)
    world.start_following("cdx")
    world.person_notes("For everyone.")

    assert _note_line(world, 2).endswith(" · Saved · Read by 0 of 1 follower")
    assert "earlier" not in _show(world).partition("NOTES")[2]


def test_an_agents_note_is_not_counted_for_followers(
    world: BeadChangesWorld,
) -> None:
    world.start_following("cdx")
    world.as_agent("other")
    world.run("note", world.bead_id, "My finding.")
    world.person_store = world.agent_store

    assert _note_line(world, 2).endswith(" · Saved")


def test_an_agents_own_note_needs_no_delivery(world: BeadChangesWorld) -> None:
    world.as_agent()
    world.run("note", world.bead_id, "Progress.")
    world.person_store = world.agent_store
    assert " · " not in _note_line(world, 2)

    # Older runs did not record what they wrote; the name still tells.
    for path in world.ledger_files():
        path.unlink()
    world.start_turn()
    world.run("note", world.bead_id, "More progress.")
    records = followers.list_session_records
    world.monkeypatch.setattr(
        followers,
        "list_session_records",
        lambda bead_id: [
            replace(record, written=frozenset()) for record in records(bead_id)
        ],
    )
    assert " · " not in _note_line(world, 3)


def test_without_a_local_agent_only_work_in_progress_shows_saved(
    world: BeadChangesWorld,
) -> None:
    for path in world.ledger_files():
        path.unlink()
    assert " · " not in _note_line(world, 1)

    world.run("update", world.bead_id, "--status", "in_progress")
    assert _note_line(world, 1).endswith(" · Saved")


def test_a_read_does_not_say_how_far_changes_got(world: BeadChangesWorld) -> None:
    world.person_notes("Keep the JSON shape.")
    world.as_agent()

    out, _ = world.read()

    assert "Saved" not in out and "Shown" not in out


def test_an_unreadable_ledger_still_shows_the_bead(world: BeadChangesWorld) -> None:
    def broken(_bead_id: str) -> None:
        raise OSError("ledger unavailable")

    world.monkeypatch.setattr(followers, "list_session_records", broken)

    out = _show(world)

    assert "Written before the agent started." in out
    assert "Saved" not in out
