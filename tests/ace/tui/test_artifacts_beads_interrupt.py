"""Stopping an agent's monitor from the Add note dialog."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.actions.artifacts_beads import ArtifactsBeadsActionsMixin
from sase.ace.tui.modals.bead_note_modal import BeadNoteModal
from sase.ace.tui.widgets.artifacts.beads_list import BeadRow
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.bead.changes.interrupt import _InterruptReply
from sase.bead.model import BeadNote, Issue, IssueType
from tests.ace.tui._artifacts_beads_helpers import snapshot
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


class _Host(ArtifactsBeadsActionsMixin):
    """The mixin with workers that run at once."""

    def __init__(self) -> None:
        self.notify = Mock()
        self.workers: list[str] = []

    def _submit_session_worker(
        self,
        proc_type: str,
        body: Callable[[], Any],
        *,
        on_complete: Callable[[Any], None],
        **_kwargs: Any,
    ) -> None:
        self.workers.append(proc_type)
        on_complete(body())

    def toasts(self) -> list[tuple[str, str]]:
        return [
            (call.args[0], call.kwargs["severity"])
            for call in self.notify.call_args_list
        ]


def _add_interrupting_note(world: BeadChangesWorld) -> _Host:
    # The pane's own copy of the bead is older than the note and its assignee.
    stale = Issue(id=world.bead_id, title="Worked bead", issue_type=IssueType.PLAN)
    host = _Host()
    host._submit_bead_mutation(
        SimpleNamespace(  # type: ignore[arg-type]
            snapshot=SimpleNamespace(workspace_dirs={"alpha": str(world.person_store)}),
            request_explicit_refresh=Mock(),
        ),
        BeadRow("epic", f"epic:{stale.id}", "alpha", stale),
        operation="note",
        display_name="Add note",
        success_message="Added.",
        mutation=lambda project: project.append_note(stale.id, "Stop.", author="me"),
        commit_operation="note",
        interrupt=True,
    )
    return host


def test_the_note_is_saved_and_reported_before_the_stop(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, BeadNote]] = []

    def interrupt(issue: Issue, note: BeadNote) -> _InterruptReply:
        stored = world.events(world.person_store)
        assert note.id in {event["event_id"] for event in stored}
        seen.append((issue.id, note))
        return _InterruptReply(("Stopped just check after 8m 14s.", "Starting again."))

    monkeypatch.setattr("sase.bead.changes.interrupt.interrupt_for_note", interrupt)

    host = _add_interrupting_note(world)

    [(bead_id, note)] = seen
    assert (bead_id, note.text) == (world.bead_id, "Stop.")
    assert host.workers == ["bead-note", "bead-interrupt"]
    assert host.toasts() == [
        (f"Added.\n{_STOPPING}", "information"),
        ("Stopped just check after 8m 14s.\nStarting again.", "information"),
    ]


def test_a_monitor_left_alone_gets_the_ordinary_reply(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_for_note",
        lambda *_args: _InterruptReply(("Nothing to stop.",), left_alone=True),
    )
    monkeypatch.setattr(
        "sase.bead.changes.outlook.PersonChangeWatch.replies",
        lambda _self, issues: [f"The agent on {issues[0].id} will see this."],
    )

    host = _add_interrupting_note(world)

    assert host.toasts()[-1] == (
        f"Nothing to stop.\nThe agent on {world.bead_id} will see this.",
        "information",
    )


def test_a_stop_that_failed_is_an_error_and_the_note_is_not(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_for_note",
        lambda *_args: _InterruptReply(("Could not confirm the stop.",), ok=False),
    )

    host = _add_interrupting_note(world)

    assert [severity for _, severity in host.toasts()] == ["information", "error"]
    assert host.toasts()[-1][0] == (
        f"Stop monitor · {world.bead_id} failed: Could not confirm the stop."
    )


async def test_the_dialogs_keys_work_in_the_running_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    value = snapshot(tmp_path, project=None)
    monkeypatch.setattr(
        "sase.ace.tui.widgets.artifacts.beads_pane.load_beads_snapshot",
        lambda _project, **_kwargs: value,
    )
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_choice",
        lambda issue: f"Stop `just check` on {issue.id} now",
    )
    submitted = Mock()
    async with AcePage(initial_tab="patches") as page:
        monkeypatch.setattr(page.app, "_submit_bead_mutation", submitted)
        await page.press(page.artifacts_digit("beads"))
        pane = page.query_one_widget("#artifacts-beads-pane", ArtifactsBeadsPane)
        await page.wait_for(lambda _state: pane.snapshot is value)
        assert pane.select_entry_target(
            ArtifactEntryTarget(pane_id="beads", parts=("alpha", "task", "alpha-open"))
        )
        row = pane.selected_row()
        assert row is not None

        await page.press("N")
        await page.expect_modal("BeadNoteModal")
        modal = page.app.screen
        assert isinstance(modal, BeadNoteModal)
        await page.wait_for(
            lambda _state: bool(modal.query_one("#bead-note-interrupt").display)
        )
        await page.press("H", "i", "ctrl+r", "ctrl+t")
        assert modal.interrupt_requested
        assert modal.audience_requested == "private"

        await page.press("ctrl+s")
        await page.wait_for(lambda _state: submitted.called)

    assert submitted.call_args.args[1] is row
    assert submitted.call_args.kwargs["interrupt"] is True
