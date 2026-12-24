"""Behavioral coverage for close-with-reason bead modal."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widgets import Checkbox, Input, Select, Static

from sase.ace.tui.modals.bead_close_modal import BeadCloseModal, BeadCloseResult
from sase.agent.bead_stop import BeadAgent, BeadAgentsReport
from sase.bead.model import BeadTier, Issue, IssueType, Resolution


class _TestApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def compose(self) -> ComposeResult:
        yield from ()


async def test_close_requires_reason_and_previews_descendants() -> None:
    dismissed: list[BeadCloseResult | None] = []
    issue = Issue(
        "sase-epic",
        "Epic",
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
    )
    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadCloseModal(
            issue,
            unclosed_descendants=("sase-epic.1", "sase-epic.2"),
        )
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()

        descendants = modal.query_one("#bead-close-descendants", Static)
        assert "sase-epic.1" in str(descendants.render())
        force = modal.query_one("#bead-close-force", Checkbox)
        assert not force.disabled

        modal.action_save()
        await pilot.pause()
        assert dismissed == []


async def test_force_selects_non_done_resolution_and_returns_close_contract() -> None:
    dismissed: list[BeadCloseResult | None] = []
    issue = Issue(
        "sase-epic",
        "Epic",
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
    )
    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadCloseModal(issue, unclosed_descendants=("sase-epic.1",))
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()

        modal.query_one("#bead-close-force", Checkbox).value = True
        await pilot.pause()
        assert modal.query_one("#bead-close-resolution", Select).value == (
            Resolution.CANCELED.value
        )
        modal.query_one("#bead-close-reason", Input).value = "Superseded work"
        modal.action_save()
        await pilot.pause()

    assert dismissed == [
        BeadCloseResult(
            resolution="canceled",
            reason="Superseded work",
            note=None,
            force=True,
        )
    ]


def _report(*names: str, **fields: Any) -> BeadAgentsReport:
    agents = tuple(
        BeadAgent(f"/turns/{name}", name, "alpha", "working", "running")
        for name in names
    )
    return BeadAgentsReport("alpha", ("alpha-1",), agents=agents, **fields)


def _task() -> Issue:
    return Issue("alpha-1", "Task", issue_type=IssueType.TASK)


async def _choose(
    pilot: Pilot[None], modal: BeadCloseModal, resolution: Resolution
) -> None:
    modal.query_one("#bead-close-resolution", Select).value = resolution.value
    await pilot.pause()
    await modal.workers.wait_for_complete()
    await pilot.pause()


async def test_canceling_shows_whom_it_stops_and_offers_to_keep_them() -> None:
    dismissed: list[BeadCloseResult | None] = []
    looks: list[str] = []

    def find_agents() -> BeadAgentsReport:
        looks.append("look")
        return _report("a", "b", "c")

    async with _TestApp().run_test(size=(100, 50)) as pilot:
        modal = BeadCloseModal(_task(), find_agents=find_agents)
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()
        line = modal.query_one("#bead-close-agents", Static)
        keep = modal.query_one("#bead-close-keep-agents", Checkbox)
        # No other close stops anybody, so nobody is looked for.
        assert not line.display and not keep.display and looks == []

        await _choose(pilot, modal, Resolution.CANCELED)
        assert line.display and keep.display and not keep.value
        assert str(line.render()) == "Stops 3 agents."

        keep.value = True
        await pilot.pause()
        assert str(line.render()) == "Keeps 3 agents running."

        await _choose(pilot, modal, Resolution.SUPERSEDED)
        assert not line.display and not keep.display
        await _choose(pilot, modal, Resolution.CANCELED)
        assert looks == ["look"]

        modal.query_one("#bead-close-reason", Input).value = "Not needed"
        modal.action_save()
        await pilot.pause()

    assert dismissed == [
        BeadCloseResult("canceled", "Not needed", None, False, keep_agents=True)
    ]


async def test_a_choice_that_does_not_apply_is_not_returned() -> None:
    dismissed: list[BeadCloseResult | None] = []
    async with _TestApp().run_test(size=(100, 50)) as pilot:
        modal = BeadCloseModal(_task(), find_agents=lambda: _report("a"))
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()
        await _choose(pilot, modal, Resolution.CANCELED)
        modal.query_one("#bead-close-keep-agents", Checkbox).value = True
        await _choose(pilot, modal, Resolution.DONE)
        modal.query_one("#bead-close-reason", Input).value = "It works"
        modal.action_save()
        await pilot.pause()

    [result] = dismissed
    assert result is not None and not result.keep_agents


async def test_closing_does_not_wait_for_the_look() -> None:
    dismissed: list[BeadCloseResult | None] = []
    release = threading.Event()

    def slow() -> BeadAgentsReport:
        release.wait(10)
        return _report("a")

    async with _TestApp().run_test(size=(100, 50)) as pilot:
        modal = BeadCloseModal(_task(), find_agents=slow)
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()
        modal.query_one("#bead-close-resolution", Select).value = "canceled"
        await pilot.pause()
        line = modal.query_one("#bead-close-agents", Static)
        assert str(line.render()).startswith("Looking for the agents")

        modal.query_one("#bead-close-reason", Input).value = "Not needed"
        modal.action_save()
        await pilot.pause()
        assert len(dismissed) == 1
        release.set()


@pytest.mark.parametrize("off", [True, False], ids=["setting off", "look failed"])
async def test_it_promises_nothing_it_does_not_know(off: bool) -> None:
    def find_agents() -> BeadAgentsReport:
        if off:
            return BeadAgentsReport("alpha", ("alpha-1",), disabled=True)
        raise OSError("no store")

    async with _TestApp().run_test(size=(100, 50)) as pilot:
        modal = BeadCloseModal(_task(), find_agents=find_agents)
        pilot.app.push_screen(modal)
        await pilot.pause()
        await _choose(pilot, modal, Resolution.CANCELED)
        line = modal.query_one("#bead-close-agents", Static)
        keep = modal.query_one("#bead-close-keep-agents", Checkbox)
        if off:
            assert not line.display and not keep.display
        else:
            assert keep.display and "could not count" in str(line.render())
