"""Tests for showing how many agents a prompt will start."""

from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from textual.pilot import Pilot

from sase.ace.testing.wait import wait_for
from sase.ace.tui import launch_count
from sase.ace.tui.launch_count import (
    LaunchCount,
    cached_launch_count,
    count_launch,
    may_start_several,
)
from sase.ace.tui.modals.input_collection_modal import InputCollectionModal
from sase.ace.tui.modals.prompt_submit_choice_modal import PromptSubmitChoiceModal
from sase.ace.tui.widgets import _prompt_input_bar_launch_count as bar_count
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.agent.prompt_placeholder_inputs import build_prompt_input_plan
from tests._project_fanout_helpers import patch_fanout_catalog
from tests.ace.tui._agent_launch_helpers import _FakeApp
from tests.ace.tui.widgets._prompt_stack_submit_cancel_shared import (
    submit_choice_rows,
    wait_for_submit_counts,
)
from tests.ace.tui.widgets.prompt_stack_submit_cancel_test_support import CaptureApp

TWO_PROJECTS = "%{+bob-cli | +sase} do x"
FOUR_AGENTS = "%m:%{opus | sonnet} %{+bob-cli | +sase} do x"


@pytest.fixture(autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_fanout_catalog(monkeypatch)
    monkeypatch.setattr(bar_count, "_IDLE_SECONDS", 0.01)
    monkeypatch.setattr(launch_count, "_cache", OrderedDict())


def _border(bar: PromptInputBar) -> str:
    return bar._border_subtitle.plain


# --- Wording -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("prompt", "total", "axes", "names"),
    [
        (TWO_PROJECTS, "2 agents", "2 projects", ["+bob-cli", "+sase"]),
        (FOUR_AGENTS, "4 agents", "2 projects × 2 models", ["+bob-cli", "+sase"]),
        (
            "%r:3 %{+bob-cli | +sase} do x",
            "6 agents",
            "2 projects × 3 agents",
            ["+bob-cli", "+sase"],
        ),
        ("%m:%{opus | sonnet} +sase do x", "2 agents", "2 models", ["+sase"]),
        # Uneven fan-outs do not multiply, so no factor explains them.
        (
            "%{a | b} +sase x\n---\n+home y",
            "3 agents",
            "2 projects",
            ["+sase", "+home"],
        ),
        ("%{a | b} +sase do x", "2 agents", "", ["+sase"]),
        ('%proc("make", cwd=/tmp)', "1 proc", "", []),
        ('do x\n---\n%proc("make", cwd=/tmp)', "1 agent and 1 proc", "", ["+home"]),
    ],
)
def test_several_agents_are_totaled_and_explained(
    prompt: str, total: str, axes: str, names: list[str]
) -> None:
    count = count_launch(prompt)

    assert count.is_several
    assert count.total_label() == total
    assert count.axes_label() == axes
    assert [label for label, _accent in count.workspaces()] == names


@pytest.mark.parametrize("prompt", ["do x", "+sase do x", "%m:opus do x"])
def test_one_agent_is_not_several(prompt: str) -> None:
    assert not count_launch(prompt).is_several


def test_a_count_a_command_could_raise_says_at_least() -> None:
    plan = count_launch("do x").plan
    assert plan is not None
    from dataclasses import replace

    count = LaunchCount(replace(plan, exact=False))

    assert count.is_several
    assert count.total_label() == "at least 1 agent"


def test_long_project_lists_are_cut_short() -> None:
    prompt = "\n---\n".join(f"#gh:patch_{index} x" for index in range(6))

    assert [label for label, _accent in count_launch(prompt).workspaces()] == [
        "#gh:patch_0",
        "#gh:patch_1",
        "#gh:patch_2",
        "#gh:patch_3",
        "and 2 more",
    ]


def test_marked_patches_multiply_the_prompt() -> None:
    patches = [
        SimpleNamespace(name=name, file_path="/tmp/sase.sase")
        for name in ("a", "b", "c")
    ]
    with patch("sase.workspace_provider.detect_workflow_type", return_value="gh"):
        count = count_launch("%{%m:opus | %m:sonnet} rebase", patches)  # type: ignore[arg-type]

    assert count.total_label() == "6 agents"
    assert count.axes_label() == "3 Patches × 2 agents"
    assert count.workspaces() == []


# --- Counting ------------------------------------------------------------------


def test_errors_are_kept_for_display() -> None:
    count = count_launch("%{+bob-cli | +ssae} do x")

    assert count.plan is None
    assert count.error is not None and "Unknown project tag +ssae" in count.error
    assert not count.is_several


def test_another_machines_projects_are_unknown_not_wrong() -> None:
    count = count_launch("%dispatch:apollo +only-on-apollo do x")

    assert (count.plan, count.error) == (None, None)


def test_counts_are_reused_briefly(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cached_launch_count(TWO_PROJECTS) is None
    count = count_launch(TWO_PROJECTS)
    assert cached_launch_count(TWO_PROJECTS) is count

    monkeypatch.setattr(launch_count, "_CACHE_SECONDS", -1.0)
    assert cached_launch_count(TWO_PROJECTS) is None


def test_plain_prose_is_never_planned() -> None:
    assert not may_start_several("fix the login page, then run the tests")
    assert all(map(may_start_several, ("+a x", "#swarm", "%r:2 x", "a\n---\nb")))


# --- Composer border -----------------------------------------------------------


async def test_border_shows_the_count_once_typing_pauses() -> None:
    app = CaptureApp(FOUR_AGENTS)
    async with app.run_test(size=(140, 20)) as pilot:
        bar = app.query_one(PromptInputBar)
        await wait_for(pilot, lambda: "agents" in _border(bar))

        assert "4 agents · +bob-cli +sase" in _border(bar)
        assert "[Enter]" in _border(bar)

        bar.active_text_area().text = "+sase do x"
        await wait_for(pilot, lambda: "agents" not in _border(bar))


async def test_border_count_shortens_on_narrow_screens() -> None:
    app = CaptureApp(TWO_PROJECTS)
    async with app.run_test(size=(60, 20)) as pilot:
        bar = app.query_one(PromptInputBar)
        await wait_for(pilot, lambda: "agents" in _border(bar))

        assert "2 agents" in _border(bar)
        assert "+bob-cli" not in _border(bar)


async def test_border_totals_the_whole_stack() -> None:
    app = CaptureApp(f"{TWO_PROJECTS}\n---\n+home do y")
    async with app.run_test(size=(140, 20)) as pilot:
        bar = app.query_one(PromptInputBar)
        await wait_for(pilot, lambda: "agents" in _border(bar))

        assert bar.border_title == "Prompt · 2 prompts"
        assert "3 agents · +bob-cli +sase +home" in _border(bar)


async def test_border_ignores_counts_for_text_that_has_changed() -> None:
    app = CaptureApp(TWO_PROJECTS)
    async with app.run_test(size=(140, 20)) as pilot:
        bar = app.query_one(PromptInputBar)
        await wait_for(pilot, lambda: bar._launch_count is not None)
        shown = bar._launch_count

        bar._show_launch_count("an older draft", count_launch(FOUR_AGENTS))

        assert bar._launch_count is shown


async def test_planning_stays_off_the_ui_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    planned_on: list[int] = []

    def _count(prompt: str, patches: object) -> LaunchCount:
        planned_on.append(threading.get_ident())
        return LaunchCount()

    monkeypatch.setattr(launch_count, "_count", _count)
    app = CaptureApp("")
    async with app.run_test(size=(140, 20)) as pilot:
        await pilot.press(*"+a b")
        await wait_for(pilot, lambda: bool(planned_on))
        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        assert threading.get_ident() not in planned_on


# --- Submit chooser ------------------------------------------------------------


async def _open_chooser(pilot: Pilot, *, settled: bool = True) -> list[str]:
    await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()
    screen = pilot.app.screen
    assert isinstance(screen, PromptSubmitChoiceModal)
    if settled:
        await wait_for_submit_counts(pilot)
    return submit_choice_rows(screen)


async def test_chooser_says_how_many_agents_launch() -> None:
    app = CaptureApp(FOUR_AGENTS)
    async with app.run_test(size=(100, 30)) as pilot:
        rows = await _open_chooser(pilot)

    assert rows[0] == (
        "  enter/s   Launch 4 agents\n      +bob-cli +sase · 2 projects × 2 models"
    )


async def test_chooser_keeps_its_wording_for_one_agent() -> None:
    app = CaptureApp("+sase do x")
    async with app.run_test(size=(100, 30)) as pilot:
        rows = await _open_chooser(pilot)

    assert rows[0] == (
        "  enter/s   Launch agent\n      Start one agent with this prompt."
    )


async def test_chooser_counts_the_stack_and_the_selected_pane() -> None:
    app = CaptureApp(f"+home do y\n---\n{TWO_PROJECTS}")
    async with app.run_test(size=(120, 30)) as pilot:
        app.query_one(PromptInputBar)._stack.focus(1)
        rows = await _open_chooser(pilot)

    assert rows[0].startswith("  enter/a   Submit all · 3 agents\n")
    assert rows[0].endswith("+home +bob-cli +sase · 2 prompts as one macro swarm")
    assert rows[1] == (
        "  c   Submit current · 2 agents\n      +bob-cli +sase · 2 projects"
    )


async def test_enter_launches_while_agents_are_still_being_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    def _slow_count(prompt: str, patches: object) -> LaunchCount:
        release.wait(10)
        return LaunchCount()

    monkeypatch.setattr(launch_count, "_count", _slow_count)
    app = CaptureApp(TWO_PROJECTS)
    try:
        async with app.run_test(size=(100, 30)) as pilot:
            rows = await _open_chooser(pilot, settled=False)
            assert rows[0] == "  enter/s   Launch\n      Counting agents…"

            await pilot.press("enter")
            await pilot.pause()

            assert [event.value for event in app.submitted] == [TWO_PROJECTS]
            release.set()
    finally:
        release.set()


async def test_chooser_shows_why_a_launch_would_fail() -> None:
    app = CaptureApp("%{+bob-cli | +ssae} do x")
    async with app.run_test(size=(120, 30)) as pilot:
        rows = await _open_chooser(pilot)

    title, *error = rows[0].split("\n")
    assert title == "  enter/s   Launch"
    assert error[0].startswith("      Unknown project tag +ssae")
    assert all(line.startswith("      ") and len(line) <= 56 for line in error)


# --- Prompt Inputs and toast ---------------------------------------------------


async def test_prompt_inputs_button_counts_agents_not_segments() -> None:
    prompt = "%{+bob-cli | +sase} fix <the bug>"
    modal = InputCollectionModal(build_prompt_input_plan(prompt), launch_prompt=prompt)
    app = CaptureApp("")
    async with app.run_test(size=(100, 40)) as pilot:
        app.push_screen(modal)
        await pilot.pause()
        confirm = modal.query_one("#confirm")
        await wait_for(pilot, lambda: str(confirm.label) == "Launch 2 agents")  # type: ignore[attr-defined]


def test_toast_names_every_project_once_counted() -> None:
    count_launch(TWO_PROJECTS)
    app = _FakeApp()

    app._finish_agent_launch(TWO_PROJECTS)

    assert app.notifications[0][0] == "Launching 2 agents · +bob-cli +sase…"


def test_toast_for_one_agent_is_unchanged() -> None:
    count_launch("+sase do the work")
    app = _FakeApp()

    app._finish_agent_launch("+sase do the work")

    assert app.notifications[0][0] == "Launching agent for test..."


async def test_toast_waits_for_a_count_it_does_not_have_yet() -> None:
    app = _FakeApp()

    app._finish_agent_launch(FOUR_AGENTS)
    assert app.notifications == []
    await asyncio.gather(*app._launch_toast_tasks)  # type: ignore[attr-defined]

    assert app.notifications[0][0] == "Launching 4 agents · +bob-cli +sase…"
