"""What an agent is told changed on its bead, across two real clones."""

from __future__ import annotations

import io
import logging
import sys
from pathlib import Path

import pytest

from sase.bead.changes import bead_event_origin
from sase.bead.changes.session import current_change_session, session_bead_changes
from sase.bead.sync import push_bead_work_launch, refresh_bead_store
from sase.core.bead_changes_facade import read_change_signal, read_session_record
from sase.main.bead_fast_path import try_handle_bead_fast_path
from tests.test_bead.bead_changes_test_helpers import (
    AGENT,
    BeadChangesWorld,
    make_bead_changes_world,
)

HEADING = "Changed since your last read"


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> BeadChangesWorld:
    return make_bead_changes_world(tmp_path, monkeypatch, capsys)


def _unread_kinds(world: BeadChangesWorld) -> list[str]:
    """Return what the current session still has to read in its own clone."""
    session = current_change_session()
    assert session is not None
    record = session.record()
    assert record is not None and record.baseline is not None
    found = session_bead_changes(session, world.agent_store, record.seen)
    return [change.kind for change in found.changes]


def _signalled_unread(world: BeadChangesWorld) -> list[str]:
    """Compare the two ledger files the way the reminder and the hook do."""
    session = current_change_session()
    assert session is not None
    record = session.record()
    if record is None or record.baseline is None:
        return []
    return [
        change.kind
        for change in read_change_signal(world.bead_id)
        if change.event_id not in record.seen
    ]


def test_a_note_reaches_an_agent_in_another_clone(world: BeadChangesWorld) -> None:
    world.start_turn()
    world.person_notes("Keep the existing JSON shape.")

    world.as_agent()
    assert _signalled_unread(world) == ["note_added"]

    # The agent's clone has never seen the note, so the read fetches it first.
    out, err = world.read()
    assert out.startswith(f"{HEADING}\n  + note from the user   ")
    assert "Keep the existing JSON shape." in out
    assert "could not fetch" not in err
    assert _signalled_unread(world) == []

    out, _ = world.read()
    assert HEADING not in out


def test_the_agent_is_reminded_until_it_reads_the_change(
    world: BeadChangesWorld,
) -> None:
    world.start_turn()
    world.person_notes("Keep the existing JSON shape.")

    full = world.reminder()
    assert full.startswith(f"◈ BEAD CHANGED · {world.bead_id} · 1 unread change\n")
    assert "+ note from the user" in full
    assert "JSON shape" not in full
    short = world.reminder()
    assert short.count("\n") == 1
    assert f"sase bead read {world.bead_id} -r " in short

    world.person_notes("And keep the field order.")
    assert "2 unread changes\n  + note" in world.reminder()

    world.read()
    assert world.reminder() == ""


def test_an_agents_own_writes_are_not_a_reminder(world: BeadChangesWorld) -> None:
    world.start_turn()
    world.run("note", world.bead_id, "Progress so far.")
    world.run("close", world.bead_id, "--note", "All done.")

    assert world.reminder() == ""


def test_a_compact_read_keeps_the_reminder(world: BeadChangesWorld) -> None:
    world.start_turn()
    world.person_notes("Keep the existing JSON shape.")
    world.as_agent()
    world.read("--format", "compact")

    assert "1 unread change" in world.reminder()


def test_a_first_read_with_no_changes_says_nothing(world: BeadChangesWorld) -> None:
    world.person_notes("Written before the agent started.")
    world.as_agent()
    push_bead_work_launch(world.agent_store)
    world.start_turn()

    out, _ = world.read()

    assert "Written before the agent started." in out
    assert HEADING not in out


def test_a_person_reading_the_bead_tracks_nothing(world: BeadChangesWorld) -> None:
    world.person_notes("For the agent.")

    out, _ = world.read()
    payload, err = world.read_json()

    assert HEADING not in out
    assert "changes_since_last_read" not in payload
    assert "since your last read" not in err
    assert not [path for path in world.ledger_files() if "sessions" in path.parts]


def test_an_agents_own_writes_never_become_unread(world: BeadChangesWorld) -> None:
    world.start_turn()
    world.run("note", world.bead_id, "Progress so far.")
    world.run("update", world.bead_id, "--title", "Retitled by the agent")
    world.run(
        "return",
        world.bead_id,
        "--outcome",
        "done",
        "--summary",
        "Did it",
        "--verify",
        "Ran the tests",
        "--no-evidence",
        "Nothing to link",
    )
    world.run("close", world.bead_id, "--note", "All done.")

    assert _unread_kinds(world) == []
    assert _signalled_unread(world) == []
    out, _ = world.read()
    assert HEADING not in out


def test_an_agents_update_skips_the_lane_that_cannot_name_it(
    world: BeadChangesWorld,
) -> None:
    world.as_agent()

    assert try_handle_bead_fast_path(["update", world.bead_id, "--title", "X"]) is None


def test_later_turns_inherit_what_the_session_has_seen(
    world: BeadChangesWorld,
) -> None:
    world.start_turn(f"{AGENT}--plan")
    world.run("note", world.bead_id, "Written by the planning turn.")
    world.person_notes("Landed between two turns.")

    world.start_turn(f"{AGENT}--code")

    assert _signalled_unread(world) == ["note_added"]
    out, _ = world.read()
    assert out.count("note from") == 1
    assert "+ note from the user" in out


def test_an_earlier_turns_write_is_own_even_when_it_was_not_recorded(
    world: BeadChangesWorld,
) -> None:
    world.start_turn(f"{AGENT}--plan")
    with world.monkeypatch.context() as patch:
        patch.setattr(
            "sase.bead.changes.signals.own_event_ids",
            lambda *_args: (_ for _ in ()).throw(OSError("disk full")),
        )
        world.run("note", world.bead_id, "Its record was lost.")

    world.start_turn(f"{AGENT}--code")

    assert _unread_kinds(world) == []


def test_another_agents_note_must_be_read(world: BeadChangesWorld) -> None:
    world.start_turn()
    world.as_agent("reviewer", bead_id="other-1")
    world.run("note", world.bead_id, "Found a problem in your phase.")

    world.as_agent()
    out, _ = world.read()

    assert "+ note from reviewer" in out


def test_host_notes_stay_quiet_and_bridge_notes_do_not(
    world: BeadChangesWorld,
) -> None:
    world.start_turn()
    world.as_person()
    with bead_event_origin("host"):
        world.run("note", world.bead_id, "NO COMMIT (explained): nothing to do.")

    world.as_agent()
    assert _signalled_unread(world) == []

    world.as_person()
    with bead_event_origin("bridge"):
        world.run("note", world.bead_id, "Edited in another app.")

    world.as_agent()
    assert _signalled_unread(world) == ["note_added"]
    assert "+ note from the user" in world.read()[0]


def test_a_finalizer_note_stays_quiet(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace

    from sase.finalizers import commit_expectation_publish

    world.start_turn()
    monkeypatch.setattr(
        "sase.bead.background_store.writable_bead_store_for_machine",
        lambda *_args, **_kwargs: nullcontext(
            SimpleNamespace(
                beads_dir=world.agent_store, context=None, project="test-project"
            )
        ),
    )
    monkeypatch.setattr(
        "sase.bead.background_store.schedule_beads_sidecar_convergence",
        lambda *_args, **_kwargs: None,
    )

    monkeypatch.setattr(
        "sase.bead.sync.commit_commit_expectation_note", lambda *_args, **_kwargs: True
    )

    text = "NO COMMIT (explained): nothing to do."
    commit_expectation_publish._append_bead_note("test-project", world.bead_id, text)

    assert world.note_event(world.agent_store, text)["origin"] == "host"
    assert _unread_kinds(world) == []


def test_a_note_that_lands_while_the_bead_renders_stays_unread(
    world: BeadChangesWorld,
) -> None:
    from sase.bead import _cli_query_show

    world.start_turn()
    real_resolve = _cli_query_show.resolve_show_batch

    def note_lands_first(*args: object, **kwargs: object) -> object:
        world.as_person()
        world.active_store = world.agent_store
        world.monkeypatch.setattr(_cli_query_show, "resolve_show_batch", real_resolve)
        from sase.bead.cli_common import bead_store_mutation

        with bead_store_mutation() as mutation:
            mutation.project.append_note(world.bead_id, "Landed mid-read.")
            mutation.commit("note")
        world.as_agent()
        return real_resolve(*args, **kwargs)  # type: ignore[arg-type]

    world.monkeypatch.setattr(_cli_query_show, "resolve_show_batch", note_lands_first)
    out, _ = world.read()

    assert "Landed mid-read." in out
    assert HEADING not in out
    assert _signalled_unread(world) == ["note_added"]
    assert HEADING in world.read()[0]


def test_a_read_whose_output_failed_clears_nothing(world: BeadChangesWorld) -> None:
    world.start_turn()
    world.person_notes("Must be read.")
    world.as_agent()

    class ClosedPipe(io.StringIO):
        def flush(self) -> None:
            raise BrokenPipeError

    with world.monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", ClosedPipe())
        world.dispatch("read", world.bead_id, "-p", "never", "-r", "Check")

    assert _signalled_unread(world) == ["note_added"]


def test_json_lists_the_changes_it_clears(world: BeadChangesWorld) -> None:
    world.start_turn()
    world.person_notes("Secret plans.")
    world.as_person()
    world.run("update", world.bead_id, "--description", "New scope")
    world.as_agent()

    payload, err = world.read_json()

    changes = payload["changes_since_last_read"]
    assert [change["kind"] for change in changes] == ["note_added", "fields_edited"]
    assert changes[1]["fields"] == ["description"]
    assert f"Changed on {world.bead_id} since your last read:" in err
    assert "+ note from the user" in err
    assert "~ description edited" in err
    assert "Secret plans." not in err

    payload, err = world.read_json()
    assert payload["changes_since_last_read"] == []
    assert "since your last read" not in err


def test_compact_output_does_not_count_as_a_read(world: BeadChangesWorld) -> None:
    world.start_turn()
    world.person_notes("Must be read.")
    world.as_agent()

    world.read("--format", "compact")

    assert _signalled_unread(world) == ["note_added"]


def test_reading_another_bead_clears_nothing(world: BeadChangesWorld) -> None:
    from sase.bead.model import IssueType
    from sase.bead.project import BeadProject

    with BeadProject(world.agent_store, beads_dirname=".") as project:
        other = project.create("Another bead", IssueType.PLAN)
    world.start_turn()
    world.person_notes("Must be read.")
    world.as_agent()

    out, _ = world.run(
        "read", other.id, "--no-links", "-p", "never", "-r", "Other scope"
    )

    assert "Another bead" in out
    assert HEADING not in out
    assert _signalled_unread(world) == ["note_added"]


def test_a_change_that_cannot_be_fetched_is_reported_and_stays_unread(
    world: BeadChangesWorld,
) -> None:
    world.start_turn()
    world.person_notes("Stuck on the other side.")
    world.as_agent()
    (world.tmp_path / "remote.git").rename(world.tmp_path / "gone.git")

    out, err = world.read()

    assert "Stuck on the other side." not in out
    assert f"{world.bead_id} has changes this read could not fetch" in err
    assert "+ note from the user" in err
    assert _signalled_unread(world) == ["note_added"]


@pytest.mark.parametrize("sync", [refresh_bead_store, push_bead_work_launch])
def test_a_sync_publishes_what_it_brings_in(
    world: BeadChangesWorld, sync: object
) -> None:
    world.start_turn()
    with world.monkeypatch.context() as patch:
        # As if the note was written on another machine: this one has no signal.
        patch.setattr(
            "sase.bead.changes.signals.publish_change_signal", lambda *_args: None
        )
        world.person_notes("Written on another machine.")
    world.as_agent()
    assert _signalled_unread(world) == []

    sync(world.agent_store)  # type: ignore[operator]

    assert _signalled_unread(world) == ["note_added"]


def test_a_sync_publishes_nothing_for_a_bead_nobody_follows(
    world: BeadChangesWorld,
) -> None:
    with world.monkeypatch.context() as patch:
        patch.setattr(
            "sase.bead.changes.signals.publish_change_signal", lambda *_args: None
        )
        world.person_notes("Written on another machine.")

    refresh_bead_store(world.agent_store)

    assert world.ledger_files() == []


def test_the_ledger_and_the_logs_hold_no_text(
    world: BeadChangesWorld, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="sase.bead.changes")
    world.start_turn()
    world.person_notes("zanzibar")
    world.as_person()
    world.run("update", world.bead_id, "--description", "zanzibar")
    world.as_agent()
    world.read()

    files = world.ledger_files()
    assert files
    assert not [path for path in files if "zanzibar" in path.read_text("utf-8")]
    assert "zanzibar" not in caplog.text


@pytest.mark.parametrize(
    "broken",
    [
        "sase.core.bead_changes_facade._binding",
        "sase.core.bead_changes_facade._ledger_root",
    ],
)
def test_broken_tracking_never_hurts_the_command(
    world: BeadChangesWorld, broken: str
) -> None:
    def fail(*_args: object) -> object:
        raise OSError("unreadable")

    world.monkeypatch.setattr(broken, fail)

    world.start_turn()
    assert world.run("note", world.bead_id, "From the agent.")[0].startswith("Noted: ")
    assert "From the agent." in world.read()[0]
    world.person_notes("From the person.")
    refresh_bead_store(world.agent_store)


def test_a_damaged_record_starts_over_at_the_next_read(
    world: BeadChangesWorld,
) -> None:
    world.start_turn()
    record_path = next(p for p in world.ledger_files() if "sessions" in p.parts)
    record_path.write_text("{", encoding="utf-8")
    session = current_change_session()
    assert session is not None and session.record() is None

    out, _ = world.read()

    assert HEADING not in out
    world.person_notes("After the damage.")
    world.as_agent()
    assert HEADING in world.read()[0]


def test_starting_again_clears_the_finishing_cutoff(world: BeadChangesWorld) -> None:
    world.start_turn()
    session = current_change_session()
    assert session is not None
    session.update(cutoff_event_ids=[])
    assert read_session_record(session.session_id, world.bead_id).has_cutoff  # type: ignore[union-attr]

    world.start_turn(f"{AGENT}--code")

    record = session.record()
    assert record is not None and not record.has_cutoff


def test_a_run_without_a_bead_or_an_agent_has_no_session(
    world: BeadChangesWorld,
) -> None:
    world.as_person()
    assert current_change_session() is None
    world.monkeypatch.setenv("SASE_AGENT_NAME", AGENT)
    assert current_change_session() is None
