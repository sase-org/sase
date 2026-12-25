"""ACE PNG snapshots for Config Center Agent CLIs updates and history."""

from __future__ import annotations

import pytest

from sase.ace.testing import AcePage
from tests.ace.tui.visual._ace_config_center_plugins_png_snapshot_shared import (
    agent_cli_history,
    highlight_row,
    open_plugins_modal,
    patch_plugins_catalog,
    patch_plugins_view,
    wait_for_plugins_detail,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


async def test_config_center_agent_clis_marked_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agent CLIs master/detail browser shows provider colors and update marks."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "cli:claude")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "cli:claude")
        pane.action_toggle_mark()
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_agent_clis_marked_120x40",
            title="ACE SASE Admin Center — Agent CLIs section (marked update)",
        )


async def test_config_center_agent_clis_history_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agent CLI history shows selected CLI update and failure rows."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(
        monkeypatch,
        agent_cli_history=agent_cli_history(),
        agent_cli_history_enabled=True,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "cli:claude")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "cli:claude")
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_agent_clis_history_120x40",
            title="ACE SASE Admin Center — Agent CLIs section (history)",
        )


async def test_config_center_agent_clis_history_all_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agent CLI history all-CLIs scope groups rows by update run."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(
        monkeypatch,
        agent_cli_history=agent_cli_history(),
        agent_cli_history_enabled=True,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "cli:claude")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "cli:claude")
        pane.action_toggle_history_scope()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_agent_clis_history_all_120x40",
            title="ACE SASE Admin Center — Agent CLIs section (all history)",
        )


async def test_config_center_agent_clis_history_empty_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agent CLI history empty state explains how updates enter the journal."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(
        monkeypatch,
        agent_cli_history=(),
        agent_cli_history_enabled=True,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "cli:claude")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "cli:claude")
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_agent_clis_history_empty_120x40",
            title="ACE SASE Admin Center — Agent CLIs section (empty history)",
        )


async def test_config_center_agent_clis_update_preview_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agent CLI update confirmation previews exact commands and all skips."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "cli:claude")
        pane.action_update_agent_clis()
        await page.expect_modal("PluginActionConfirmModal")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_agent_clis_update_preview_120x40",
            title="ACE SASE Admin Center — Agent CLI update preview",
        )
