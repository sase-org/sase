"""Pilot Reply bottom-landing tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll

from sase.ace.testing import wait_for
from sase.ace.tui.agent_decks_settings import AgentDecksSettings
from sase.ace.tui.widgets.agent_detail import AgentDetail
from sase.ace.tui.widgets.decks.card_block import BlockMeta, CardBlock
from sase.ace.tui.widgets.decks.card_part import CardPart, context_card, reply_card
from sase.ace.tui.widgets.decks.main_document import MainDeckDocument
from sase.ace.tui.widgets.decks.model import DeckId, RenderMode, card_lands_at_bottom

_ROOT = Path(__file__).resolve().parents[5]


class _DetailApp(App[None]):
    CSS_PATH = _ROOT / "src/sase/ace/tui/styles.tcss"

    def compose(self) -> ComposeResult:
        yield AgentDetail(id="agent-detail-panel")


def _meta(label: str) -> BlockMeta:
    return BlockMeta(
        number="0",
        label=label,
        glyph="",
        accent="#AF87FF",
        status_bucket="Done",
        kind="agent",
    )


def _block(block_id: str, *lines: str) -> CardBlock:
    from sase.ace.tui.widgets.prompt_panel._agent_display_content import (
        render_phase_divider,
    )

    header = render_phase_divider(
        f"AGENT ({block_id})",
        None,
        accent="#AF87FF",
        block_id=block_id,
    )
    return CardBlock(
        block_id,
        f"block {block_id}",
        header,
        Text("\n".join(lines)),
        meta=_meta(block_id),
    )


def _reply_card(block_count: int, *, lines_per_block: int = 10) -> CardPart:
    blocks = [
        _block(
            f"b{i}",
            *(f"block-{i}-line-{j}" for j in range(lines_per_block)),
        )
        for i in range(block_count)
    ]
    return reply_card(Text("TRACEBACK-draw"), *blocks)


def _long_text(prefix: str, count: int) -> Text:
    return Text("\n".join(f"{prefix}-{i}" for i in range(count)))


def _document(
    subject: object,
    reply: CardPart,
    *,
    digest: str,
    partial: bool = False,
    context_lines: int = 1,
) -> MainDeckDocument:
    return MainDeckDocument(
        cards=(
            context_card(Text("\n".join(f"context-{i}" for i in range(context_lines)))),
            reply,
        ),
        subject=subject,
        partial=partial,
        digest=digest,
    )


def _long_document(
    subject: object,
    *,
    digest: str,
    partial: bool = False,
    context_lines: int = 120,
    reply_lines: int = 120,
) -> MainDeckDocument:
    return MainDeckDocument(
        cards=(
            context_card(_long_text("context", context_lines)),
            reply_card(_long_text("reply", reply_lines)),
        ),
        subject=subject,
        partial=partial,
        digest=digest,
    )


def _pin(app: Any, *, deck: float = 0, blocks: float = 0) -> None:
    app._agent_decks_settings = AgentDecksSettings(
        spread_max_screens=deck, block_spread_max_screens=blocks
    )


async def _panel(app: _DetailApp) -> Any:
    detail = app.query_one("#agent-detail-panel", AgentDetail)
    return detail.deck_area.panel(0)


async def _detail(app: _DetailApp) -> AgentDetail:
    return app.query_one("#agent-detail-panel", AgentDetail)


def _scroll(panel: Any) -> VerticalScroll:
    return panel.query_one(
        f"#agent-deck-panel-{panel.panel_index}-main-scroll",
        VerticalScroll,
    )


def _bottom(panel: Any) -> int:
    view = panel.main_view
    return int(view.bottom_scroll_target(_scroll(panel)))


async def _wait_bottom(pilot: Any, panel: Any) -> None:
    await wait_for(pilot, lambda: bool(panel.main_view.is_pinned_to_bottom) is True)
    await wait_for(pilot, lambda: int(_scroll(panel).scroll_y) == _bottom(panel))


async def _wait_bottom_scrollable(pilot: Any, panel: Any) -> None:
    await wait_for(pilot, lambda: _bottom(panel) > 5)
    await _wait_bottom(pilot, panel)


def test_predicate_only_main_reply_lands_at_bottom() -> None:
    assert card_lands_at_bottom(DeckId.MAIN, "reply") is True
    assert card_lands_at_bottom(DeckId.MAIN, "context") is False
    assert card_lands_at_bottom(DeckId.MAIN, "summary") is False
    assert card_lands_at_bottom(DeckId.MAIN, None) is False
    assert card_lands_at_bottom(DeckId.FILES, "reply") is False
    assert card_lands_at_bottom(DeckId.TOOLS, "reply") is False
    assert card_lands_at_bottom(DeckId.FINAL, "reply") is False
    assert card_lands_at_bottom(DeckId.RECORD, "reply") is False


async def test_ctrl_j_paged_no_blocks_lands_at_bottom() -> None:
    app = _DetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        _pin(app)
        detail = await _detail(app)
        panel = await _panel(app)
        panel.show_main_document(_long_document("s1", digest="d1"), "context")
        await pilot.pause()
        await pilot.pause()
        assert panel.main_view.active_card_id == "context"
        assert int(_scroll(panel).scroll_y) == 0
        assert bool(panel.main_view.is_pinned_to_bottom) is False
        assert detail.cycle_focused_deck_card(1) == "reply"
        await _wait_bottom_scrollable(pilot, panel)
        assert panel.main_view.active_card_id == "reply"
        assert detail.cycle_focused_deck_card(-1) == "context"
        await wait_for(pilot, lambda: int(_scroll(panel).scroll_y) == 0)
        assert panel.main_view.active_card_id == "context"
        assert bool(panel.main_view.is_pinned_to_bottom) is False


async def test_ready_deck_fallback_lands_at_bottom() -> None:
    app = _DetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        _pin(app)
        detail = await _detail(app)
        panel = await _panel(app)
        panel.show_main_document(_long_document("s1", digest="d1"), "context")
        await pilot.pause()
        await pilot.pause()
        assert panel.main_view.active_card_id == "context"
        with patch.object(panel, "cycle_card", return_value=None):
            assert detail.cycle_focused_deck_card(1) == "reply"
        await _wait_bottom_scrollable(pilot, panel)
        assert panel.main_view.active_card_id == "reply"


async def test_new_subject_sticky_reply_lands_at_bottom() -> None:
    app = _DetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        _pin(app)
        panel = await _panel(app)
        panel.show_main_document(_long_document("sA", digest="dA"), "reply")
        await _wait_bottom_scrollable(pilot, panel)
        # Park the reader away from the bottom to simulate a parked reader.
        _scroll(panel).scroll_to(y=5, animate=False, immediate=True)
        await pilot.pause()
        await pilot.pause()
        assert int(_scroll(panel).scroll_y) == 5
        try:
            panel.main_view.release_bottom_pin()
        except Exception:
            pass
        await pilot.pause()
        assert bool(panel.main_view.is_pinned_to_bottom) is False
        panel.show_main_document(_long_document("sB", digest="dB"), "reply")
        await _wait_bottom_scrollable(pilot, panel)
        assert panel.main_view.active_card_id == "reply"


async def test_partial_then_complete_arms_only_on_complete() -> None:
    app = _DetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        _pin(app)
        panel = await _panel(app)
        panel.show_main_document(_long_document("sA", digest="dA"), "reply")
        await _wait_bottom_scrollable(pilot, panel)
        panel.show_main_document(
            _long_document("sB", digest="dB-partial", partial=True), "reply"
        )
        await pilot.pause()
        await pilot.pause()
        assert bool(panel.main_view.is_pinned_to_bottom) is False
        panel.show_main_document(_long_document("sB", digest="dB"), "reply")
        await _wait_bottom_scrollable(pilot, panel)
        assert panel.main_view.active_card_id == "reply"


async def test_block_paged_new_subject_lands_at_bottom() -> None:
    app = _DetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        _pin(app, blocks=0)
        panel = await _panel(app)
        panel.show_main_document(
            _document("s1", _reply_card(3, lines_per_block=40), digest="bp-1"),
            "reply",
        )
        await pilot.pause()
        await pilot.pause()
        view = panel.main_view
        assert panel.block_mode_for_active_card() is RenderMode.PAGED
        assert view.active_block_id("reply") == "b2"
        await _wait_bottom_scrollable(pilot, panel)
        # Under keep_top, stepping to an older page top-aligns it.
        assert panel.cycle_block(-1) is True
        assert view.active_block_id("reply") == "b1"
        await wait_for(pilot, lambda: int(_scroll(panel).scroll_y) == 0)


async def test_streaming_new_block_follows_to_newest_page() -> None:
    app = _DetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        _pin(app, blocks=0)
        panel = await _panel(app)
        panel.show_main_document(
            _document("s1", _reply_card(3, lines_per_block=40), digest="bp-follow-1"),
            "reply",
        )
        await _wait_bottom_scrollable(pilot, panel)
        assert panel.main_view.active_block_id("reply") == "b2"
        panel.show_main_document(
            _document("s1", _reply_card(4, lines_per_block=40), digest="bp-follow-2"),
            "reply",
        )
        await pilot.pause()
        await pilot.pause()
        view = panel.main_view
        assert view.active_block_id("reply") == "b3"
        await _wait_bottom_scrollable(pilot, panel)


async def test_block_spread_lone_reply_lands_at_real_bottom() -> None:
    app = _DetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        _pin(app, deck=0, blocks=1000)
        panel = await _panel(app)
        panel.show_main_document(
            _document(
                "s1",
                _reply_card(3, lines_per_block=30),
                digest="bsp-bottom-1",
                context_lines=12,
            ),
            "reply",
        )
        await wait_for(
            pilot, lambda: panel.block_mode_for_active_card() is RenderMode.SPREAD
        )
        view = panel.main_view
        assert view.active_block_id("reply") == "b2"
        card = panel._main_document.card("reply")
        assert card is not None
        clamp = view.spread_landing_target(card)
        bottom = _bottom(panel)
        assert clamp is not None and bottom > clamp
        await _wait_bottom_scrollable(pilot, panel)


async def test_new_subject_transition_spread_to_paged() -> None:
    app = _DetailApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        _pin(app, deck=1000, blocks=1000)
        panel = await _panel(app)
        panel.show_main_document(
            _document("s-spread", _reply_card(2), digest="trans-spread"), "reply"
        )
        await wait_for(pilot, lambda: panel.main_view.render_mode is RenderMode.SPREAD)
        await pilot.pause()
        _pin(app, deck=0, blocks=0)
        panel.show_main_document(
            _document(
                "s-paged", _reply_card(3, lines_per_block=40), digest="trans-paged"
            ),
            "reply",
        )
        await wait_for(pilot, lambda: panel.main_view.render_mode is RenderMode.PAGED)
        await _wait_bottom_scrollable(pilot, panel)
        assert panel.main_view.active_card_id == "reply"
        panel.show_main_document(
            _long_document("s-context", digest="trans-context"), "context"
        )
        await pilot.pause()
        await pilot.pause()
        assert panel.main_view.active_card_id == "context"
        assert bool(panel.main_view.is_pinned_to_bottom) is False
