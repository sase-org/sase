"""sase's TUI PNG visual snapshots for Agents-tab agent session list states."""

from __future__ import annotations

from datetime import datetime

import pytest
from rich.text import Text

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent_groups import GroupingMode
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.widgets import AgentList
from sase.ace.tui.widgets.keybinding_footer import KeybindingFooter
from tests.ace.tui.visual._ace_agents_png_snapshot_agent_session_fixtures import (
    agent_session_and_lone_planner_agents,
    failed_session_incident_agents,
    parallel_agent_session_agents,
    parent_navigation_agent_session_agents,
    renamed_generic_agent_session_agents,
    running_agent_session_runtime_agents,
    settled_monitor_agent_session_agents,
    waiting_agent_session_child_agents,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
    pin_agents_visual_now,
    select_navigable_main_card,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


async def test_waiting_agent_session_child_row_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=waiting_agent_session_child_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await page.press("l")
        await page.expect_state("agent_count", 2)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "visual-parent")
        assert_page_svg_contains(page, "RUNNING")
        assert_page_svg_contains(page, "visual-parent--reviewer")
        assert_page_svg_contains(page, "WAITING")
        ace_png_visual.assert_page_png(
            page,
            "agents_waiting_session_child_120x40",
            title="ACE agents waiting session child",
        )


async def test_running_agent_session_current_runtime_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 19, 9, 5, 5))
    patch_startup_loaders(monkeypatch, agents=running_agent_session_runtime_agents())

    async with AcePage(query='"visual-runtime-family"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        # Wait for the settled main-turn runtime, not just idle: the main
        # turn count flips (main 0 vs main 1) as the session load settles.
        await wait_for_svg_contains(page, "visual-runtime-family")
        await wait_for_svg_contains(page, "1m05s")
        await wait_for_svg_contains(page, "3m05s")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "visual-runtime-family")
        assert_page_svg_contains(page, "1m05s")
        assert_page_svg_contains(page, "3m05s")
        ace_png_visual.assert_page_png(
            page,
            "agents_running_session_runtime_collapsed_120x40",
            title="ACE running session runtime collapsed",
        )

        await page.press("l")
        await page.expect_state("agent_count", 3)
        await wait_for_svg_contains(page, "visual-runtime-family--code")
        await wait_for_svg_contains(page, "1m05s")
        await wait_for_svg_contains(page, "3m05s")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "visual-runtime-family--code")
        assert_page_svg_contains(page, "1m05s")
        assert_page_svg_contains(page, "3m05s")
        ace_png_visual.assert_page_png(
            page,
            "agents_running_session_runtime_expanded_120x40",
            title="ACE running session runtime expanded",
        )


async def test_settled_monitor_lane_badge_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 26, 9, 30, 0))
    patch_startup_loaders(monkeypatch, agents=settled_monitor_agent_session_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "visual-monitor-family")
        assert_page_svg_contains(page, "⚙1")
        assert_page_svg_contains(page, "⚙3")
        panel = page.app.query_one("#agent-list-panel", AgentList)
        assert Text.from_markup(panel.border_title).plain == "⌂ @default · 1 [R1] ⚙1 ⚙3"
        ace_png_visual.assert_page_png(
            page,
            "agents_settled_monitor_lane_badge_120x40",
            title="ACE agents settled monitor lane badge",
        )


async def test_python_step_parent_agent_session_footer_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 22, 6, 30, 0))
    patch_startup_loaders(monkeypatch, agents=parent_navigation_agent_session_agents())

    async with AcePage(query='"visual-house-navigation"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await page.press("l", "l")
        await page.expect_state("agent_count", 5)
        for _ in range(5):
            if page.app._agents[page.app.current_idx].cl_name == "setup":
                break
            await page.press("j")
        else:
            raise AssertionError("hidden Python setup row was not selectable")
        await wait_for_visual_idle(page)

        footer = page.app.query_one("#keybinding-footer", KeybindingFooter)
        assert footer._last_layout_inputs is not None
        bindings, _mode_label = footer._last_layout_inputs
        assert ("h", "parent session") in bindings
        assert_page_svg_contains(page, "setup")
        assert_page_svg_contains(page, "parent session")
        ace_png_visual.assert_page_png(
            page,
            "agents_python_step_parent_session_120x40",
            title="ACE Python workflow step parent navigation",
        )

        await page.press("H")
        await page.expect_state("agent_count", 4)
        await wait_for_visual_idle(page)

        selected = page.app._agents[page.app.current_idx]
        agent_session_key = selected.raw_suffix
        assert selected.cl_name == "visual-house-navigation"
        assert not selected.is_child_row
        assert agent_session_key is not None
        assert page.app._fold_manager.get(agent_session_key) is FoldLevel.EXPANDED
        assert not any(agent.cl_name == "setup" for agent in page.app._agents)
        assert any(agent.cl_name == "main" for agent in page.app._agents)
        assert any(agent.cl_name == "prepare" for agent in page.app._agents)
        assert any(
            agent.cl_name == "visual-house-navigation-code"
            for agent in page.app._agents
        )
        assert footer._last_layout_inputs is not None
        assert ("H", "collapse session") in footer._last_layout_inputs[0]
        ace_png_visual.assert_page_png(
            page,
            "agents_python_step_hidden_collapsed_120x40",
            title="ACE session hidden-step one-level collapse",
        )

        await page.press("H")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)
        assert page.app._fold_manager.get(agent_session_key) is FoldLevel.COLLAPSED
        assert page.app._agents[page.app.current_idx].cl_name == (
            "visual-house-navigation"
        )


async def test_renamed_generic_agent_session_root_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 18, 11, 10, 0))
    patch_startup_loaders(monkeypatch, agents=renamed_generic_agent_session_agents())

    async with AcePage(query='"visual-family"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await page.press("l")
        await page.expect_state("agent_count", 3)
        await wait_for_visual_idle(page)
        await select_navigable_main_card(page, "reply")
        # Pin the unrelated footer status shown in this frame. The fast
        # startup stub can publish it before or after the footer mounts.
        footer = page.app.query_one("#keybinding-footer", KeybindingFooter)
        footer.set_axe_running(False)
        await wait_for_visual_idle(page)

        assert page.app._agents[0].agent_name == "cx--0"
        assert page.app._agents[0].presented_agent_name == "cx"
        assert_page_svg_contains(page, "cx--0")
        assert_page_svg_contains(page, "cx--code")
        ace_png_visual.assert_page_png(
            page,
            "agents_renamed_generic_session_root_120x40",
            title="ACE renamed generic session root",
        )


async def test_parallel_agent_session_root_omits_counts_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 16, 10, 10, 0))
    patch_startup_loaders(monkeypatch, agents=parallel_agent_session_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "visual-parallel-family")
        svg_plain = page.export_svg(title="ACE visual assertion").replace("&#160;", " ")
        assert "[R2 D1]" not in svg_plain
        # (unread, stopped, running, waiting, failed, done, total, starting, procs)
        assert page.app._agent_info_metrics() == (0, 0, 1, 0, 0, 0, 1, 0, 0, 0)
        ace_png_visual.assert_page_png(
            page,
            "agents_parallel_session_no_counts_120x40",
            title="ACE parallel session without aggregate counts",
        )


async def test_agent_session_and_lone_planner_color_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 18, 12, 15, 0))
    rows = agent_session_and_lone_planner_agents()
    agent_session = next(row for row in rows if row.cl_name == "visual-real-family")
    lone_planner = next(row for row in rows if row.cl_name == "visual-lone-planner")
    assert agent_session.is_agent_session_container_row is True
    assert lone_planner.is_agent_session_container_row is False
    patch_startup_loaders(monkeypatch, agents=rows)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 2)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "visual-real-family")
        assert_page_svg_contains(page, "visual-lone-planner")
        ace_png_visual.assert_page_png(
            page,
            "agents_session_and_lone_planner_color_120x40",
            title="ACE session and lone planner color contrast",
        )


@pytest.mark.parametrize(
    ("size", "snapshot"),
    (
        ((120, 40), "agents_failed_session_incident_by_status_expanded_120x40"),
        ((80, 40), "agents_failed_session_incident_by_status_expanded_80x40"),
    ),
)
async def test_failed_session_incident_by_status_expanded_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    snapshot: str,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 11, 22, 12, 30, 0))
    patch_startup_loaders(monkeypatch, agents=failed_session_incident_agents())

    async with AcePage(
        query='"visual-incident"',
        size=size,
        patches=patches(),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.press("o", "s")
        await page.expect_state("agent_count", 1)
        await page.press("l")
        await wait_for_visual_idle(page)
        await page.press("h")
        await wait_for_visual_idle(page)
        assert page.app._grouping_mode is GroupingMode.BY_STATUS
        assert_page_svg_contains(page, "visual-incident-family")
        assert_page_svg_contains(page, "FAILED")
        assert_page_svg_contains(page, "NOT ADOPTED")
        ace_png_visual.assert_page_png(
            page,
            snapshot,
            title="ACE failed session incident by status expanded",
        )
