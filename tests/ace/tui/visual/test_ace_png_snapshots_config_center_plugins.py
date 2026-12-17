"""sase's TUI PNG visual snapshots for Config Center Updates tab list states."""

from __future__ import annotations

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals.plugins_browser_pane import PluginsBrowserPane
from sase.plugins.catalog import PluginCatalog
from sase.plugins.installed import InstalledInfo
from sase.plugins.latest import LatestInfo
from tests.ace.tui._plugins_browser_pane_helpers import _highlight_row
from tests.ace.tui.test_plugins_browser_pane import _all_current_catalog
from tests.ace.tui.test_plugins_browser_pane import _entry
from tests.ace.tui.test_plugins_browser_pane import _core_versions
from tests.ace.tui.test_plugins_browser_pane import _uv_tool
from tests.ace.tui.visual._ace_config_center_png_snapshot_helpers import (
    _PLUGINS_NOW,
    _build_view,
    _config_layers,
    _config_schema,
    _open_modal,
    _open_plugins_modal,
    _patch_config_view,
    _agent_cli_history,
    _patch_plugins_catalog,
    _patch_macro_sources,
    _wait_for_plugins_detail,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:github")
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    spotify_version = "0.1.1+untagged.g2221a35d9"
    bob_installed = "0.1.0+untagged.g625f4402b"
    bob_latest = "0.1.0+untagged.g9c7c999cf"
    spotify = _entry(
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
    bob = _entry(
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
    _patch_plugins_catalog(
        monkeypatch,
        catalog=PluginCatalog(
            fetched_at=_PLUGINS_NOW,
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
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "plugin:spotify")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _state: pane._detail_key == "plugin:spotify")
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(
        monkeypatch,
        core_versions=_core_versions(sase_latest="0.6.0"),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "core:sase")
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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(
        monkeypatch,
        core_versions=_core_versions(sase_latest="0.6.0"),
        uv_tool=_uv_tool(),
        install_mode="dev",
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "core:sase")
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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(
        monkeypatch,
        catalog=_all_current_catalog(),
        core_error="PyPI probe failed",
        uv_tool=_uv_tool(),
        agent_cli_statuses=(),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(
        monkeypatch,
        catalog=_all_current_catalog(),
        uv_tool=_uv_tool(),
        agent_cli_statuses=(),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "core:sase")
        pane._render_detail_now(force=True)
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_updates_all_current_120x40",
            title="ACE SASE Admin Center — Updates tab (all current)",
        )


async def test_config_center_agent_clis_marked_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agent CLIs master/detail browser shows provider colors and update marks."""
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "cli:claude")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "cli:claude")
        pane.action_toggle_mark()
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(
        monkeypatch,
        agent_cli_history=_agent_cli_history(),
        agent_cli_history_enabled=True,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "cli:claude")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "cli:claude")
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(
        monkeypatch,
        agent_cli_history=_agent_cli_history(),
        agent_cli_history_enabled=True,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "cli:claude")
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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(
        monkeypatch,
        agent_cli_history=(),
        agent_cli_history_enabled=True,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "cli:claude")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "cli:claude")
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "cli:claude")
        pane.action_update_agent_clis()
        await page.expect_modal("PluginActionConfirmModal")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_agent_clis_update_preview_120x40",
            title="ACE SASE Admin Center — Agent CLI update preview",
        )


async def test_config_center_plugins_dev_update_available_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Editable installs show current/latest dev versions and update state."""
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    github = _entry(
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
        fetched_at=_PLUGINS_NOW,
        entries=(github,),
        from_cache=True,
        stale=False,
    )
    _patch_plugins_catalog(monkeypatch, catalog=catalog)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:github")
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "plugin:acme")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:acme")
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))

    long_description = (
        "A comprehensive integration that synchronizes issues, pull requests, "
        "CI status, deployment events, and release notes across multiple forges, "
        "then mirrors them into SASE ChangeSpecs with "  # legacy PNG text
        "configurable field mappings, automatic retries, and rate-limit-aware "
        "exponential backoff."
    )
    megasync = _entry(
        "megasync",
        owner="sase-org",
        description=long_description,
        installed=InstalledInfo(installed=True, version="1.0.0"),
        latest=LatestInfo(checked=True, version="1.0.0", source="index"),
        topics=("sase--plugin", "sync", "integration"),
    )
    catalog = PluginCatalog(
        fetched_at=_PLUGINS_NOW,
        entries=(megasync,),
        from_cache=True,
        stale=False,
    )
    _patch_plugins_catalog(monkeypatch, catalog=catalog)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "plugin:megasync")
        pane._render_detail_now(force=True)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:megasync")
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        pane.action_toggle_offline()
        await page.wait_for(lambda _s: pane._offline and not pane._loading)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:github")
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        pane.action_toggle_verbose()
        await page.wait_for(
            lambda _s: any(
                "★" in pane._row_text(row).plain
                for _, _, rows in pane._grouped
                for row in rows
            )
        )
        await _wait_for_plugins_detail(page, pane)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))

    empty = PluginCatalog(
        fetched_at=_PLUGINS_NOW, entries=(), from_cache=True, stale=False
    )
    _patch_plugins_catalog(monkeypatch, catalog=empty)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await _open_plugins_modal(page)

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(monkeypatch)
    monkeypatch.setattr(
        PluginsBrowserPane,
        "_start_load",
        lambda self, *, force=False, cache_only=False: None,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await _open_modal(page, "updates")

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
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    _patch_plugins_catalog(monkeypatch, uv_tool=_uv_tool())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await _open_plugins_modal(page)
        _highlight_row(pane, "plugin:nvim")
        pane.action_toggle_install_mark()
        _highlight_row(pane, "cli:claude")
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
    import dataclasses

    from tests.ace.tui._plugins_browser_pane_helpers import (
        _catalog as _default_catalog,
    )

    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))
    catalog = _default_catalog()
    entries = tuple(
        dataclasses.replace(
            entry,
            installed=dataclasses.replace(entry.installed, commands=("listen",)),
        )
        if entry.name == "github"
        else entry
        for entry in catalog.entries
    )
    _patch_plugins_catalog(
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
        _, pane = await _open_plugins_modal(page)
        await page.wait_for(lambda _s: pane._detail_key == "plugin:github")
        await _wait_for_plugins_detail(page, pane)
        # The Commands row sits below the fold: scroll the detail to the
        # bottom so the golden shows both the row chip and the detail row.
        pane.action_scroll_to_bottom()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "config_center_plugins_tab_commands_120x40",
            title="ACE SASE Admin Center — Updates tab (plugin commands)",
        )
