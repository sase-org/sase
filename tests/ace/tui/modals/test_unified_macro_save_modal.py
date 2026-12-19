"""Behavior of the one-screen macro/snippet save panel."""

from __future__ import annotations

from pathlib import Path

from textual.app import App, ComposeResult
from textual.widgets import Input, Label, OptionList, Static

from textual.containers import Horizontal

from sase.ace.tui.modals.snippet_scope_toggle import SnippetScopeToggle
from sase.ace.tui.modals.unified_macro_save_modal import (
    UnifiedSaveLocation,
    UnifiedMacroSaveModal,
    UnifiedMacroSaveResult,
)
from sase.ace.tui.modals.macro_location_modal import MacroLocation
from sase.macro.prompt_frontmatter import PromptFrontmatter
from sase.macro.save import SaveTargetFormat


class _ModalApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def compose(self) -> ComposeResult:
        yield Static("")


def _row(
    path: Path,
    *,
    names: frozenset[str] = frozenset(),
    location_type: str = "directory",
    label: str = "Test",
    precedence: int = 0,
    disabled_reason: str | None = None,
    namespace: str | None = None,
    is_skill_destination: bool = False,
    skill_project: str | None = None,
) -> UnifiedSaveLocation:
    return UnifiedSaveLocation(
        location=MacroLocation(label, str(path), location_type),  # type: ignore[arg-type]
        group="Config files" if location_type == "config" else "CWD directories",
        display_path=str(path),
        names=names,
        precedence=precedence,
        disabled_reason=disabled_reason,
        namespace=namespace,
        is_skill_destination=is_skill_destination,
        skill_project=skill_project,
    )


async def test_collision_requires_armed_second_enter(tmp_path: Path) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    path = directory / "review.md"
    path.write_text("old definition", encoding="utf-8")
    results: list[UnifiedMacroSaveResult | None] = []
    app = _ModalApp()

    async with app.run_test(size=(110, 38)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory, names=frozenset({"review"}))],
                initial_name="review",
                body="new definition",
            ),
            results.append,
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        await pilot.press("enter")
        await pilot.pause()
        assert results == []
        assert modal._armed_identity is not None
        assert (
            "Press Enter again"
            in modal.query_one("#unified-save-verdict", Static).render().plain
        )
        modal._armed_at = 0.0
        await pilot.press("enter")
        await pilot.pause()

    result = results[0]
    assert result is not None
    assert result.exists
    assert result.path == str(path)
    assert result.target_format is SaveTargetFormat.MARKDOWN


async def test_arrow_navigation_keeps_name_focus_and_disarms(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    app = _ModalApp()
    async with app.run_test(size=(100, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(first, names=frozenset({"review"})), _row(second)],
                initial_name="review",
                body="body",
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        await pilot.press("enter")
        modal._armed_at = 0.0
        await pilot.press("down")
        await pilot.pause()
        assert modal._selected_location_path() == str(second)
        assert modal._armed_identity is None
        assert modal.query_one("#unified-save-name", Input).has_focus


async def test_invalid_name_enter_is_inert(tmp_path: Path) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    results: list[UnifiedMacroSaveResult | None] = []
    app = _ModalApp()
    async with app.run_test(size=(100, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)], initial_name="#bad name", body="body"
            ),
            results.append,
        )
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        assert (
            "Invalid name"
            in modal.query_one("#unified-save-verdict", Static).render().plain
        )
        assert results == []


async def test_description_and_typed_name_drive_exact_markdown_draft(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    app = _ModalApp()
    async with app.run_test(size=(100, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                initial_name="ns/foo",
                frontmatter=PromptFrontmatter(name="old", description="old desc"),
                body="review this",
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        modal.query_one("#unified-save-description", Input).value = "new desc"
        await pilot.pause()
        row = modal._selected_row()
        assert row is not None
        assert modal._draft_text(row, "ns/foo") == (
            "---\nname: ns/foo\ndescription: new desc\n---\n\nreview this\n"
        )


async def test_ctrl_x_toggles_in_screen_snippet_mode(tmp_path: Path) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    config = tmp_path / "sase.yml"
    config.write_text("snippets: {}\n", encoding="utf-8")
    results: list[UnifiedMacroSaveResult | None] = []
    app = _ModalApp()
    async with app.run_test(size=(105, 36)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[_row(config, location_type="config")],
                body="all panes",
                snippet_body="active pane",
                pane_count=3,
            ),
            results.append,
        )
        await pilot.pause()
        await pilot.press("ctrl+x", "r", "e", "v", "i", "e", "w", "enter")
        await pilot.pause()

    result = results[0]
    assert result is not None
    assert result.mode == "snippet"
    assert result.name == "review"
    assert result.path == str(config)
    assert result.scope == "global"


async def test_snippet_result_preserves_logical_and_physical_targets(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    logical = tmp_path / "home" / ".config" / "snipstop" / "snippets.yml"
    source = tmp_path / "chezmoi" / "dot_config" / "snipstop" / "snippets.yml"
    row = UnifiedSaveLocation(
        location=MacroLocation("User snippets.yml", str(source), "config"),
        group="Config files",
        display_path="~/.config/snipstop/snippets.yml",
        names=frozenset(),
        source_digest="empty-config-digest",
        read_path=str(logical),
        apply_target=str(logical),
        via_chezmoi=True,
    )
    results: list[UnifiedMacroSaveResult | None] = []
    app = _ModalApp()

    async with app.run_test(size=(105, 36)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[row],
                snippet_body="active pane",
            ),
            results.append,
        )
        await pilot.pause()
        await pilot.press("ctrl+x", "t", "o", "d", "o", "enter")
        await pilot.pause()

    result = results[0]
    assert result is not None
    assert result.path == str(source)
    assert result.read_path == str(logical)
    assert result.apply_target == str(logical)
    assert result.via_chezmoi is True


async def test_preferred_snippet_path_wins_over_other_selectable_locations(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    first = tmp_path / "first.yml"
    first.write_text("snippets: {}\n", encoding="utf-8")
    preferred = tmp_path / "preferred.yml"
    preferred.write_text("snippets: {}\n", encoding="utf-8")
    app = _ModalApp()

    async with app.run_test(size=(105, 36)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[
                    _row(first, location_type="config", precedence=0),
                    _row(preferred, location_type="config", precedence=1),
                ],
                preferred_snippet_path=str(preferred),
            )
        )
        await pilot.pause()
        await pilot.press("ctrl+x")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        assert modal._selected_location_path() == str(preferred)


async def test_preferred_snippet_path_wins_over_last_used(tmp_path: Path) -> None:
    last_used_path = tmp_path / "last_used.yml"
    last_used_path.write_text("snippets: {}\n", encoding="utf-8")
    preferred = tmp_path / "preferred.yml"
    preferred.write_text("snippets: {}\n", encoding="utf-8")
    directory = tmp_path / "macros"
    directory.mkdir()
    app = _ModalApp()

    async with app.run_test(size=(105, 36)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[
                    _row(last_used_path, location_type="config", precedence=0),
                    _row(preferred, location_type="config", precedence=1),
                ],
                preferred_snippet_path=str(preferred),
                last_used={"snippet": str(last_used_path)},
            )
        )
        await pilot.pause()
        await pilot.press("ctrl+x")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        assert modal._selected_location_path() == str(preferred)


async def test_non_selectable_preferred_snippet_path_falls_back_to_last_used(
    tmp_path: Path,
) -> None:
    last_used_path = tmp_path / "last_used.yml"
    last_used_path.write_text("snippets: {}\n", encoding="utf-8")
    preferred = tmp_path / "preferred.yml"
    preferred.write_text("snippets: {}\n", encoding="utf-8")
    directory = tmp_path / "macros"
    directory.mkdir()
    app = _ModalApp()

    async with app.run_test(size=(105, 36)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[
                    _row(last_used_path, location_type="config", precedence=0),
                    _row(
                        preferred,
                        location_type="config",
                        precedence=1,
                        disabled_reason="read-only",
                    ),
                ],
                preferred_snippet_path=str(preferred),
                last_used={"snippet": str(last_used_path)},
            )
        )
        await pilot.pause()
        await pilot.press("ctrl+x")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        assert modal._selected_location_path() == str(last_used_path)


async def test_snippet_mode_renders_configured_path_fallback_reason(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    default = tmp_path / "sase.yml"
    default.write_text("snippets: {}\n", encoding="utf-8")
    app = _ModalApp()

    async with app.run_test(size=(105, 36)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[_row(default, location_type="config")],
                preferred_snippet_path=str(default),
                preferred_snippet_fallback_reason="must be a .yml or .yaml file",
            )
        )
        await pilot.pause()
        await pilot.press("ctrl+x")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        locations = modal.query_one("#unified-save-locations", OptionList)
        rendered = "\n".join(
            getattr(option.prompt, "plain", str(option.prompt))
            for option in locations.options
        )
        assert "configured path unusable: must be a .yml or .yaml file" in rendered


async def test_ctrl_x_wins_over_input_cut_and_works_from_every_field(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    config = tmp_path / "sase.yml"
    config.write_text("snippets: {}\n", encoding="utf-8")
    app = _ModalApp()

    async with app.run_test(size=(105, 36)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[_row(config, location_type="config")],
                initial_name="macro_name",
                frontmatter=PromptFrontmatter(description="keep this description"),
                body="all panes",
                snippet_body="active pane",
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        name = modal.query_one("#unified-save-name", Input)
        description = modal.query_one("#unified-save-description", Input)

        # The base Input binds Ctrl+X to cut. The modal must intercept it first,
        # preserving selected text as the macro-mode name.
        name.select_all()
        await pilot.press("ctrl+x")
        assert modal._mode == "snippet"
        await pilot.press("s", "n", "i", "p")
        assert name.value == "snip"

        # Ctrl+T is retired only in this modal and must not change save mode.
        await pilot.press("ctrl+t")
        assert modal._mode == "snippet"
        assert name.value == "snip"

        await pilot.press("ctrl+x")
        assert modal._mode == "macro"
        assert name.value == "macro_name"

        # Description input selection is likewise preserved across the toggle.
        description.focus()
        description.select_all()
        await pilot.press("ctrl+x", "ctrl+x")
        assert modal._mode == "macro"
        assert description.value == "keep this description"

        # The same screen-level chord works when the destination list has focus.
        modal.query_one("#unified-save-locations", OptionList).focus()
        await pilot.press("ctrl+x")
        assert modal._mode == "snippet"
        assert name.value == "snip"


async def test_config_target_returns_entry_name(tmp_path: Path) -> None:
    config = tmp_path / "sase.yml"
    config.write_text("macros: {}\n", encoding="utf-8")
    results: list[UnifiedMacroSaveResult | None] = []
    app = _ModalApp()
    async with app.run_test(size=(100, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(config, location_type="config")],
                initial_name="review",
                body="body",
            ),
            results.append,
        )
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    result = results[0]
    assert result is not None
    assert result.target_format is SaveTargetFormat.CONFIG
    assert result.entry_name == "review"


async def test_project_local_target_preserves_full_typed_callable_name(
    tmp_path: Path,
) -> None:
    directory = tmp_path / ".macros"
    directory.mkdir()
    results: list[UnifiedMacroSaveResult | None] = []
    app = _ModalApp()
    async with app.run_test(size=(100, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory, namespace="project")],
                initial_name="project/ns/foo",
                frontmatter=PromptFrontmatter(name="stale"),
                body="body",
            ),
            results.append,
        )
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    result = results[0]
    assert result is not None
    assert result.name == "project/ns/foo"
    assert result.path == str(directory / "ns_foo.md")
    assert result.frontmatter.name == "ns/foo"


async def test_project_local_target_rejects_missing_namespace(tmp_path: Path) -> None:
    directory = tmp_path / ".macros"
    directory.mkdir()
    app = _ModalApp()
    async with app.run_test(size=(100, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory, namespace="project")],
                initial_name="foo",
                body="body",
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        assert (
            "must start with project/"
            in modal.query_one("#unified-save-verdict", Static).render().plain
        )


async def test_skill_destination_verdict_shows_both_names(tmp_path: Path) -> None:
    directory = tmp_path / "skills"
    directory.mkdir()
    app = _ModalApp()
    async with app.run_test(size=(110, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory, is_skill_destination=True)],
                initial_name="foo",
                frontmatter=PromptFrontmatter(skill=True),
                body="body",
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        verdict = modal.query_one("#unified-save-verdict", Static).render().plain
        title = modal.query_one("#unified-save-title", Label).render().plain

    # The panel never implies a skill answers to ``#foo``.
    assert "#skill/foo · /foo" in verdict
    assert "Save draft as skill" in title


async def test_project_skill_destination_verdict_is_project_qualified(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "skills"
    directory.mkdir()
    app = _ModalApp()
    async with app.run_test(size=(110, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory, is_skill_destination=True, skill_project="app")],
                initial_name="foo",
                frontmatter=PromptFrontmatter(skill=True),
                body="body",
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        verdict = modal.query_one("#unified-save-verdict", Static).render().plain

    assert "#app/skill/foo · /foo" in verdict


async def test_shadowed_destination_has_truthful_warning(tmp_path: Path) -> None:
    high = tmp_path / "high"
    low = tmp_path / "low"
    high.mkdir()
    low.mkdir()
    app = _ModalApp()
    async with app.run_test(size=(100, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [
                    _row(high, names=frozenset({"review"}), precedence=0),
                    _row(low, precedence=10),
                ],
                initial_name="review",
                body="body",
                last_used={"macro": str(low)},
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        verdict = modal.query_one("#unified-save-verdict", Static).render().plain
        assert "will be shadowed by" in verdict
        assert str(high) in verdict


async def test_no_writable_locations_state(tmp_path: Path) -> None:
    app = _ModalApp()
    async with app.run_test(size=(100, 35)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(tmp_path, disabled_reason="read-only")],
                initial_name="review",
                body="body",
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        assert (
            "No writable destinations"
            in modal.query_one("#unified-save-verdict", Static).render().plain
        )


async def test_macro_mode_hides_scope_and_keeps_description(tmp_path: Path) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    app = _ModalApp()
    async with app.run_test(size=(110, 40)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[_row(tmp_path / "sase.yml", location_type="config")],
                initial_name="review",
                body="review this",
                snippet_body="Hello #{name}$0",
            )
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        assert modal.query_one("#unified-save-scope-row", Horizontal).display is False
        assert (
            modal.query_one("#unified-save-description-row", Horizontal).display is True
        )
        assert modal.query_one("#unified-save-badge", Static).display is False


async def test_snippet_mode_scope_infers_until_overridden(tmp_path: Path) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    config = tmp_path / "sase.yml"
    config.write_text("snippets: {}\n", encoding="utf-8")
    results: list[UnifiedMacroSaveResult | None] = []
    app = _ModalApp()
    async with app.run_test(size=(110, 40)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[_row(config, location_type="config")],
                body="review this",
                snippet_body="Hello #{name}$0",
            ),
            results.append,
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, UnifiedMacroSaveModal)
        await pilot.press("ctrl+x")
        await pilot.pause()
        assert modal.query_one("#unified-save-scope-row", Horizontal).display is True
        assert (
            modal.query_one("#unified-save-description-row", Horizontal).display
            is False
        )
        toggle = modal.query_one("#unified-save-scope", SnippetScopeToggle)
        assert toggle.scope == "sase"
        assert toggle.overridden is False
        toggle.action_cycle_scope()
        assert toggle.scope == "global"
        assert toggle.overridden is True
        await pilot.press("g", "r", "e", "e", "t", "enter")
        await pilot.pause()

    result = results[0]
    assert result is not None
    assert result.mode == "snippet"
    assert result.name == "greet"
    assert result.scope == "global"


async def test_snippet_mode_saves_inferred_sase_scope(tmp_path: Path) -> None:
    directory = tmp_path / "macros"
    directory.mkdir()
    config = tmp_path / "sase.yml"
    config.write_text("snippets: {}\n", encoding="utf-8")
    results: list[UnifiedMacroSaveResult | None] = []
    app = _ModalApp()
    async with app.run_test(size=(110, 40)) as pilot:
        app.push_screen(
            UnifiedMacroSaveModal(
                [_row(directory)],
                snippet_locations=[_row(config, location_type="config")],
                snippet_body="Hello #{name}$0",
            ),
            results.append,
        )
        await pilot.pause()
        await pilot.press("ctrl+x", "g", "r", "e", "e", "t", "enter")
        await pilot.pause()

    result = results[0]
    assert result is not None
    assert result.mode == "snippet"
    assert result.scope == "sase"
