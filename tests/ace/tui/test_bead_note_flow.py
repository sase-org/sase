"""The Add note flow in the running app, over a tab that has no Beads pane."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from textual.widgets import Checkbox, Label, TextArea

from sase.ace.testing import AcePage
from sase.ace.tui.actions import _bead_note_store as note_store
from sase.ace.tui.actions._bead_note_drafts import BeadNoteDrafts, joined_draft
from sase.ace.tui.actions._bead_note_store import (
    NoteSave,
    NoteSaveQueue,
    find_bead_for_note,
)
from sase.ace.tui.actions.bead_note_flow import open_bead_note
from sase.ace.tui.actions.proc_actions import TrackedProcResult
from sase.ace.tui.modals.bead_note_modal import BeadNoteDraft, BeadNoteModal
from sase.ace.tui.modals.confirm_action_modal import ConfirmActionModal
from sase.ace.tui.models._agent_associated_plan_cache import (
    peek_cached_agent_plan_enrichment,
    store_agent_plan_enrichment_peek,
)
from sase.ace.tui.models._agent_associated_plan_types import (
    AgentPlanEnrichment,
    BeadSummary,
)
from sase.ace.tui.quit_impact import session_overlay_rows
from sase.ace.tui.widgets.prompt_panel._agent_display_header_summary_cache import (
    cache_detail_header_summary,
    should_refresh_detail_header_summary,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_state import DetailHeaderSummary
from sase.bead.changes.interrupt import InterruptChoice
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from tests.ace.tui._artifacts_beads_note_host import add_note
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.test_bead.bead_changes_test_helpers import (
    BeadChangesWorld,
    make_bead_changes_world,
)

_AUTHOR = "sase.bead.attachments.authoring.author_note_attachments"


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> BeadChangesWorld:
    made = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    made.as_person()
    monkeypatch.setattr(
        "sase.bead.workspace.resolve_primary_workspace_for_project",
        lambda _project: made.person_store,
    )
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_choice",
        lambda _issue: InterruptChoice("mon-1", "Stop `just check` now"),
    )
    return made


def _notes(world: BeadChangesWorld) -> list[str]:
    with BeadProject(world.person_store, beads_dirname=BEADS_DIRNAME_ROOT) as store:
        return [note.text for note in store.show(world.bead_id).notes]


class _HeldAuthoring:
    """Attachment authoring that waits, and then fails if it was told to."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, hold: str = "") -> None:
        from sase.bead.attachments.authoring import author_note_attachments

        self.release = Event()
        self.error: Exception | None = None

        def author(text: str, **kwargs: Any) -> Any:
            if hold and text == hold:
                self.release.wait(30)
            if self.error is not None:
                raise self.error
            return author_note_attachments(text, **kwargs)

        monkeypatch.setattr(_AUTHOR, author)


async def _open(
    page: AcePage, bead_id: str, after_save: Callable[[], None] = lambda: None
) -> BeadNoteModal:
    open_bead_note(page.app, "alpha", bead_id, after_save=after_save)
    return await _dialog(page)


async def _dialog(page: AcePage) -> BeadNoteModal:
    await page.expect_modal("BeadNoteModal")
    modal = page.app.screen
    assert isinstance(modal, BeadNoteModal)
    checkbox = modal.query_one("#bead-note-interrupt", Checkbox)
    await page.wait_for(lambda _state: bool(checkbox.display))
    return modal


def _text(modal: BeadNoteModal) -> str:
    return modal.query_one("#bead-note-text", TextArea).text


def _drafts(page: AcePage, bead_id: str) -> tuple[BeadNoteDraft, ...]:
    return page.app._bead_note_state.drafts.of(("alpha", bead_id))


async def test_notes_sent_while_one_saves_are_stored_in_the_order_sent(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _HeldAuthoring(monkeypatch, hold="First")
    after_save = Mock()
    async with AcePage(initial_tab="agents") as page:
        await page.app.query("#artifacts-beads-pane").remove()
        for text in ("First", "Second"):
            await _open(page, world.bead_id, after_save)
            await page.press(*text, "ctrl+s")
            await page.expect_modal(None)
        # Both count for the quit warning, although one has not started.
        assert len(session_overlay_rows(page.app)) == 2
        assert _notes(world) == []

        held.release.set()
        await page.wait_for(lambda _state: after_save.call_count == 2)

    assert _notes(world) == ["First", "Second"]


async def test_a_failed_save_reopens_with_the_text_the_error_and_the_choice(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _HeldAuthoring(monkeypatch)
    held.error = OSError("No space [left]")
    stopped = Mock(
        return_value=SimpleNamespace(lines=("Done.",), ok=True, left_alone=0)
    )
    monkeypatch.setattr("sase.bead.changes.interrupt.interrupt_for_note", stopped)
    async with AcePage(initial_tab="agents") as page:
        first = await _open(page, world.bead_id)
        await page.press("H", "i", "ctrl+r", "ctrl+s")
        await page.wait_for(
            lambda _state: (
                isinstance(page.app.screen, BeadNoteModal)
                and page.app.screen is not first
            )
        )
        again = await _dialog(page)
        assert _text(again) == "Hi"
        error = again.query_one("#bead-note-error", Label)
        assert str(error.content) == "No space [left]"
        await page.wait_for(lambda _state: again.interrupt_requested == "mon-1")

        held.error = None
        await page.press("ctrl+s")
        await page.wait_for(lambda _state: stopped.called)
        assert _drafts(page, world.bead_id) == ()

    assert _notes(world) == ["Hi"]
    assert stopped.call_args.kwargs == {"expected_monitor_id": "mon-1"}


@pytest.mark.parametrize("busy_with", ["dialog", "prompt"])
async def test_a_failed_save_never_interrupts_other_typing(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch, busy_with: str
) -> None:
    held = _HeldAuthoring(monkeypatch, hold="Hi")
    async with AcePage(initial_tab="agents") as page:
        await _open(page, world.bead_id)
        await page.press("H", "i", "ctrl+s")
        await page.expect_modal(None)
        # An unsaved note of the same bead must survive this one coming back.
        await _open(page, world.bead_id)
        await page.press("O", "l", "d", "escape")
        await page.expect_modal(None)

        other = ConfirmActionModal("Other", "Busy?")
        if busy_with == "dialog":
            page.app.push_screen(other)
            await page.expect_modal("ConfirmActionModal")
        else:
            monkeypatch.setattr(page.app, "_prompt_input_active", lambda: True)
        notify = Mock()
        monkeypatch.setattr(page.app, "notify", notify)
        held.error = OSError("No space")
        held.release.set()
        await page.wait_for(lambda _state: notify.called)

        assert f"Open Add note on {world.bead_id}" in notify.call_args.args[0]
        if busy_with == "dialog":
            assert page.app.screen is other
            await page.press("escape")
        await page.expect_modal(None)
        assert _text(await _open(page, world.bead_id)) == "Old\n\nHi"


async def test_escape_keeps_a_draft_of_the_text_and_audience_but_not_the_stop(
    world: BeadChangesWorld,
) -> None:
    after_save = Mock()
    async with AcePage(initial_tab="agents") as page:
        modal = await _open(page, world.bead_id)
        await page.press("H", "i", "ctrl+r", "ctrl+t")
        assert modal.audience_requested == "private"
        assert modal.interrupt_requested == "mon-1"
        await page.press("escape")
        await page.expect_modal(None)

        again = await _open(page, world.bead_id, after_save)
        assert (_text(again), again.audience_requested) == ("Hi", "private")
        assert again.interrupt_requested is None
        await page.press("exclamation_mark", "ctrl+s")
        await page.wait_for(lambda _state: after_save.called)

        assert _text(await _open(page, world.bead_id)) == ""
        await page.press("escape")
        await page.expect_modal(None)
        assert _drafts(page, world.bead_id) == ()

    assert _notes(world) == ["Hi!"]


async def test_refusing_to_publish_returns_to_the_same_note(
    world: BeadChangesWorld,
) -> None:
    async with AcePage(initial_tab="agents") as page:
        await _open(page, world.bead_id)
        await page.press("H", "i", "ctrl+r", "ctrl+t", "ctrl+t", "ctrl+s")
        await page.expect_modal("ConfirmActionModal")
        await page.press("escape")

        again = await _dialog(page)
        assert (_text(again), again.audience_requested) == ("Hi", "public")
        await page.wait_for(lambda _state: again.interrupt_requested == "mon-1")

    assert _notes(world) == []


def test_a_worker_saves_what_was_sent_before_its_own_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []

    def write(save: NoteSave) -> TrackedProcResult[Any]:
        ran.append(save.text)
        return TrackedProcResult(True, save.text)

    monkeypatch.setattr(NoteSave, "_write", write)
    queue = NoteSaveQueue()
    first, second = (
        NoteSave("alpha", "alpha-1", Path(), text, "auto", False, stops_monitor=False)
        for text in ("First", "Second")
    )
    queue.add(first)
    queue.add(second)

    # The first note's worker is late, or was cancelled before it started.
    assert queue.finish(second).message == "Second"
    assert queue.finish(first).message == "First"
    assert ran == ["First", "Second"]


def test_drafts_join_without_widening_the_audience() -> None:
    drafts, bead = BeadNoteDrafts(), ("alpha", "alpha-1")
    twins = [BeadNoteDraft("Same", "public"), BeadNoteDraft("Same", "private")]
    for draft in (*twins, BeadNoteDraft(" \n")):
        drafts.keep(bead, draft)

    assert joined_draft(drafts.of(bead)) == BeadNoteDraft("Same\n\nSame", "private")
    assert drafts.of(("beta", "alpha-1")) == ()
    drafts.drop(bead, twins[:1])
    assert drafts.of(bead) == (twins[1],)
    assert joined_draft(()) == BeadNoteDraft("")


@pytest.mark.parametrize("missing", ["checkout", "store", "bead"])
def test_a_bead_that_cannot_be_found_is_named_without_the_project_key(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for", lambda _key: "Alpha"
    )
    if missing == "checkout":
        monkeypatch.setattr(
            "sase.bead.workspace.resolve_primary_workspace_for_project",
            lambda _project: None,
        )
    elif missing == "store":
        monkeypatch.setattr(
            "sase.bead.cli_common.get_read_view", Mock(side_effect=OSError("gone"))
        )
    with pytest.raises(note_store._BeadNoteUnavailableError) as raised:
        find_bead_for_note("gh_owner__alpha", "alpha-404")

    assert "Alpha" in str(raised.value)
    assert "gh_owner__alpha" not in str(raised.value)


def test_saving_forgets_only_what_was_cached_for_that_bead(
    world: BeadChangesWorld,
) -> None:
    summary = BeadSummary(world.bead_id, *[None] * 4, False, False, None, None)
    enrichment = AgentPlanEnrichment("phase", summary, None, ())
    other = AgentPlanEnrichment(
        "phase", BeadSummary("alpha-2", *[None] * 4, False, False, None, None), None, ()
    )
    agents = {
        name: make_agent(
            cl_name=name, agent_name=name, project_file=f"/p/{project}/{project}.sase"
        )
        for name, project in (("same", "alpha"), ("bead", "alpha"), ("project", "beta"))
    }
    panel = SimpleNamespace()
    for name, agent in agents.items():
        shown = other if name == "bead" else enrichment
        store_agent_plan_enrichment_peek(agent, shown)
        cache_detail_header_summary(
            panel, agent, DetailHeaderSummary(phase_bead=shown.phase_bead)
        )

    host = add_note(world.person_store, world.bead_id, "Hi.", panels=[panel])

    assert host.toasts()[0][1] == "information"
    assert peek_cached_agent_plan_enrichment(agents["same"]) is None
    assert peek_cached_agent_plan_enrichment(agents["bead"]) is other
    assert peek_cached_agent_plan_enrichment(agents["project"]) is enrichment
    stale = [
        name
        for name, agent in agents.items()
        if "plan-bead" in should_refresh_detail_header_summary(panel, agent)
    ]
    assert stale == ["same"]
