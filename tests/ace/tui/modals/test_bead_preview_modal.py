"""Behavior tests for the bead preview modal."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Markdown, Static

from sase.ace.testing import wait_for
from sase.ace.tui.modals.bead_preview_modal import BeadPreviewModal
from sase.ace.tui.models.bead_preview import (
    BeadPreview,
    BeadStoreRef,
    BeadStoreToFind,
)
from sase.bead.model import BeadNote, BeadTier, Issue, IssueType, Status
from sase.pager.document import PagerDocument, PagerSection
from sase.pager.link_context import LinkAnchor
from sase.pager.link_scan import PagerOrigin
from sase.pager.targets import LinkResolution, LinkTarget, LinkTargetKind


class _BeadModalTestApp(App[None]):
    def __init__(self, modal: BeadPreviewModal) -> None:
        super().__init__()
        self.modal = modal

    def compose(self) -> ComposeResult:
        yield Static("host")

    def on_mount(self) -> None:
        self.push_screen(self.modal)


# A held load must outlast any stall of a busy host: if it gives up early, the
# preview arrives before the key press the test is about.
_HANDSHAKE_TIMEOUT = 60.0


def _store() -> BeadStoreRef:
    return BeadStoreRef(
        project_key="sase",
        project_label="sase",
        beads_dir=Path("/tmp/beads"),
        primary_workspace=Path("/tmp"),
    )


def _issue(**overrides: object) -> Issue:
    values: dict[str, object] = {
        "id": "sase-1aa",
        "title": "Epic title",
        "status": Status.IN_PROGRESS,
        "issue_type": IssueType.PLAN,
        "tier": BeadTier.EPIC,
        "description": "Epic body",
    }
    values.update(overrides)
    return Issue(**values)  # type: ignore[arg-type]


def _preview(
    *,
    plan_path: str | None = "/tmp/plan.md",
    issue: Issue | None = None,
    ancestors: tuple[Issue | None, ...] = (),
    children: tuple[Issue, ...] = (),
    depends_on: tuple[Issue | None, ...] = (),
    blocks: tuple[Issue, ...] = (),
) -> BeadPreview:
    return BeadPreview(
        issue=issue or _issue(),
        ancestors=ancestors,
        children=children,
        depends_on=depends_on,
        blocks=blocks,
        store=_store(),
        plan_reference="plan.md",
        plan_source="self",
        plan_path=plan_path,
    )


def _phase_issue() -> Issue:
    return _issue(
        id="sase-1aa.1",
        title="Phase one",
        issue_type=IssueType.PHASE,
        tier=None,
        parent_id="sase-1aa",
        size="small",
        description="Phase body",
    )


def _detail_document() -> PagerDocument:
    return PagerDocument(
        sections=(
            PagerSection(
                identity="bead:sase-1aa",
                title="sase-1aa",
                kind="bead",
                body="Epic body",
            ),
        ),
        title="sase-1aa",
        origin=PagerOrigin.BEAD,
    )


async def test_preloaded_preview_skips_loading_and_lists_plan_keys() -> None:
    modal = BeadPreviewModal(_store(), "sase-1aa", preview=_preview())
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert modal._preview is not None
        footer = modal._build_footer()
        assert "y id" in footer
        assert "Y path" in footer
        assert "o edit" in footer
        assert "Z view" in footer
        assert "r retry" not in footer
        assert "Loading" not in str(modal._build_status())


async def test_loading_then_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    preview = _preview()

    def load(_bead_id: str, _store: BeadStoreRef) -> BeadPreview:
        release.wait(timeout=_HANDSHAKE_TIMEOUT)
        return preview

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview",
        load,
    )
    modal = BeadPreviewModal(_store(), "sase-1aa")
    app = _BeadModalTestApp(modal)
    seeds: list[tuple[str, str, dict[str, object]]] = []
    monkeypatch.setattr(
        app,
        "seed_bead_mention_status",
        lambda bead_id, status, **kwargs: seeds.append((bead_id, status, kwargs)),
        raising=False,
    )
    async with app.run_test(size=(100, 30)) as pilot:
        await wait_for(pilot, lambda: "Loading" in str(modal._build_status()))
        assert modal._preview is None
        release.set()
        await wait_for(pilot, lambda: modal._preview is preview)
        assert "Loading" not in str(modal._build_status())
        assert modal._preview.issue.title == "Epic title"
        assert seeds == [
            (
                "sase-1aa",
                "in_progress",
                {
                    "store_key": "/tmp/beads",
                    "fingerprint_token": None,
                    "project_ref": "sase",
                    "context_key": "store:sase",
                },
            )
        ]


async def test_in_card_error_and_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    preview = _preview()

    def load(_bead_id: str, _store: BeadStoreRef) -> BeadPreview:
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyError("sase-1aa")
        return preview

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview",
        load,
    )
    modal = BeadPreviewModal(_store(), "sase-1aa")
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await wait_for(pilot, lambda: modal._error is not None)
        assert "r retry" in modal._build_footer()
        await pilot.press("r")
        await wait_for(pilot, lambda: modal._preview is preview)
        assert modal._error is None
        assert "r retry" not in modal._build_footer()


async def test_y_copies_id_and_plan_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copied: list[tuple[str, str]] = []

    def fake_copy(
        _widget: object,
        payload: str,
        *,
        copied_label: str,
        task_name: str,
    ) -> None:
        del task_name
        copied.append((payload, copied_label))

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.schedule_copy_delivery",
        fake_copy,
    )
    opened: list[str] = []
    viewed: list[str] = []

    modal = BeadPreviewModal(_store(), "sase-1aa", preview=_preview())
    monkeypatch.setattr(
        modal,
        "action_open_in_editor",
        lambda: opened.append(modal._source_action_path() or ""),
    )
    monkeypatch.setattr(
        modal,
        "action_open_in_viewer",
        lambda: viewed.append(modal._source_action_path() or ""),
    )
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()
        assert copied == [("sase-1aa", "bead ID")]
        await pilot.press("o")
        await pilot.press("Z")
        assert opened == ["/tmp/plan.md"]
        assert viewed == ["/tmp/plan.md"]


async def test_y_copy_path_uses_plan_path(monkeypatch: pytest.MonkeyPatch) -> None:
    copied: list[str] = []

    def fake_copy(
        _widget: object,
        payload: str,
        **_kwargs: Any,
    ) -> None:
        copied.append(payload)

    monkeypatch.setattr(
        "sase.ace.tui.modals._source_file_actions.schedule_copy_delivery",
        fake_copy,
    )
    modal = BeadPreviewModal(_store(), "sase-1aa", preview=_preview())
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await pilot.press("Y")
        await wait_for(pilot, lambda: bool(copied))
        assert copied == ["/tmp/plan.md"]


async def test_number_p_backspace_and_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    epic_issue = _issue()
    phase_issue = _phase_issue()
    extra = _issue(
        id="sase-1aa.2",
        title="Phase two",
        issue_type=IssueType.PHASE,
        tier=None,
        parent_id="sase-1aa",
        size="medium",
        description="Second phase",
    )
    epic = _preview(issue=epic_issue, children=(phase_issue, extra))
    phase = _preview(
        issue=phase_issue,
        ancestors=(epic_issue,),
        plan_path=None,
    )
    loaded: list[str] = []

    def load(bead_id: str, _store: BeadStoreRef) -> BeadPreview:
        loaded.append(bead_id)
        if bead_id == phase_issue.id:
            return phase
        return epic

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview",
        load,
    )
    modal = BeadPreviewModal(_store(), "sase-1aa", preview=epic)
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        footer = modal._build_footer()
        assert "1-2 phase" in footer
        assert "⏎ detail" in footer
        assert "p parent" not in footer

        await pilot.press("9")
        await pilot.pause()
        assert modal._bead_id == "sase-1aa"
        assert modal._preview is epic

        await pilot.press("1")
        await wait_for(pilot, lambda: modal._preview is phase)
        assert modal._bead_id == phase_issue.id
        assert "⌫ back" in modal._build_footer()
        assert "p parent" in modal._build_footer()
        assert loaded == [phase_issue.id]

        await pilot.press("p")
        await wait_for(pilot, lambda: modal._bead_id == "sase-1aa")
        await wait_for(pilot, lambda: modal._preview is epic)
        assert loaded == [phase_issue.id, "sase-1aa"]
        assert "⌫ back" in modal._build_footer()

        await pilot.press("backspace")
        await wait_for(pilot, lambda: modal._bead_id == phase_issue.id)
        assert modal._preview is phase
        assert loaded == [phase_issue.id, "sase-1aa"]

        await pilot.press("r")
        await wait_for(
            pilot, lambda: loaded == [phase_issue.id, "sase-1aa", phase_issue.id]
        )
        assert modal._preview is phase


async def test_enter_pushes_pager_and_unresolved_toasts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _detail_document()
    resolution = LinkResolution(
        target=LinkTarget(kind=LinkTargetKind.DOCUMENT, document=document)
    )
    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.bead_detail_link_resolution",
        lambda *_a, **_k: resolution,
    )
    pushed: list[object] = []
    modal = BeadPreviewModal(_store(), "sase-1aa", preview=_preview())
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        original_push = app.push_screen

        def capture(screen: object, *args: object, **kwargs: object) -> object:
            pushed.append(screen)
            return original_push(screen, *args, **kwargs)

        monkeypatch.setattr(app, "push_screen", capture)
        await pilot.press("enter")
        await wait_for(pilot, lambda: bool(pushed))
        screen = pushed[0]
        assert type(screen).__name__ == "PagerScreen"

    notifications: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.bead_detail_link_resolution",
        lambda *_a, **_k: LinkResolution(unresolved_message="bead gone"),
    )
    modal = BeadPreviewModal(_store(), "sase-1aa", preview=_preview())
    app = _BeadModalTestApp(modal)
    monkeypatch.setattr(
        app,
        "notify",
        lambda message, severity="information", **_k: notifications.append(
            (message, severity)
        ),
    )
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await wait_for(pilot, lambda: bool(notifications))
        assert notifications == [("bead gone", "warning")]


async def test_back_discards_delayed_child_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_issue = _issue()
    phase_issue = _phase_issue()
    epic = _preview(issue=epic_issue, children=(phase_issue,))
    release = threading.Event()
    started = threading.Event()

    def load(_bead_id: str, _store: BeadStoreRef) -> BeadPreview:
        started.set()
        release.wait(timeout=_HANDSHAKE_TIMEOUT)
        return _preview(issue=phase_issue, ancestors=(epic_issue,), plan_path=None)

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview", load
    )
    modal = BeadPreviewModal(_store(), epic_issue.id, preview=epic)
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("1")
        assert await asyncio.to_thread(started.wait, _HANDSHAKE_TIMEOUT)
        await pilot.press("backspace")
        assert modal._bead_id == epic_issue.id
        assert modal._preview is epic
        release.set()
        await pilot.pause()
        assert modal._bead_id == epic_issue.id
        assert modal._preview is epic
        assert "Epic body" in modal._description_markdown()


async def test_navigation_discards_pending_detail_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_issue = _issue()
    phase_issue = _phase_issue()
    epic = _preview(issue=epic_issue, children=(phase_issue,))
    phase = _preview(issue=phase_issue, ancestors=(epic_issue,), plan_path=None)
    release = threading.Event()
    started = threading.Event()
    document = _detail_document()
    resolution = LinkResolution(
        target=LinkTarget(kind=LinkTargetKind.DOCUMENT, document=document)
    )

    def delayed_detail(*_args: object, **_kwargs: object) -> LinkResolution:
        started.set()
        release.wait(timeout=_HANDSHAKE_TIMEOUT)
        return resolution

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.bead_detail_link_resolution",
        delayed_detail,
    )
    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview",
        lambda bead_id, _store: phase if bead_id == phase_issue.id else epic,
    )
    modal = BeadPreviewModal(_store(), epic_issue.id, preview=epic)
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("enter")
        assert await asyncio.to_thread(started.wait, _HANDSHAKE_TIMEOUT)
        await pilot.press("1")
        await wait_for(pilot, lambda: modal._preview is phase)
        release.set()
        await pilot.pause()
        assert modal._bead_id == phase_issue.id
        assert not any(
            type(screen).__name__ == "PagerScreen" for screen in app.screen_stack
        )


async def test_close_discards_delayed_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    started = threading.Event()

    def load(_bead_id: str, _store: BeadStoreRef) -> BeadPreview:
        started.set()
        release.wait(timeout=_HANDSHAKE_TIMEOUT)
        return _preview()

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview", load
    )
    modal = BeadPreviewModal(_store(), "sase-1aa")
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        assert await asyncio.to_thread(started.wait, _HANDSHAKE_TIMEOUT)
        await pilot.press("escape")
        release.set()
        await pilot.pause()
        assert not modal.is_attached
        assert modal._preview is None
        assert modal._error is None


async def test_reload_owns_latest_parent_load_after_navigation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_issue = _issue()
    phase_issue = _phase_issue()
    epic = _preview(issue=epic_issue, children=(phase_issue,))
    phase = _preview(issue=phase_issue, ancestors=(epic_issue,), plan_path=None)
    latest_epic = _preview(issue=_issue(title="Latest epic"), children=(phase_issue,))
    parent_started = [threading.Event(), threading.Event()]
    parent_release = [threading.Event(), threading.Event()]
    parent_call = 0

    def load(bead_id: str, _store: BeadStoreRef) -> BeadPreview:
        nonlocal parent_call
        if bead_id == phase_issue.id:
            return phase
        current = parent_call
        parent_call += 1
        parent_started[current].set()
        assert parent_release[current].wait(timeout=_HANDSHAKE_TIMEOUT)
        return epic if current == 0 else latest_epic

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview", load
    )
    modal = BeadPreviewModal(_store(), epic_issue.id, preview=epic)
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("1")
        await wait_for(pilot, lambda: modal._preview is phase)
        await pilot.press("p")
        assert await asyncio.to_thread(parent_started[0].wait, _HANDSHAKE_TIMEOUT)
        await pilot.press("r")
        assert await asyncio.to_thread(parent_started[1].wait, _HANDSHAKE_TIMEOUT)

        parent_release[0].set()
        await pilot.pause()
        assert modal._preview is None
        assert modal._bead_id == epic_issue.id

        parent_release[1].set()
        await wait_for(pilot, lambda: modal._preview is latest_epic)


_WHY = "crew.a is in clan crew, which works on this bead"


def _shown(modal: BeadPreviewModal, widget_id: str) -> str:
    """Return the text a widget of the card really shows now."""
    widget = modal.query_one(widget_id, Static)
    return "\n".join(
        "".join(segment.text for segment in widget.render_line(y))
        for y in range(widget.size.height)
    )


def _noted_issue(*texts: str, **overrides: object) -> Issue:
    return _issue(
        notes=[
            BeadNote(
                id=f"n{number}",
                timestamp="2026-07-01T12:00:00+00:00",
                author="bryan",
                text=text,
            )
            for number, text in enumerate(texts, start=1)
        ],
        **overrides,
    )


def _patch_store_lookup(
    monkeypatch: pytest.MonkeyPatch, beads_dir: Path | None, threads: list[int]
) -> None:
    def find(project: str) -> Path | None:
        assert project == "gh_owner__alpha"
        threads.append(threading.get_ident())
        return beads_dir

    monkeypatch.setattr("sase.bead.store_locator.canonical_beads_dir_for_project", find)
    monkeypatch.setattr(
        "sase.bead.workspace.resolve_primary_workspace_for_project",
        lambda _project: Path("/work/alpha"),
    )


async def test_the_card_finds_its_store_off_the_ui_thread_and_keeps_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads: list[int] = []
    _patch_store_lookup(monkeypatch, Path("/beads/alpha"), threads)
    loads: list[tuple[str, BeadStoreRef]] = []

    def load(bead_id: str, store: BeadStoreRef) -> BeadPreview:
        threads.append(threading.get_ident())
        loads.append((bead_id, store))
        child = _phase_issue()
        issue = child if bead_id == child.id else _issue()
        children = () if issue is child else (child,)
        return replace(_preview(issue=issue, children=children), store=store)

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview", load
    )
    details = Mock(return_value=LinkResolution(unresolved_message="gone"))
    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.bead_detail_link_resolution", details
    )
    modal = BeadPreviewModal(BeadStoreToFind("gh_owner__alpha", "alpha"), "sase-1aa")
    async with _BeadModalTestApp(modal).run_test(size=(100, 30)) as pilot:
        await wait_for(pilot, lambda: modal._preview is not None)
        await pilot.press("1")
        await wait_for(pilot, lambda: len(loads) == 2 and modal._preview is not None)
        await pilot.press("r")
        await wait_for(pilot, lambda: len(loads) == 3 and modal._preview is not None)
        await pilot.press("enter")
        await wait_for(pilot, lambda: details.called)

    found = BeadStoreRef(
        "gh_owner__alpha", "alpha", Path("/beads/alpha"), Path("/work/alpha")
    )
    assert [store for _bead_id, store in loads] == [found] * 3
    # One lookup and three loads.
    assert len(threads) == 4
    assert threading.get_ident() not in threads
    assert details.call_args.kwargs["project_ref"] == "gh_owner__alpha"
    [anchor] = details.call_args.kwargs["context"].anchors
    assert anchor == LinkAnchor(Path("/work/alpha"))


async def test_a_missing_store_and_a_missing_bead_are_named_and_can_be_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_store_lookup(monkeypatch, None, [])
    load = Mock(side_effect=KeyError("sase-1aa"))
    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview", load
    )
    modal = BeadPreviewModal(BeadStoreToFind("gh_owner__alpha", "alpha"), "sase-1aa")
    async with _BeadModalTestApp(modal).run_test(size=(100, 30)) as pilot:
        await wait_for(pilot, lambda: modal._error is not None)
        await pilot.pause()
        assert _shown(modal, "#bead-preview-status").strip() == (
            "SASE cannot find the bead store of alpha on this machine."
        )
        assert not load.called

        _patch_store_lookup(monkeypatch, Path("/beads/alpha"), [])
        await pilot.press("r")
        await wait_for(pilot, lambda: load.called and modal._error is not None)
        assert modal._error == "sase-1aa is not in the bead store of alpha."

        load.side_effect = None
        load.return_value = preview = _preview()
        await pilot.press("r")
        await wait_for(pilot, lambda: modal._preview is preview)


async def test_the_why_line_belongs_to_the_bead_that_was_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_issue, phase_issue = _issue(), _phase_issue()
    epic = _preview(issue=epic_issue, children=(phase_issue,))
    phase = _preview(issue=phase_issue, ancestors=(epic_issue,), plan_path=None)
    release = {epic_issue.id: threading.Event(), phase_issue.id: threading.Event()}

    def load(bead_id: str, _store: BeadStoreRef) -> BeadPreview:
        assert release[bead_id].wait(timeout=_HANDSHAKE_TIMEOUT)
        return epic if bead_id == epic_issue.id else phase

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview", load
    )
    modal = BeadPreviewModal(_store(), epic_issue.id, why=f"[b]{_WHY}")
    async with _BeadModalTestApp(modal).run_test(size=(100, 30)) as pilot:
        # It is there while the card still loads.
        await wait_for(
            pilot, lambda: f"↳ [b]{_WHY}" in _shown(modal, "#bead-preview-title")
        )
        assert modal._preview is None
        release[epic_issue.id].set()
        await wait_for(
            pilot, lambda: "Epic title" in _shown(modal, "#bead-preview-title")
        )
        lines = _shown(modal, "#bead-preview-title").splitlines()
        assert "in progress" in lines[-2]
        assert lines[-1].startswith(f"↳ [b]{_WHY}")

        await pilot.press("1")
        await wait_for(pilot, lambda: _WHY not in _shown(modal, "#bead-preview-title"))
        assert modal._preview is None
        release[phase_issue.id].set()
        await wait_for(
            pilot, lambda: "Phase one" in _shown(modal, "#bead-preview-title")
        )
        assert _WHY not in _shown(modal, "#bead-preview-title")

        await pilot.press("backspace")
        await wait_for(
            pilot, lambda: f"↳ [b]{_WHY}" in _shown(modal, "#bead-preview-title")
        )


async def test_notes_come_last_and_no_empty_line_comes_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    issue = _noted_issue("First line.\n\nSecond.\n\nThird.\n\nFourth line.")
    plain = _phase_issue()
    beads = {
        issue.id: _preview(issue=issue, children=(plain,)),
        plain.id: _preview(issue=plain, plan_path=None),
    }
    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview",
        lambda bead_id, _store: beads[bead_id],
    )
    modal = BeadPreviewModal(_store(), issue.id)
    async with _BeadModalTestApp(modal).run_test(size=(100, 50)) as pilot:
        notes = modal.query_one("#bead-preview-notes", Markdown)
        await wait_for(pilot, lambda: "Fourth line." in notes.source)
        await pilot.pause()
        assert not modal.query_one("#bead-preview-status").display
        scroll = modal.query_one("#bead-preview-scroll")
        assert list(scroll.children)[-1] is notes
        assert notes.region.height > 4

        await pilot.press("1")
        await wait_for(pilot, lambda: modal._preview is beads[plain.id])
        await wait_for(pilot, lambda: notes.source == "")
        await pilot.pause()
        assert notes.region.height == 0


async def test_n_adds_a_note_to_the_bead_shown_and_reads_it_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child = _phase_issue()
    release = threading.Event()
    epics = [
        _preview(issue=_noted_issue("Old."), children=(child,)),
        _preview(issue=_noted_issue("Old.", "New."), children=(child,)),
    ]
    loaded: list[str] = []

    def load(bead_id: str, _store: BeadStoreRef) -> BeadPreview:
        assert release.wait(timeout=_HANDSHAKE_TIMEOUT)
        loaded.append(bead_id)
        if bead_id == child.id:
            return _preview(issue=child, plan_path=None)
        return epics[min(loaded.count(bead_id), 2) - 1]

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview", load
    )
    opened = Mock()
    monkeypatch.setattr("sase.ace.tui.actions.bead_note_flow.open_bead_note", opened)
    after_note = Mock()
    modal = BeadPreviewModal(_store(), "sase-1aa", after_note=after_note)
    app = _BeadModalTestApp(modal)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("n")
        assert not opened.called
        assert "n note" not in modal._build_footer()
        release.set()
        await wait_for(pilot, lambda: modal._preview is epics[0])
        assert "n note" in modal._build_footer()

        await pilot.press("n")
        assert opened.call_args.args == (app, "sase", "sase-1aa")
        saved = opened.call_args.kwargs["after_save"]
        saved()
        # What the person reads stays there until the bead was read again.
        assert modal._preview is epics[0]
        await wait_for(pilot, lambda: modal._preview is epics[1])
        assert after_note.call_count == 1

        # The note was saved after the person went on to another bead.
        await pilot.press("1")
        await wait_for(pilot, lambda: modal._bead_id == child.id and modal._preview)
        saved()
        assert loaded == ["sase-1aa", "sase-1aa", child.id]
        await pilot.press("backspace")
        await wait_for(pilot, lambda: loaded[3:] == ["sase-1aa"])

        await pilot.press("escape")
        saved()
        assert after_note.call_count == 3
        assert len(loaded) == 4
