"""Responsive Statistics header chrome around the view-picker trigger."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from textual.widgets import Static

from sase.ace.testing import AcePage
from sase.ace.tui.modals.statistics_pane_data import StatisticsView
from sase.stats.ranges import StatsRange

from tests.ace.tui._statistics_pane_helpers import (
    open_statistics as _open_statistics,
    patch_center as _patch_center,
    wait_statistics_settled as _wait_statistics_settled,
)


async def test_responsive_header_hides_arrows_then_brand_and_protects_view_and_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)
        pane._set_view("plans_questions")
        await _wait_statistics_settled(page, pane)

        brand = pane.query_one("#statistics-brand", Static)
        trigger = pane.query_one("#statistics-view-trigger", Static)
        prev_arrow = pane.query_one("#statistics-view-prev", Static)
        count = pane.query_one("#statistics-view-count", Static)
        next_arrow = pane.query_one("#statistics-view-next", Static)
        status = pane.query_one("#statistics-status", Static)

        assert "Statistics" in brand.render().plain
        assert "▸" in brand.render().plain
        assert trigger.render().plain == " v  ? Plans & Questions ▾"
        assert prev_arrow.tooltip == "Previous view ([)"
        assert next_arrow.tooltip == "Next view (])"
        assert trigger.tooltip == "Open: v / 0 · Jump: ' · Cycle: [ / ]"
        assert count.tooltip == trigger.tooltip

        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=110)))  # type: ignore[arg-type]
        assert brand.display is True
        assert prev_arrow.display is True
        assert next_arrow.display is True
        assert count.display is True
        assert status.render().plain.startswith("updated ")

        # Below 80 cells hides only the arrows; count and brand stay visible.
        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=75)))  # type: ignore[arg-type]
        assert brand.display is True
        assert prev_arrow.display is False
        assert next_arrow.display is False
        assert count.display is True

        # Below 68 cells also hides the brand; count remains visible.
        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=60)))  # type: ignore[arg-type]
        assert brand.display is False
        assert prev_arrow.display is False
        assert next_arrow.display is False
        assert count.display is True

        # Tight widths shorten healthy timestamps first so the view name stays intact.
        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=38)))  # type: ignore[arg-type]
        tight_status = status.render().plain
        assert not tight_status.startswith("updated ")
        assert "Plans & Questions" in trigger.render().plain

        # Failure state stays protected even when tight.
        pane._stale_at = 1_700_000_000.0
        pane._last_error = "boom"
        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=38)))  # type: ignore[arg-type]
        assert "load failed" in status.render().plain
