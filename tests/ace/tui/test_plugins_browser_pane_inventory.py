"""Widget-level tests for the merged Updates list."""

from __future__ import annotations

import io

import pytest
from rich.console import Console
from textual.widgets import OptionList

from sase.ace.testing import AcePage
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.config_center_session import AdminCenterSessionState
from sase.ace.tui.modals.plugins_browser_pane import PluginsBrowserPane
from sase.plugins.catalog import PluginCatalog
from sase.plugins.installed import InstalledInfo
from sase.plugins.latest import LatestInfo
from tests.ace.tui._plugins_browser_pane_helpers import (
    _NOW,
    _agent_cli_statuses,
    _catalog,
    _entry,
    _highlight_row,
    _not_uv_tool,
    _open_plugins_pane,
    _option_labels,
    _patch_catalog,
    _patch_other_panes,
    _uv_tool,
)


def _option_ids(pane: PluginsBrowserPane) -> list[str]:
    option_list = pane.query_one("#updates-list", OptionList)
    return [
        str(option_list.get_option_at_index(index).id)
        for index in range(option_list.option_count)
        if option_list.get_option_at_index(index).id is not None
    ]


async def test_merged_list_shows_every_kind_once_under_group_banners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        labels = _option_labels(pane)
        ids = _option_ids(pane)
        assert [
            option_id for option_id in ids if option_id.startswith("__header__")
        ] == [
            "__header__sase",
            "__header__gap-sase",
            "__header__group-plugins",
            "__header__plugins-builtin",
            "__header__plugins-community",
            "__header__gap-plugins",
            "__header__agent-clis",
        ]
        banner_labels = {
            option_id: labels[index]
            for index, option_id in enumerate(ids)
            if option_id
            in {
                "__header__sase",
                "__header__group-plugins",
                "__header__agent-clis",
            }
        }
        assert banner_labels["__header__sase"] == "▍ SASE · 2"
        assert banner_labels["__header__group-plugins"].startswith("▍ Plugins · 4")
        assert banner_labels["__header__agent-clis"].startswith("▍ Agent CLIs ·")
        assert "Built-in" in labels
        assert "Community" in labels
        item_ids = [
            option_id for option_id in ids if option_id.startswith("updates-row__")
        ]
        assert item_ids.count("updates-row__core:sase") == 1
        assert item_ids.count("updates-row__plugin:github") == 1
        assert item_ids.count("updates-row__cli:claude") == 1
        assert len(item_ids) == len(set(item_ids))


async def test_merged_list_holds_installed_and_not_installed_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        ids = _option_ids(pane)
        assert "updates-row__plugin:nvim" in ids
        assert "updates-row__plugin:github" in ids
        assert "updates-row__cli:codex" in ids
        assert not pane.query("#updates-scopes")


async def test_brackets_move_between_groups_and_wrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        modal = pane.app.screen
        assert isinstance(modal, ConfigCenterModal)
        assert modal._active_tab == "updates"
        option_list = pane.query_one("#updates-list", OptionList)
        option_list.focus()
        _highlight_row(pane, "core:sase")
        await page.press("right_square_bracket")
        current = option_list.get_option_at_index(option_list.highlighted)
        assert current.id == "updates-row__plugin:github"
        await page.press("left_square_bracket")
        current = option_list.get_option_at_index(option_list.highlighted)
        assert current.id == "updates-row__core:sase"
        await page.press("left_square_bracket")
        current = option_list.get_option_at_index(option_list.highlighted)
        assert current.id == "updates-row__cli:claude"
        await page.press("right_square_bracket")
        current = option_list.get_option_at_index(option_list.highlighted)
        assert current.id == "updates-row__core:sase"
        assert pane.query_one("#updates-list", OptionList).has_focus
        assert modal._active_tab == "updates"


async def test_filtered_group_has_only_its_banner_and_visible_update_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        pane._filter_text = "github"
        pane._apply_filter()
        ids = _option_ids(pane)
        assert [
            option_id for option_id in ids if option_id.startswith("__header__")
        ] == [
            "__header__group-plugins",
        ]
        labels = _option_labels(pane)
        banner = labels[ids.index("__header__group-plugins")]
        assert banner == "▍ Plugins · 1 · ↑ 1"
        assert "Built-in" not in labels
        assert "Community" not in labels

        pane._filter_text = "acme"
        pane._apply_filter()
        ids = _option_ids(pane)
        assert [
            option_id for option_id in ids if option_id.startswith("__header__")
        ] == [
            "__header__group-plugins",
            "__header__plugins-community",
        ]


async def test_failed_source_without_visible_updates_is_named_on_banner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        error="catalog request failed",
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        pane._filter_text = "nvim"
        pane._apply_filter()
        ids = _option_ids(pane)
        labels = _option_labels(pane)
        banner = labels[ids.index("__header__group-plugins")]
        assert banner == "▍ Plugins · 1 · check failed"


async def test_group_actions_noop_for_one_group_and_during_jump(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        option_list = pane.query_one("#updates-list", OptionList)
        pane._filter_text = "github"
        pane._apply_filter()
        _highlight_row(pane, "plugin:github")
        before = option_list.highlighted
        pane.action_prev_group()
        pane.action_next_group()
        assert option_list.highlighted == before

        pane._filter_text = ""
        pane._apply_filter()
        pane.action_jump_to_entry()
        assert pane.jump_mode_active
        before = option_list.highlighted
        pane.action_next_group()
        pane.action_prev_group()
        assert option_list.highlighted == before
        assert pane.jump_mode_active
        await page.press("right_square_bracket")
        assert not pane.jump_mode_active
        assert option_list.highlighted == before


async def test_one_filter_matches_core_plugin_and_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    plugin = _entry("github", owner="sase-org", topics=("needle-dist", "sase--plugin"))
    catalog = PluginCatalog(
        fetched_at=_NOW, entries=(plugin,), from_cache=True, stale=False
    )
    from sase.agent_clis.models import AgentCliStatus, InstallMethod
    from sase.uv_tool.versions import CorePackageVersion, CoreVersions

    core = CoreVersions(
        packages=(
            CorePackageVersion(
                name="sase",
                distribution_name="needle-dist",
                installed_version="1.0.0",
                latest_version="1.0.0",
                latest_checked=True,
                update_available=False,
            ),
        )
    )
    cli = AgentCliStatus(
        name="claude",
        display_name="Claude Code",
        binary="needle-dist",
        executable="/bin/claude",
        installed_version="1.0.0",
        latest_version="1.0.0",
        install_method=InstallMethod.SELF_MANAGED,
        update_available=False,
        docs_url=None,
        install_hint="install",
        self_update_argv=("update",),
    )
    _patch_catalog(
        monkeypatch,
        catalog=catalog,
        core_versions=core,
        agent_cli_statuses=(cli,),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        pane._filter_text = "needle-dist"
        pane._apply_filter()
        keys = [row.key for _header, _style, rows in pane._grouped for row in rows]
        assert keys == ["core:sase", "plugin:github", "cli:claude"]


async def test_inventory_rows_stay_one_line_across_filter_and_width_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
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
    fillers = tuple(
        _entry(
            f"filler-{index:02}",
            owner="acme-corp",
            latest=LatestInfo(checked=True, version="1.0.0", source="index"),
        )
        for index in range(30)
    )
    catalog = PluginCatalog(
        fetched_at=_NOW,
        entries=(spotify, bob, *fillers),
        from_cache=True,
        stale=False,
    )
    _patch_catalog(
        monkeypatch,
        catalog=catalog,
        agent_cli_statuses=(),
        uv_tool=_uv_tool(),
    )

    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        option_list = pane.query_one("#updates-list", OptionList)
        await page.pause()
        assert option_list.virtual_size.height == option_list.option_count
        assert (
            option_list.virtual_size.height
            > option_list.scrollable_content_region.height
        )

        pane._filter_text = "spotify"
        pane._apply_filter()
        await page.pause()
        assert option_list.virtual_size.height == option_list.option_count
        assert (
            option_list.virtual_size.height
            <= option_list.scrollable_content_region.height
        )

        pane._filter_text = ""
        pane._apply_filter()
        await page.pause()
        assert option_list.virtual_size.height == option_list.option_count
        assert (
            option_list.virtual_size.height
            > option_list.scrollable_content_region.height
        )

        _highlight_row(pane, "plugin:filler-00")
        pane.action_toggle_mark()
        _highlight_row(pane, "plugin:bob")
        await page.wait_for(lambda _state: pane._detail_key == "plugin:bob")
        option_list.focus()
        expected_marked = set(pane._marked)
        expected_option_id = option_list.highlighted_option.id

        def row_line(key: str) -> str:
            option_index = pane._row_option_index[key]
            option_list._update_lines()
            line_index = option_list._line_cache.index_to_line[option_index]
            return option_list.render_line(line_index).text

        def detail_text() -> str:
            console = Console(file=io.StringIO(), width=180, no_color=True)
            console.print(pane._detail_renderable(bob))
            return console.file.getvalue()  # type: ignore[attr-defined]

        before_line = row_line("plugin:bob")
        assert "bobs-org/sase-bob" in before_line
        assert "g625f440" in before_line and "g9c7c999" in before_line
        full_detail = detail_text()
        assert bob_installed in full_detail and bob_latest in full_detail
        assert "❯ sase bob" in full_detail

        option_list.styles.width = 38
        await page.pause()
        assert option_list.virtual_size.height == option_list.option_count
        assert option_list.highlighted_option.id == expected_option_id
        assert option_list.has_focus
        assert pane._marked == expected_marked
        assert pane._detail_key == "plugin:bob"
        narrow_line = row_line("plugin:bob")
        assert len(narrow_line) <= option_list.scrollable_content_region.width
        assert detail_text() == full_detail

        option_list.styles.width = "100%"
        await page.pause()
        assert option_list.virtual_size.height == option_list.option_count
        assert option_list.highlighted_option.id == expected_option_id
        assert option_list.has_focus
        assert pane._marked == expected_marked
        assert pane._detail_key == "plugin:bob"
        assert "g625f440" in row_line("plugin:bob")
        assert detail_text() == full_detail


async def test_cursor_survives_refresh_and_filter_by_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        _highlight_row(pane, "plugin:telegram")
        pane._record_bookmark("plugin:telegram")
        pane.action_refresh()
        await page.wait_for(lambda _s: not pane._loading)
        assert pane._session_state.rows.identity == "plugin:telegram"

        pane._filter_text = "telegram"
        pane._apply_filter()
        assert pane._session_state.rows.identity == "plugin:telegram"

        pane._filter_text = ""
        pane._apply_filter()
        option_list = pane.query_one("#updates-list", OptionList)
        highlighted = option_list.get_option_at_index(option_list.highlighted)
        assert highlighted.id == "updates-row__plugin:telegram"


async def test_empty_identity_open_lands_on_first_outdated_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    state = AdminCenterSessionState()
    async with AcePage() as page:
        modal = ConfigCenterModal(initial_tab="updates", session_state=state)
        page.app.push_screen(modal)
        await page.expect_modal("ConfigCenterModal")
        await page.wait_for(lambda _s: bool(modal.query("#updates")))
        pane = modal.query_one("#updates", PluginsBrowserPane)
        await page.wait_for(lambda _s: not pane._loading)
        option_list = pane.query_one("#updates-list", OptionList)
        highlighted = option_list.get_option_at_index(option_list.highlighted)
        assert highlighted.id == "updates-row__plugin:github"


async def test_check_action_follows_highlighted_row_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        _highlight_row(pane, "plugin:github")
        assert pane.check_action("update", ()) is True
        assert pane.check_action("uninstall", ()) is True
        assert pane.check_action("toggle_install_mark", ()) is False
        assert pane.check_action("toggle_history_scope", ()) is False

        _highlight_row(pane, "plugin:nvim")
        assert pane.check_action("toggle_install_mark", ()) is True
        assert pane.check_action("update", ()) is False
        assert pane.check_action("uninstall", ()) is False

        _highlight_row(pane, "cli:claude")
        assert pane.check_action("toggle_history_scope", ()) is True
        assert pane.check_action("uninstall", ()) is False

        _highlight_row(pane, "core:sase")
        assert pane.check_action("update", ()) is False
        assert pane.check_action("uninstall", ()) is False
        assert pane.check_action("toggle_history_scope", ()) is False


async def test_check_action_withdraws_plugin_verbs_when_not_uv_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        uv_tool=_not_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        _highlight_row(pane, "plugin:nvim")
        assert pane.check_action("install", ()) is False
        assert pane.check_action("toggle_install_mark", ()) is False
        _highlight_row(pane, "plugin:github")
        assert pane.check_action("update", ()) is False
        assert pane.check_action("uninstall", ()) is False


async def test_install_mark_survives_filter_hiding_marked_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(monkeypatch, catalog=_catalog(), uv_tool=_uv_tool())
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        _highlight_row(pane, "plugin:nvim")
        pane.action_toggle_install_mark()
        assert "plugin:nvim" in pane._marked
        pane._filter_text = "zzz-no-such-row"
        pane._apply_filter()
        assert "plugin:nvim" in pane._marked
        pane._filter_text = ""
        pane._apply_filter()
        assert "plugin:nvim" in pane._marked
        option_list = pane.query_one("#updates-list", OptionList)
        nvim_index = pane._row_option_index["plugin:nvim"]
        prompt = option_list.get_option_at_index(nvim_index).prompt
        assert "[✓]" in (prompt.plain if hasattr(prompt, "plain") else str(prompt))


async def test_filter_miss_everywhere_keeps_generic_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(
        monkeypatch,
        catalog=_catalog(),
        agent_cli_statuses=_agent_cli_statuses(),
        uv_tool=_uv_tool(),
    )
    async with AcePage() as page:
        pane = await _open_plugins_pane(page)
        pane._filter_text = "zzz-no-such-row"
        pane._apply_filter()
        assert pane._status_message() == "Nothing matches the current filter."
