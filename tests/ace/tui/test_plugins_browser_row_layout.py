"""Pure width-fitting tests for the Updates inventory row visual."""

from __future__ import annotations

import unicodedata
from dataclasses import replace

import pytest
from rich.text import Text

from sase.ace.tui.modals.plugins_browser_row_layout import (
    PluginsBrowserRowVisual,
    build_row_layout,
    fit_row_layout,
    normalize_display_text,
)
from sase.ace.tui.modals.plugins_browser_rows import (
    UpdateRow,
    build_plugin_row,
    build_update_rows,
)
from sase.ace.tui.modals.plugins_browser_loading import PluginsLoadResult
from sase.agent_clis.operations import plan_agent_cli_updates
from sase.plugins.declared_commands import DeclaredCommands
from sase.plugins.installed import InstalledInfo
from sase.plugins.latest import LatestInfo
from tests.ace.tui._plugins_browser_rows_helpers import (
    _core_package,
    _entry,
    _installable_cli_status,
    _load_result,
    _ready_cli_status,
)


SPOTIFY_INSTALLED = "0.1.1+untagged.g2221a35d9"
BOB_INSTALLED = "0.1.0+untagged.g625f4402b"
BOB_LATEST = "0.1.0+untagged.g9c7c999cf"


def _spotify_row() -> UpdateRow:
    entry = _entry(
        "spotify",
        installed=InstalledInfo(
            installed=True,
            version=SPOTIFY_INSTALLED,
            commands=("spotify",),
        ),
        latest=LatestInfo(
            checked=True,
            source="editable",
            current_version=SPOTIFY_INSTALLED,
            version=SPOTIFY_INSTALLED,
            state="current",
        ),
    )
    return build_plugin_row(entry, blocked=False)


def _bob_row() -> UpdateRow:
    entry = _entry(
        "bob",
        owner="bobs-org",
        installed=InstalledInfo(
            installed=True,
            version=BOB_INSTALLED,
            commands=("bob",),
        ),
        latest=LatestInfo(
            checked=True,
            source="editable",
            current_version=BOB_INSTALLED,
            version=BOB_LATEST,
            update_available=True,
            state="update_available",
        ),
    )
    return build_plugin_row(entry, blocked=False)


def _layout(
    row: UpdateRow,
    *,
    marked: bool = False,
    verbose: bool = False,
    cli_not_on_path: bool = False,
    declared_preview: DeclaredCommands | None = None,
    jump_hint: str | None = None,
):
    return build_row_layout(
        row,
        marked=marked,
        verbose=verbose,
        cli_not_on_path=cli_not_on_path,
        declared_preview=declared_preview,
        jump_hint=jump_hint,
    )


def test_reference_rows_fit_at_52_cells_and_retain_priority_fields() -> None:
    spotify = _layout(_spotify_row())
    bob = _layout(_bob_row())

    spotify_line = fit_row_layout(spotify, 52)
    assert spotify_line.plain == ("    ● spotify  v0.1.1…g2221a35  dev  ❯ sase spotify")
    assert spotify_line.cell_len <= 52

    bob_line = fit_row_layout(bob, 52)
    assert bob_line.plain == ("    ● bobs-org/sase-bob  g625f440 → g9c7c999  dev  ↑")
    assert "❯ sase bob" not in bob_line.plain
    assert "g625f440" in bob_line.plain and "g9c7c999" in bob_line.plain
    assert bob_line.cell_len <= 52


def test_full_form_restores_at_exact_fit_and_one_cell_less_fits() -> None:
    layout = _layout(_bob_row())
    full = layout.full_text
    exact = fit_row_layout(layout, full.cell_len)
    short = fit_row_layout(layout, full.cell_len - 1)

    assert exact.plain == full.plain
    assert exact.spans == full.spans
    assert short.plain != full.plain
    assert short.cell_len <= full.cell_len - 1
    assert "↑" in short.plain
    assert _spotify_row().version_label in _layout(_spotify_row()).full_text.plain


def test_display_normalization_removes_line_breaks_without_collapsing_spacing() -> None:
    assert normalize_display_text("owner/\nrepo\tname") == "owner/ repo name"
    assert normalize_display_text("v1  dev") == "v1  dev"


@pytest.mark.parametrize("row_factory", [_spotify_row, _bob_row])
def test_every_width_paints_one_line_inside_its_cell_budget(row_factory) -> None:
    layout = _layout(row_factory())
    full = layout.full_text

    assert fit_row_layout(layout, 0).plain == ""
    for width in range(1, full.cell_len + 1):
        line = fit_row_layout(layout, width)
        assert "\n" not in line.plain
        assert line.cell_len <= width
        assert line.plain
    assert fit_row_layout(layout, full.cell_len).plain == full.plain


def test_editable_core_and_plugin_versions_keep_build_identity() -> None:
    core = _core_package(
        installed_version="2.4.0+untagged.g123456789",
        latest_version="2.4.0+untagged.g123456789",
        install_type="editable",
    )
    rows = build_update_rows(
        _load_result(core_versions=replace_core_versions(core)),
        uv_tool=None,
        offline=False,
        plan_fn=plan_agent_cli_updates,
    )
    core_layout = _layout(rows[0])
    assert "v2.4.0…g1234567" in fit_row_layout(core_layout, 40).plain

    spotify = _layout(_spotify_row())
    compact = fit_row_layout(spotify, 52)
    assert "v0.1.1…g2221a35" in compact.plain
    assert "+untagged" not in compact.plain


def replace_core_versions(package):
    from sase.uv_tool.versions import CoreVersions

    return CoreVersions(packages=(package,))


def test_colliding_commit_prefixes_extend_until_they_are_distinct() -> None:
    left = "1.0.0+untagged.gabcdef012345"
    right = "1.0.0+untagged.gabcdef0fedcb"
    entry = _entry(
        "collision",
        installed=InstalledInfo(installed=True, version=left),
        latest=LatestInfo(
            checked=True,
            source="editable",
            current_version=left,
            version=right,
            update_available=True,
            state="update_available",
        ),
    )
    line = fit_row_layout(_layout(build_plugin_row(entry, blocked=False)), 70)
    assert "gabcdef01 → gabcdef0f" in line.plain


def test_dirty_git_build_state_survives_compaction() -> None:
    old = "1.0.0+untagged.g123456789.dirty"
    new = "1.0.0+untagged.g987654321.dirty"
    entry = _entry(
        "dirty",
        installed=InstalledInfo(installed=True, version=old),
        latest=LatestInfo(
            checked=True,
            source="editable",
            current_version=old,
            version=new,
            update_available=True,
            state="update_available",
        ),
    )
    line = fit_row_layout(
        build_row_layout(
            build_plugin_row(entry, blocked=False),
            marked=False,
            verbose=False,
            cli_not_on_path=False,
            declared_preview=None,
            jump_hint=None,
        ),
        60,
    )
    assert "g1234567.dirty → g9876543.dirty" in line.plain


def test_mixed_width_and_combining_names_are_cut_at_cluster_boundaries() -> None:
    row = replace(_spotify_row(), label="owner/漢字e\u0301repo")
    layout = _layout(row)
    for width in range(1, 24):
        text = fit_row_layout(layout, width)
        assert text.cell_len <= width
        for index, char in enumerate(text.plain):
            if unicodedata.combining(char):
                assert index > 0
                assert not text.plain[index - 1].isspace()
    name = fit_row_layout(layout, 16).plain
    assert "repo" in name or "…" in name


def test_multiple_commands_and_declared_previews_are_whole_styled_chips() -> None:
    installed = replace(
        _spotify_row().payload,
        installed=InstalledInfo(
            installed=True,
            version=SPOTIFY_INSTALLED,
            commands=("first", "second", "third"),
        ),
    )
    installed_layout = _layout(build_plugin_row(installed, blocked=False))
    full = installed_layout.full_text
    assert all(f"❯ sase {name}" in full.plain for name in ("first", "second", "third"))
    for width in range(30, full.cell_len):
        fitted = fit_row_layout(installed_layout, width)
        if "❯ sase " in fitted.plain:
            assert any(
                fitted.plain.endswith(f"❯ sase {name}")
                for name in ("first", "second", "third")
            )
        assert fitted.cell_len <= width

    uninstalled = replace(installed, installed=InstalledInfo.not_installed())
    preview = DeclaredCommands(
        status="declared", names=("preview-one", "preview-two"), source="pyproject"
    )
    preview_layout = _layout(
        build_plugin_row(uninstalled, blocked=False), declared_preview=preview
    )
    assert "❯ sase preview-one" in preview_layout.full_text.plain
    assert "❯ sase preview-two" in preview_layout.full_text.plain
    assert any("dim" in str(span.style) for span in preview_layout.full_text.spans)


def test_marks_hints_verbose_fields_and_styles_survive_the_full_prompt() -> None:
    layout = _layout(_spotify_row(), marked=True, verbose=True, jump_hint="AB")
    full = layout.full_text
    assert full.plain.startswith("[AB] [✓] ● spotify")
    assert "★3" in full.plain and "2026-06-01" in full.plain
    assert "bold #FFFF00" in {str(span.style) for span in full.spans}
    assert "bold #00D700" in {str(span.style) for span in full.spans}
    assert fit_row_layout(layout, full.cell_len).plain == full.plain

    shortened = fit_row_layout(layout, 52)
    assert "2026-06-01" not in shortened.plain
    assert "[✓]" in shortened.plain
    narrower = fit_row_layout(layout, 40)
    assert "★3" not in narrower.plain


def test_cli_route_and_path_warning_outlive_redundant_optional_fields() -> None:
    row = build_update_rows(
        _load_result(agent_cli_statuses=(_installable_cli_status(route="npm"),)),
        uv_tool=None,
        offline=False,
        plan_fn=plan_agent_cli_updates,
    )[0]
    layout = _layout(row, cli_not_on_path=True)
    assert "[npm]" in fit_row_layout(layout, 26).plain
    assert "⚠" in fit_row_layout(layout, 30).plain
    assert "not on PATH" in layout.full_text.plain

    installed_cli = build_update_rows(
        _load_result(agent_cli_statuses=(_ready_cli_status(),)),
        uv_tool=None,
        offline=False,
        plan_fn=plan_agent_cli_updates,
    )[0]
    installed = _layout(installed_cli)
    compact = fit_row_layout(installed, 40)
    assert "↑" in compact.plain
    assert "[self managed]" not in compact.plain or compact.plain.index(
        "↑"
    ) < compact.plain.index("[self managed]")


def test_row_visual_exposes_full_plain_form_and_fixed_height() -> None:
    layout = _layout(_spotify_row())
    visual = PluginsBrowserRowVisual(layout)
    assert visual.plain == layout.full_text.plain
    assert visual.get_height({}, 1) == 1
    assert visual.get_optimal_width({}, 1) == layout.full_text.cell_len
