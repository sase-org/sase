"""Stopping an agent's monitor from the Add note dialog."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.bead.changes.interrupt import _InterruptReply
from sase.bead.model import BeadNote, Issue
from tests.ace.tui._artifacts_beads_helpers import snapshot
from tests.ace.tui._artifacts_beads_note_host import add_note
from tests.test_bead.bead_changes_test_helpers import (
    BeadChangesWorld,
    make_bead_changes_world,
)

_STOPPING = "Stopping the monitor its agent is waiting on…"


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> BeadChangesWorld:
    made = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    made.as_person()
    return made


def test_the_note_is_saved_and_reported_before_the_stop(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, BeadNote, str]] = []

    def interrupt(
        _watch: object, issue: Issue, note: BeadNote, *, expected_monitor_id: str
    ) -> _InterruptReply:
        stored = world.events(world.person_store)
        assert note.id in {event["event_id"] for event in stored}
        seen.append((issue.id, note, expected_monitor_id))
        return _InterruptReply(("Stopped just check after 8m 14s.", "Starting again."))

    monkeypatch.setattr("sase.bead.changes.interrupt.interrupt_for_note", interrupt)

    host = add_note(world.person_store, world.bead_id, "Stop.", interrupt="mon-1")

    [(bead_id, note, monitor_id)] = seen
    assert (bead_id, note.text, monitor_id) == (world.bead_id, "Stop.", "mon-1")
    assert host.workers == ["bead-note", "bead-interrupt"]
    assert host.after_save.call_count == 2
    assert host.toasts() == [
        (f"Added note to {world.bead_id}\n{_STOPPING}", "information"),
        ("Stopped just check after 8m 14s.\nStarting again.", "information"),
    ]


def test_a_monitor_left_alone_gets_the_ordinary_reply(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.bead.changes.outlook.PersonChangeWatch.replies",
        lambda _self, bead_ids: [f"The agent on {bead_ids[0]} will see this."],
    )

    # The bead has no monitor at all by the time the note is saved.
    host = add_note(world.person_store, world.bead_id, "Stop.", interrupt="mon-1")

    assert host.toasts()[-1] == (
        "Its agent is no longer waiting on the monitor you chose, "
        "so nothing was stopped.\n"
        f"The agent on {world.bead_id} will see this.",
        "information",
    )


def test_a_stop_that_failed_is_an_error_and_the_note_is_not(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_for_note",
        lambda *_args, **_kwargs: _InterruptReply(
            ("Could not confirm the stop.",), ok=False
        ),
    )

    host = add_note(world.person_store, world.bead_id, "Stop.", interrupt="mon-1")

    assert [severity for _, severity in host.toasts()] == ["information", "error"]
    assert host.toasts()[-1][0] == (
        f"Stop monitor · {world.bead_id} failed: Could not confirm the stop."
    )


def test_a_note_that_is_not_published_yet_is_kept_and_stops_nothing(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def offline(**_kwargs: object) -> None:
        raise OSError("remote is gone")

    monkeypatch.setattr("sase.bead.cli_common._push_committed_bead_store", offline)

    host = add_note(world.person_store, world.bead_id, "Stop.", interrupt="mon-1")

    assert host.workers == ["bead-note"]
    [(message, severity)] = host.toasts()
    assert severity == "warning"
    assert "saved on this machine but not published yet: remote is gone" in message
    assert message.endswith("The monitor was not stopped.")
    assert len(world.events(world.person_store)) == 2


async def test_the_beads_pane_opens_the_flow_for_the_selected_bead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    value = snapshot(tmp_path, project=None)
    monkeypatch.setattr(
        "sase.ace.tui.widgets.artifacts.beads_pane.load_beads_snapshot",
        lambda _project, **_kwargs: value,
    )
    opened = Mock()
    monkeypatch.setattr("sase.ace.tui.actions.bead_note_flow.open_bead_note", opened)
    async with AcePage(initial_tab="patches") as page:
        await page.press(page.artifacts_digit("beads"))
        pane = page.query_one_widget("#artifacts-beads-pane", ArtifactsBeadsPane)
        await page.wait_for(lambda _state: pane.snapshot is value)
        assert pane.select_entry_target(
            ArtifactEntryTarget(pane_id="beads", parts=("alpha", "task", "alpha-open"))
        )
        await page.press("N")
        await page.wait_for(lambda _state: opened.called)

        opened.assert_called_once_with(
            page.app, "alpha", "alpha-open", after_save=pane.request_explicit_refresh
        )
