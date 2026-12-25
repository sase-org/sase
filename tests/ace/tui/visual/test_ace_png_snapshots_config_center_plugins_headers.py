"""ACE PNG snapshots for Config Center Updates tab list and header states."""

from __future__ import annotations

import pytest

from sase.ace.testing import AcePage
from sase.plugins.catalog import PluginCatalog
from sase.plugins.installed import InstalledInfo
from sase.plugins.latest import LatestInfo
from tests.ace.tui.visual._ace_config_center_plugins_png_snapshot_shared import (
    PLUGINS_NOW,
    all_current_catalog,
    core_versions,
    entry,
    highlight_row,
    open_plugins_modal,
    patch_plugins_catalog,
    patch_plugins_view,
    uv_tool,
    wait_for_plugins_detail,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


async def test_config_center_plugins_tab_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Populated list + the built-in plugin's ``show``-equivalent detail panel."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:github")
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_tab_120x40",
            title="ACE SASE Admin Center — Updates tab (list + built-in detail)",
        )


async def test_config_center_updates_tab_overflow_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sample editable builds fit while Spotify keeps its command and detail."""
    patch_plugins_view(monkeypatch)
    spotify_version = "0.1.1+untagged.g2221a35d9"
    bob_installed = "0.1.0+untagged.g625f4402b"
    bob_latest = "0.1.0+untagged.g9c7c999cf"
    spotify = entry(
        "spotify",
        owner="sase-org",
        installed=InstalledInfo(
            installed=True, version=spotify_version, commands=("spotify",)
        ),
        latest=LatestInfo(
            checked=True,
            source="editable",
            current_version=spotify_version,
            version=spotify_version,
            state="current",
        ),
    )
    bob = entry(
        "bob",
        owner="bobs-org",
        installed=InstalledInfo(
            installed=True, version=bob_installed, commands=("bob",)
        ),
        latest=LatestInfo(
            checked=True,
            source="editable",
            current_version=bob_installed,
            version=bob_latest,
            update_available=True,
            state="update_available",
        ),
    )
    patch_plugins_catalog(
        monkeypatch,
        catalog=PluginCatalog(
            fetched_at=PLUGINS_NOW,
            entries=(spotify, bob),
            from_cache=True,
            stale=False,
        ),
        agent_cli_statuses=(),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "plugin:spotify")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _state: pane._detail_key == "plugin:spotify")
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_updates_tab_overflow_120x40",
            title="ACE SASE Admin Center — Updates tab (single-line inventory)",
        )


async def test_config_center_updates_core_update_available_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Core panel highlights an available SASE update above the plugin browser."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(
        monkeypatch,
        core_versions=core_versions(sase_latest="0.6.0"),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "core:sase")
        pane._render_detail_now(force=True)
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_core_update_available_120x40",
            title="ACE SASE Admin Center — Updates tab (core update available)",
        )


async def test_config_center_updates_digest_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Updates header summarizes all source counts and freshness."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(
        monkeypatch,
        core_versions=core_versions(sase_latest="0.6.0"),
        uv_tool=uv_tool(),
        install_mode="dev",
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "core:sase")
        pane._render_detail_now(force=True)
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_updates_digest_120x40",
            title="ACE SASE Admin Center — Updates tab (digest header)",
        )


async def test_config_center_updates_failed_source_header_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Updates header shows failed source errors instead of all-current."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(
        monkeypatch,
        catalog=all_current_catalog(),
        core_error="PyPI probe failed",
        uv_tool=uv_tool(),
        agent_cli_statuses=(),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_updates_failed_source_header_120x40",
            title="ACE SASE Admin Center — Updates tab (failed source header)",
        )


async def test_config_center_updates_all_current_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All-current banner renders above the SASE Core panel."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(
        monkeypatch,
        catalog=all_current_catalog(),
        uv_tool=uv_tool(),
        agent_cli_statuses=(),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "core:sase")
        pane._render_detail_now(force=True)
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_updates_all_current_120x40",
            title="ACE SASE Admin Center — Updates tab (all current)",
        )
