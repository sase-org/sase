"""The Beads pane says how far each change to a bead got with its agents."""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sase.ace.tui.actions.artifacts_beads import ArtifactsBeadsActionsMixin
from sase.ace.tui.widgets.artifacts import beads_delivery
from sase.ace.tui.widgets.artifacts.beads_delivery import BeadDeliveryLoader
from sase.ace.tui.widgets.artifacts.beads_detail import bead_body_markdown
from sase.ace.tui.widgets.artifacts.beads_list import BeadRow
from sase.bead.changes.delivery import BeadDelivery, DeliverySteps
from sase.bead.model import BeadNote, Issue, IssueType, Status
from sase.core.bead_changes_facade import BeadChange
from tests.test_bead.bead_changes_test_helpers import make_bead_changes_world


def _change(event_id: str, kind: str, *fields: str) -> BeadChange:
    return BeadChange(event_id, kind, "human", "", "2026-07-06T12:00:00Z", fields)


def _row(bead_id: str = "alpha-1") -> BeadRow:
    issue = Issue(
        id=bead_id,
        title="Worked bead",
        issue_type=IssueType.TASK,
        status=Status.IN_PROGRESS,
        notes=[BeadNote("note-1", "2026-07-06T12:00:00Z", "bryan", "Keep it.")],
    )
    return BeadRow("task", f"task:{bead_id}", "alpha", issue)


READ = BeadDelivery(
    ((_change("note-1", "note_added"), DeliverySteps(("Read 18:26",))),)
)


def test_the_body_shows_steps_on_notes_and_other_changes() -> None:
    body = bead_body_markdown(
        _row().issue,
        delivery=BeadDelivery(
            (
                *READ.changes,
                (
                    _change("edit-1", "fields_edited", "description"),
                    DeliverySteps(("a: Shown", "b: Too late"), named=True),
                ),
            )
        ),
    ).splitlines()

    heading = next(i for i, line in enumerate(body) if line.startswith("### #1"))
    assert body[heading].endswith("bryan")
    assert body[heading + 2] == "*Read 18:26*"
    start = body.index("## Changes")
    assert body[start + 2].startswith(r"- \~ description edited")
    assert body[start + 3 : start + 5] == ["    - a: Shown", "    - b: Too late"]


def test_several_agents_are_listed_below_the_note() -> None:
    steps = DeliverySteps(("a: Read 18:26", "b: Saved"), named=True)
    body = bead_body_markdown(
        _row().issue,
        delivery=BeadDelivery(((_change("note-1", "note_added"), steps),)),
    )

    assert "bryan\n\n- a: Read 18:26\n- b: Saved\n\nKeep it." in body


def test_the_body_is_unchanged_without_delivery() -> None:
    issue = _row().issue
    assert bead_body_markdown(issue, delivery=BeadDelivery()) == bead_body_markdown(
        issue
    )


class _Pane(SimpleNamespace):
    """The part of the pane the loader uses."""

    def __init__(self, row: BeadRow) -> None:
        super().__init__(artifacts_active=True, is_mounted=True, row=row)
        self.show_detail_body = Mock()

    def selected_row(self) -> BeadRow:
        return self.row

    async def settle(self) -> None:
        await asyncio.gather(*self._beads_delivery_tasks)


async def test_loading_leaves_the_event_loop_and_repaints_only_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane = _Pane(_row())
    threads: list[int] = []

    def load(*_args: Any) -> BeadDelivery:
        threads.append(get_ident())
        return READ

    monkeypatch.setattr(beads_delivery, "_load", load)
    loader = BeadDeliveryLoader(pane)  # type: ignore[arg-type]

    loader.refresh()
    assert loader.known(pane.row) is None
    await pane.settle()
    assert loader.known(pane.row) == READ
    pane.show_detail_body.assert_called_once_with(pane.row)

    loader.refresh()
    await pane.settle()
    pane.show_detail_body.assert_called_once()
    assert len(threads) == 2 and get_ident() not in threads


async def test_a_moved_selection_is_loaded_next_and_never_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = _row("alpha-1"), _row("alpha-2")
    pane = _Pane(first)
    entered, release = asyncio.Event(), Event()
    loop = asyncio.get_running_loop()
    loaded: list[str] = []

    def load(_project: str, issue: Issue) -> BeadDelivery:
        loaded.append(issue.id)
        if issue.id == "alpha-1":
            loop.call_soon_threadsafe(entered.set)
            release.wait(10)
        return READ

    monkeypatch.setattr(beads_delivery, "_load", load)
    loader = BeadDeliveryLoader(pane)  # type: ignore[arg-type]
    loader.refresh()
    await entered.wait()
    pane.row = second
    loader.refresh()
    loader.refresh()
    assert len(pane._beads_delivery_tasks) == 1
    release.set()
    await pane.settle()

    assert loaded == ["alpha-1", "alpha-2"]
    pane.show_detail_body.assert_called_once_with(second)


def test_an_inactive_pane_loads_nothing() -> None:
    pane = _Pane(_row())
    pane.artifacts_active = False

    BeadDeliveryLoader(pane).refresh()  # type: ignore[arg-type]

    assert not hasattr(pane, "_beads_delivery_tasks")


def test_the_added_note_message_says_what_happens_next(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    world.as_person()
    monkeypatch.setattr(
        "sase.bead.changes.outlook._bead_agent_outlooks",
        lambda issues: {issue.id: _working() for issue in issues},
    )
    issue = Issue(id=world.bead_id, title="Worked bead", issue_type=IssueType.PLAN)
    row = BeadRow("epic", f"epic:{issue.id}", "alpha", issue)
    pane = SimpleNamespace(
        snapshot=SimpleNamespace(workspace_dirs={"alpha": str(world.person_store)}),
        request_explicit_refresh=Mock(),
    )
    host = SimpleNamespace(_submit_session_worker=Mock(), notify=Mock())
    host._submit_beads_task = ArtifactsBeadsActionsMixin._submit_beads_task.__get__(
        host
    )

    ArtifactsBeadsActionsMixin._submit_bead_mutation(
        host,  # type: ignore[arg-type]
        pane,  # type: ignore[arg-type]
        row,
        operation="note",
        display_name="Add note",
        success_message=f"Added note to {issue.id}",
        mutation=lambda project: project.append_note(issue.id, "Hi.", author="me"),
        commit_operation="note",
    )
    submit = host._submit_session_worker.call_args
    host.notify.assert_not_called()
    result = submit.args[1]()

    submit.kwargs["on_complete"](result)
    host.notify.assert_called_once_with(
        f"Added note to {issue.id}\n"
        "Its agent will see this after its next sase command.",
        severity="information",
        markup=False,
    )

    submit.kwargs["on_complete"](SimpleNamespace(success=False, message="no space"))
    assert host.notify.call_args.args == ("Add note failed: no space",)
    assert host.notify.call_args.kwargs["severity"] == "error"


def _working() -> tuple[Any, ...]:
    from sase.bead.changes.outlook import _AgentOutlook

    return (_AgentOutlook("working", "worker"),)
