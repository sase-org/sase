"""Fit, redraw, and click behavior of the header's queue breakdown."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.events import Click, MouseDown, MouseUp
from textual.pilot import Pilot
from textual.widgets import OptionList

from sase.ace.tui.actions.axe_service import AxeServiceMixin
from sase.ace.tui.modals.capacity_inspector_modal import CapacityInspectorModal
from sase.ace.tui.widgets import AgentLoadIndicator, LaunchContextBar
from sase.ace.tui.widgets import _queue_lanes as queue_lanes_module
from sase.ace.tui.widgets import agent_info_panel as agent_info_panel_module
from sase.ace.tui.widgets.agent_info_panel import AgentInfoPanel
from sase.ace.tui.widgets.launch_context_bar import _MIN_GAP_CELLS, AgentInfoRow
from sase.ace.tui.widgets.launch_context_source import LaunchContextSource
from sase.core.runner_slots import CapacityQueueLane
from tests.ace.tui.visual._capacity_inspector_fixtures import (
    busy_report,
    screenshot_report,
)
from tests.ace.tui.widgets._agent_info_panel_helpers import stable_state_kwargs

_ROOT = Path(__file__).resolve().parents[3]
_LANES = (
    CapacityQueueLane(None, 1, limit=8.0),
    CapacityQueueLane("6", 3),
    CapacityQueueLane("5", 2),
)
_FULL = "6 queued (1 c8, 3 c6, 2 c5)"
_FOLDED = "6 queued (1 c8, 5 c*)"
_WIDE = 200


class _PinnedSource(LaunchContextSource):
    """A launch-context source that never resolves this host's real default."""

    def _tick(self) -> None:
        pass


class _RowApp(AxeServiceMixin, App[None]):
    """The production status row and stylesheet without the rest of the TUI."""

    CSS_PATH = _ROOT / "src/sase/ace/tui/styles.tcss"

    def __init__(self, report: Any | None = None) -> None:
        super().__init__()
        self._machine_capacity_report = report

    def compose(self) -> ComposeResult:
        yield _PinnedSource(id="launch-context-source")
        with AgentInfoRow(id="agent-info-row"):
            yield AgentInfoPanel(id="agent-info-panel")
            yield AgentLoadIndicator(id="agent-load-indicator")
            yield LaunchContextBar(id="launch-context-bar-agents")

    @property
    def panel(self) -> AgentInfoPanel:
        return self.query_one(AgentInfoPanel)

    @property
    def drawn(self) -> str:
        """Return the cells really on screen, after wrapping and clipping."""
        return self.panel.render_line(0).text

    @property
    def density(self) -> str:
        load = self.query_one(AgentLoadIndicator)
        assert load.density == self.query_one(LaunchContextBar).density
        return load.density

    def show(self, **overrides: Any) -> None:
        state: dict[str, Any] = {
            "waiting": 3,
            "runner_queue_count": 6,
            "queue_lanes": _LANES,
            "countdown": 10,
            "interval": 10,
        }
        self.panel.update_state(**stable_state_kwargs(**(state | overrides)))  # type: ignore[arg-type]

    def widths(self) -> tuple[int, int, int]:
        """Return the narrowest full, compact, and folded-breakdown rows."""
        load = self.query_one(AgentLoadIndicator)
        bar = self.query_one(LaunchContextBar)
        chrome = 2 + _MIN_GAP_CELLS
        compact = load.compact_cells + bar.compact_cells + chrome
        return (
            self.panel.full_content_width + load.full_cells + bar.full_cells + chrome,
            self.panel.full_content_width + compact,
            self.panel.folded_queue_end + compact,
        )


async def _resize(pilot: Pilot[None], width: int) -> None:
    await pilot.resize_terminal(width, 24)
    await pilot.pause()


async def test_row_compacts_then_folds_then_hides_and_recovers() -> None:
    app = _RowApp()
    async with app.run_test(size=(_WIDE, 24)) as pilot:
        app.show()
        await pilot.pause()
        full, compact, folded = app.widths()
        assert full > compact > folded
        steps = [
            (full, "full", _FULL),
            (full - 1, "compact", _FULL),
            (compact, "compact", _FULL),
            (compact - 1, "compact", _FOLDED),
            (folded, "compact", _FOLDED),
            (folded - 1, "compact", "6 queued"),
        ]
        for width, density, segment in [*steps, *reversed(steps)]:
            await _resize(pilot, width)
            assert app.density == density, width
            assert f"{segment} ·" in app.drawn, width
            assert app.panel.content_width == app.panel._build_display_text().cell_len
            # The choice never depends on the text it just produced.
            assert app.widths() == (full, compact, folded)


async def test_breakdown_at_the_end_of_the_strip_is_never_cut() -> None:
    """The strip's closing bracket wraps with the segment, so it needs a cell."""
    app = _RowApp()
    async with app.run_test(size=(_WIDE, 24)) as pilot:
        app.show(waiting=0)
        await pilot.pause()
        _, compact, folded = app.widths()
        for width in range(folded - 6, compact + 1):
            await _resize(pilot, width)
            drawn = app.drawn
            assert "(" not in drawn.split("group:")[0] or (
                f"{_FULL}]" in drawn or f"{_FOLDED}]" in drawn
            ), (width, drawn)


async def test_queue_change_and_tick_keep_the_fold_on_screen() -> None:
    app = _RowApp()
    async with app.run_test(size=(_WIDE, 24)) as pilot:
        app.show()
        await pilot.pause()
        _, compact, _ = app.widths()
        app.show(queue_lanes=())
        await _resize(pilot, compact - 1)
        assert "6 queued · " in app.drawn

        # The refit redraws the panel while it is publishing the new queue.
        app.show()
        await pilot.pause()
        assert f"{_FOLDED} · " in app.drawn
        app.show(countdown=9)
        await pilot.pause()
        assert f"{_FOLDED} · " in app.drawn
        app.show(countdown=9, queue_lanes=_LANES[:2], runner_queue_count=4)
        await pilot.pause()
        assert "4 queued (1 c8, 3 c6) · " in app.drawn


async def test_boundary_tick_does_not_flip_the_fit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _RowApp()
    async with app.run_test(size=(_WIDE, 24)) as pilot:
        app.show()
        await pilot.pause()
        full, compact, _ = app.widths()
        for width in (full - 1, compact - 1):
            app.show(countdown=10)
            await _resize(pilot, width)
            before = (app.density, app.panel._queue_breakdown_mode)
            regroup = MagicMock()
            with monkeypatch.context() as patched:
                patched.setattr(queue_lanes_module, "fold_queue_lanes", regroup)
                app.show(countdown=9)
                await pilot.pause()
            regroup.assert_not_called()
            assert (app.density, app.panel._queue_breakdown_mode) == before


async def test_fit_waits_for_a_row_width_and_ignores_default_queues() -> None:
    app = _RowApp()
    async with app.run_test(size=(_WIDE, 24)) as pilot:
        app.show(queue_lanes=_LANES[:1])
        await _resize(pilot, 60)
        assert not app.panel.has_queue_breakdown
        assert app.panel._queue_breakdown_mode == "full"
        app.query_one(AgentInfoRow).display = False
        await pilot.pause()
        app.show()
        assert app.panel._queue_breakdown_mode == "full"


def _modal(app: App[None]) -> CapacityInspectorModal | None:
    screen = app.screen_stack[-1]
    return screen if isinstance(screen, CapacityInspectorModal) else None


@pytest.mark.parametrize(
    ("edge", "offset", "button", "opens"),
    [
        ("start", 0, 1, True),
        ("end", -1, 1, True),
        ("start", -1, 1, False),
        ("end", 0, 1, False),
        ("start", 0, 3, False),
    ],
)
async def test_only_left_clicks_on_the_queued_segment_open_the_inspector(
    monkeypatch: pytest.MonkeyPatch, edge: str, offset: int, button: int, opens: bool
) -> None:
    recorded = MagicMock()
    monkeypatch.setattr(agent_info_panel_module, "note_picker_command", recorded)
    app = _RowApp(busy_report())
    async with app.run_test(size=(_WIDE, 24)) as pilot:
        app.show()
        await pilot.pause()
        start = app.drawn.index(_FULL) + app.panel.gutter.left
        cell = (start if edge == "start" else start + len(_FULL)) + offset
        await pilot._post_mouse_events(
            [MouseDown, MouseUp, Click], AgentInfoPanel, (cell, 0), button=button
        )
        await pilot.pause()
        modal = _modal(app)
        assert (modal is not None) is opens
        if modal is None:
            recorded.assert_not_called()
            return
        recorded.assert_called_once_with(app, "leader.capacity_inspector")
        assert _highlighted(modal) == "agent:/queue-1"


@pytest.mark.parametrize("state", ["emptied", "loading", "archive"])
async def test_stale_queued_segment_is_not_clickable(state: str) -> None:
    app = _RowApp(busy_report())
    async with app.run_test(size=(_WIDE, 24)) as pilot:
        app.show()
        await pilot.pause()
        cell = app.drawn.index(_FULL) + app.panel.gutter.left
        if state == "emptied":
            app.show(runner_queue_count=0, queue_lanes=())
        elif state == "loading":
            app.panel.set_loading(True)
        else:
            app.panel.set_archive_info(active=True)
        await pilot.pause()
        await pilot.click(AgentInfoPanel, offset=(cell, 0))
        await pilot.pause()
        assert _modal(app) is None


def _highlighted(modal: CapacityInspectorModal) -> str | None:
    options = modal.query_one("#capacity-inspector-options", OptionList)
    if options.highlighted is None:
        return None
    return options.options[options.highlighted].id


async def _open(pilot: Pilot[None], app: _RowApp, **kwargs: str) -> Any:
    app.action_show_capacity_inspector(**kwargs)
    await pilot.pause()
    modal = _modal(app)
    assert modal is not None
    return modal


async def test_section_request_waits_for_the_first_report_and_is_spent_once() -> None:
    app = _RowApp()
    async with app.run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, app, initial_section="queued")
        assert _highlighted(modal) is None
        await _resize(pilot, 118)
        modal.update_capacity_report(busy_report(), running_nodes=9)
        await pilot.pause()
        assert _highlighted(modal) == "agent:/queue-1"

        await pilot.press("j")
        assert _highlighted(modal) == "agent:/queue-2"
        modal.update_capacity_report(busy_report(), running_nodes=9)
        await _resize(pilot, 110)
        assert _highlighted(modal) == "agent:/queue-2"


async def test_section_row_is_scrolled_into_view_when_opened_with_a_report() -> None:
    app = _RowApp(busy_report())
    async with app.run_test(size=(100, 24)) as pilot:
        modal = await _open(pilot, app, initial_section="queued")
        await pilot.pause()
        options = modal.query_one("#capacity-inspector-options", OptionList)
        assert _highlighted(modal) == "agent:/queue-1"
        shown = "\n".join(
            options.render_line(y).text for y in range(options.size.height)
        )
        assert "sase-1nf.15" in shown


async def test_section_request_falls_back_and_other_openers_are_unchanged() -> None:
    app = _RowApp(screenshot_report())
    async with app.run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, app)
        usual = _highlighted(modal)
        assert usual is not None
        app.pop_screen()
        await pilot.pause()

        # Nobody is queued in this report, so the usual first row is selected.
        modal = await _open(pilot, app, initial_section="queued")
        assert _highlighted(modal) == usual
        modal.update_capacity_report(busy_report(), running_nodes=9)
        await pilot.pause()
        assert _highlighted(modal) != "agent:/queue-1"


async def test_section_request_survives_unavailable_accounting() -> None:
    report = busy_report()
    object.__setattr__(report, "accounting_available", False)
    app = _RowApp(report)
    async with app.run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, app, initial_section="queued")
        assert _highlighted(modal) is None
        options = modal.query_one("#capacity-inspector-options", OptionList)
        prompt = options.options[0].prompt
        assert isinstance(prompt, Text) and "ACCOUNTING" in prompt.plain
