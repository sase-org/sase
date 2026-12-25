"""ACE PNG snapshots for Config Center Updates tab plugin detail states."""

from __future__ import annotations

import dataclasses

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals.plugins_browser_pane import PluginsBrowserPane
from sase.plugins.catalog import PluginCatalog
from sase.plugins.installed import InstalledInfo
from sase.plugins.latest import LatestInfo
from tests.ace.tui.visual._ace_config_center_plugins_png_snapshot_shared import (
    PLUGINS_NOW,
    default_catalog,
    entry,
    highlight_row,
    open_modal,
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


async def test_config_center_plugins_dev_update_available_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Editable installs show current/latest dev versions and update state."""
    patch_plugins_view(monkeypatch)
    github = entry(
        "github",
        owner="sase-org",
        description="GitHub VCS and workspace provider.",
        installed=InstalledInfo(installed=True, version="0.5.0+12.gabc123def"),
        latest=LatestInfo(
            checked=True,
            version="0.5.0+14.gdef456abc",
            source="editable",
            install_type="editable",
            current_version="0.5.0+12.gabc123def",
            update_available=True,
            state="update_available",
            reason="behind upstream by 2 commit(s)",
            git_root="/repo/sase-github",
            upstream_ref="origin/main",
        ),
    )
    catalog = PluginCatalog(
        fetched_at=PLUGINS_NOW,
        entries=(github,),
        from_cache=True,
        stale=False,
    )
    patch_plugins_catalog(monkeypatch, catalog=catalog)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:github")
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_dev_update_available_120x40",
            title="ACE SASE Admin Center — Updates tab (dev update available)",
        )


async def test_config_center_plugins_community_detail_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A highlighted community plugin leads its detail with the warning panel."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "plugin:acme")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:acme")
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_community_detail_120x40",
            title="ACE SASE Admin Center — Updates tab (community warning + detail)",
        )


async def test_config_center_plugins_long_description_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A long plugin description wraps cleanly in the detail panel."""
    patch_plugins_view(monkeypatch)

    long_description = (
        "A comprehensive integration that synchronizes issues, pull requests, "
        "CI status, deployment events, and release notes across multiple forges, "
        "then mirrors them into SASE ChangeSpecs with "  # legacy PNG text
        "configurable field mappings, automatic retries, and rate-limit-aware "
        "exponential backoff."
    )
    megasync = entry(
        "megasync",
        owner="sase-org",
        description=long_description,
        installed=InstalledInfo(installed=True, version="1.0.0"),
        latest=LatestInfo(checked=True, version="1.0.0", source="index"),
        topics=("sase--plugin", "sync", "integration"),
    )
    catalog = PluginCatalog(
        fetched_at=PLUGINS_NOW,
        entries=(megasync,),
        from_cache=True,
        stale=False,
    )
    patch_plugins_catalog(monkeypatch, catalog=catalog)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "plugin:megasync")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:megasync")
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_long_description_120x40",
            title="ACE SASE Admin Center — Updates tab (long description wraps)",
        )


async def test_config_center_plugins_offline_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline toggle surfaces the header OFFLINE badge; detail still renders."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        pane.action_toggle_offline()
        await page.wait_for(lambda _s: pane._offline and not pane._loading)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:github")
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_offline_120x40",
            title="ACE SASE Admin Center — Updates tab (offline badge)",
        )


async def test_config_center_plugins_verbose_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verbose toggle adds the stars / updated columns to the list rows."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        pane.action_toggle_verbose()
        await page.wait_for(
            lambda _s: any(
                "★" in pane._row_text(row).plain
                for _, _, rows in pane._grouped
                for row in rows
            )
        )
        await wait_for_plugins_detail(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_verbose_120x40",
            title="ACE SASE Admin Center — Updates tab (verbose rows)",
        )


async def test_config_center_plugins_empty_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty catalog shows the no-plugins placeholder."""
    patch_plugins_view(monkeypatch)

    empty = PluginCatalog(
        fetched_at=PLUGINS_NOW, entries=(), from_cache=True, stale=False
    )
    patch_plugins_catalog(monkeypatch, catalog=empty)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await open_plugins_modal(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_empty_120x40",
            title="ACE SASE Admin Center — Updates tab (empty catalog)",
        )


async def test_config_center_plugins_loading_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Suppressing the worker keeps the pane in its initial loading state."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(monkeypatch)
    monkeypatch.setattr(
        PluginsBrowserPane,
        "_start_load",
        lambda self, *, force=False, cache_only=False: None,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await open_modal(page, "updates")

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_loading_120x40",
            title="ACE SASE Admin Center — Updates tab (loading)",
        )


async def test_config_center_updates_marks_hidden_by_filter_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A filter that hides marked rows still counts them in the hint aggregate."""
    patch_plugins_view(monkeypatch)
    patch_plugins_catalog(monkeypatch, uv_tool=uv_tool())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        highlight_row(pane, "plugin:nvim")
        pane.action_toggle_install_mark()
        highlight_row(pane, "cli:claude")
        pane.action_toggle_mark()
        pane._filter_text = "github"
        if pane._detail_debouncer is not None:
            pane._detail_debouncer.cancel()
        pane._apply_filter()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_updates_marks_hidden_by_filter_120x40",
            title="ACE SASE Admin Center — Updates tab (marks hidden by filter)",
        )


async def test_config_center_plugins_tab_commands_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An installed plugin with a command: bold row chip + Commands detail row."""
    patch_plugins_view(monkeypatch)
    catalog = default_catalog()
    entries = tuple(
        dataclasses.replace(
            entry,
            installed=dataclasses.replace(entry.installed, commands=("listen",)),
        )
        if entry.name == "github"
        else entry
        for entry in catalog.entries
    )
    patch_plugins_catalog(
        monkeypatch, catalog=dataclasses.replace(catalog, entries=entries)
    )
    # Live env scans would make the summary/problem suffixes nondeterministic.
    monkeypatch.setattr(
        "sase.plugins.render_catalog._installed_command_summary", lambda _name: ""
    )
    monkeypatch.setattr(
        "sase.plugins.render_catalog._installed_command_problem",
        lambda _name: None,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_plugins_modal(page)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:github")
        await wait_for_plugins_detail(page, pane)
        # The Commands row sits below the fold: scroll the detail to the
        # bottom so the golden shows both the row chip and the detail row.
        pane.action_scroll_to_bottom()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_tab_commands_120x40",
            title="ACE SASE Admin Center — Updates tab (plugin commands)",
        )
