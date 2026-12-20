"""Same-subject refreshes preserve a reader's Main deck position."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from rich.text import Text

from sase.ace.testing import wait_for
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.agent_detail import AgentDetail
from sase.ace.tui.widgets.decks.block_rail import BlockRail
from sase.ace.tui.widgets.decks.card_part import context_card
from sase.ace.tui.widgets.decks.main_document import MainDeckDocument
from sase.ace.tui.widgets.decks.model import DeckId, DeckView

from ._deck_view_main_support import (
    MainDetailApp,
    make_document,
    make_reply_card,
    pin_settings,
    settle_view,
)


def _agent(name: str) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/main-deck-refresh.sase",
        status="RUNNING",
        start_time=datetime(2026, 12, 20, 12, 0, 0),
        raw_suffix=name,
    )


async def _detail_and_panel(app: MainDetailApp) -> tuple[AgentDetail, Any]:
    detail = app.query_one("#agent-detail-panel", AgentDetail)
    return detail, detail.deck_area.panel(0)


def _assert_reply_position(
    panel: Any, rail: BlockRail, scroll_y: int, *, digest: str
) -> None:
    reply = panel._main_document.card("reply")
    assert reply is not None
    assert panel.main_view.active_card_id == "reply"
    assert panel.main_view.active_block_id("reply") == "b0"
    assert rail.has_class("-shown")
    assert panel._main_document.digest == digest
    assert panel.main_view._document.card("reply") is not None
    assert int(panel.active_scroll().scroll_y) == scroll_y
    assert not panel.main_view.is_pinned_to_bottom


async def test_same_subject_partial_cannot_blank_or_reset_parked_reply() -> None:
    app = MainDetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        pin_settings(app, blocks=0)
        detail, panel = await _detail_and_panel(app)
        agent = _agent("selected")
        detail._current_agent = agent
        detail.set_deck_preferred_card(0, "reply", DeckId.MAIN)
        subject = detail.metadata_identity
        first = make_document(
            subject,
            make_reply_card(2, lines_per_block=100),
            digest="same-subject-complete",
        )
        detail._deliver_main_document(first)
        rail = panel.query_one(BlockRail)
        scroll = panel.active_scroll()

        await settle_view(pilot, panel, DeckView.PAGE_BLOCKS)
        await wait_for(
            pilot,
            lambda: (
                panel.main_view.active_card_id == "reply"
                and panel.main_view.active_block_id("reply") == "b1"
                and bool(panel.main_view.is_pinned_to_bottom)
                and int(scroll.max_scroll_y) > 5
            ),
        )
        assert panel.cycle_block(-1) is True
        await wait_for(pilot, lambda: panel.main_view.active_block_id("reply") == "b0")
        panel.main_view.release_bottom_pin()
        scroll.scroll_to(y=10, animate=False, immediate=True)
        await wait_for(pilot, lambda: int(scroll.scroll_y) == 10)
        parked_y = int(scroll.scroll_y)
        assert not panel.main_view.is_pinned_to_bottom

        partial = MainDeckDocument(
            cards=(context_card(Text("header-only refresh")),),
            subject=subject,
            partial=True,
            digest="header-only",
        )
        detail._deliver_main_document(partial)
        await pilot.pause()
        await pilot.pause()
        _assert_reply_position(panel, rail, parked_y, digest=first.digest or "")

        detail._deliver_main_document(first)
        await settle_view(pilot, panel, DeckView.PAGE_BLOCKS)
        _assert_reply_position(panel, rail, parked_y, digest=first.digest or "")

        grown = make_document(
            subject,
            make_reply_card(2, lines_per_block=140),
            digest="same-subject-grown-reply",
        )
        detail._deliver_main_document(grown)
        await settle_view(pilot, panel, DeckView.PAGE_BLOCKS)
        assert panel._main_document is grown
        grown_reply = panel._main_document.card("reply")
        assert grown_reply is not None
        assert len(grown_reply.blocks[0].renderables[1].plain.splitlines()) == 140
        _assert_reply_position(panel, rail, parked_y, digest=grown.digest or "")


async def test_different_subject_partial_keeps_first_paint_path() -> None:
    app = MainDetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        pin_settings(app, blocks=0)
        detail, panel = await _detail_and_panel(app)
        current = _agent("old")
        detail._current_agent = current
        detail.set_deck_preferred_card(0, "context", DeckId.MAIN)
        complete = make_document(
            detail.metadata_identity,
            make_reply_card(2, lines_per_block=100),
            digest="old-complete",
        )
        detail._deliver_main_document(complete)
        await wait_for(pilot, lambda: panel.main_view.active_card_id == "context")

        next_subject = ("agent", "next", None)
        partial = MainDeckDocument(
            cards=(context_card(Text("new subject first paint")),),
            subject=next_subject,
            partial=True,
            digest="new-subject-partial",
        )
        detail._deliver_main_document(partial)
        await wait_for(pilot, lambda: panel.main_view.active_card_id == "context")

        assert detail._main_deck_document is partial
        assert panel._main_document is partial
        assert panel.main_view.active_card_id == "context"
