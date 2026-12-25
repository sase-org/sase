"""Save-flow tests for the snippet pane.

Split from ``tests.ace.tui.actions.test_prompt_save_snippet_pane``; the
original module re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import yaml  # type: ignore[import-untyped]
from textual.widgets import Static

from sase.ace.testing import wait_for
from sase.ace.tui.actions.agent_workflow._prompt_bar_snippet_pane import (
    PromptBarSnippetPaneMixin,
)
from sase.ace.tui.modals.save_location_picker_modal import SaveLocationPickerModal
from sase.ace.tui.modals.snippet_name_modal import SnippetNameModal
from sase.ace.tui.modals.snippet_save_confirm_modal import SnippetSaveConfirmModal
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.macro.snippet_targets import SnippetConfigLocation
from sase.snippet._catalog_build import build_snippet_catalog
from sase.snippet.models import SnippetCatalogContext

from ._prompt_save_macro_helpers import SaveFlowApp, wait_save_tasks
from ._prompt_save_snippet_pane_helpers import (
    open_snippet_pane,
    pane_target,
    write_snippet_config,
)

__all__ = [
    "test_gt_new_snippet_loop_writes_publishes_expands_and_restores_cursor",
    "test_snippet_pane_changed_on_disk_reload_updates_draft",
    "test_snippet_pane_confirmation_save_writes_publishes_and_closes",
    "test_snippet_pane_failed_write_keeps_draft",
    "test_snippet_pane_no_change_closes_without_write",
]


def _empty_snippet_catalog():
    return build_snippet_catalog(
        SnippetCatalogContext(key=None, name=None, aliases=(), workspace_dir=None),
        macro_entries=(),
        config_contributions=(),
    )


class _SnippetFlowApp(PromptBarSnippetPaneMixin, SaveFlowApp):
    """Save-flow app with the snippet target-name handler enabled."""


async def _wait_snippet_tasks(harness: object) -> None:
    tasks = list(getattr(harness, "_snippet_pane_async_tasks", set()))
    if tasks:
        await asyncio.gather(*tasks)


async def test_gt_new_snippet_loop_writes_publishes_expands_and_restores_cursor(
    tmp_path: Path,
) -> None:
    config = tmp_path / "sase.yml"
    write_snippet_config(config, {})
    app = _SnippetFlowApp("agent prompt")
    target = pane_target(config)

    with (
        patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_snippet_location._resolve_snippet_target",
            return_value=target,
        ),
        patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_snippet_location._load_snippet_locations",
            return_value=[
                SnippetConfigLocation(
                    "User snippets.yml",
                    str(config),
                    str(config),
                )
            ],
        ),
        patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_snippet_location._load_snippet_catalog",
            return_value=_empty_snippet_catalog(),
        ),
        patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_snippet_location._load_snippet_last_used_path",
            return_value=None,
        ),
        patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_snippet_location._load_snippet_names_by_path",
            return_value={str(config): frozenset()},
        ),
        patch("sase.macro.save_state.save_last_used_location", return_value=True),
        patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_snippets_confirm._refresh_snippet_save_warning",
            return_value=None,
        ),
    ):
        async with app.run_test(size=(110, 34)) as pilot:
            await pilot.pause()
            bar = app.query_one(PromptInputBar)
            await pilot.press("escape")
            origin = bar.active_text_area()
            origin.cursor_location = (0, 6)
            original_mode = origin._vim_mode
            original_cursor = origin.cursor_location

            await pilot.press("g", "t")
            await wait_for(
                pilot, lambda: isinstance(app.screen, SaveLocationPickerModal)
            )
            await pilot.press("enter")
            await wait_for(pilot, lambda: isinstance(app.screen, SnippetNameModal))

            await pilot.press("t", "o", "d", "o")
            modal = app.screen
            assert isinstance(modal, SnippetNameModal)
            await wait_for(
                pilot,
                lambda: (
                    "Create ⇥ todo"
                    in modal.query_one("#snippet-name-verdict", Static).render().plain
                ),
                timeout=8.0,
            )
            assert (
                str(config)
                in modal.query_one("#snippet-name-destination", Static).render().plain
            )

            await pilot.press("enter")
            await _wait_snippet_tasks(app)
            await pilot.pause()
            assert bar._stack.has_snippet_pane
            assert bar.active_text() == ""

            bar.active_text_area().text = "TODO($1): $0"
            bar._sync_state_from_widgets()
            await pilot.press("enter")
            await wait_save_tasks(app)
            await pilot.pause()
            assert isinstance(app.screen, SnippetSaveConfirmModal)
            preview = app.screen.query_one("#snippet-save-confirm-preview", Static)
            preview_renderable = getattr(preview, "_Static__content", preview.render())
            preview_text = getattr(
                preview_renderable,
                "code",
                getattr(preview_renderable, "plain", str(preview_renderable)),
            )
            assert 'todo: "TODO($1): $0"' in preview_text

            await pilot.press("enter")
            await wait_save_tasks(app)
            await pilot.pause()
            assert not bar._stack.has_snippet_pane
            assert bar.active_text_area()._vim_mode == original_mode
            assert bar.active_text_area().cursor_location == original_cursor

            payload = yaml.safe_load(config.read_text(encoding="utf-8"))
            assert payload["snippets"] == {"todo": "TODO($1): $0"}
            assert app._pending_snippet_saves == {"todo": "TODO($1): $0"}
            assert app._snippets_cache is not None
            assert app._snippets_cache["todo"] == "TODO($1): $0"

            text_area = bar.active_text_area()
            text_area._enter_insert_mode()
            text_area.load_text("todo")
            text_area.cursor_location = (0, len("todo"))
            with patch.object(
                type(text_area),
                "_ace_app",
                new_callable=lambda: property(lambda _self: app),
            ):
                assert text_area._try_expand_snippet() is True
            assert text_area.text == "TODO(): "


async def test_snippet_pane_confirmation_save_writes_publishes_and_closes(
    tmp_path: Path,
) -> None:
    config = tmp_path / "sase.yml"
    write_snippet_config(config, {})
    app = SaveFlowApp("agent prompt")

    with (
        patch("sase.macro.save_state.save_last_used_location", return_value=True),
        patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_snippets_confirm._refresh_snippet_save_warning",
            return_value=None,
        ),
    ):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            bar = app.query_one(PromptInputBar)
            await open_snippet_pane(
                pilot,
                bar,
                config,
                existing_body=None,
                body="TODO($1): $0",
            )

            await pilot.press("enter")
            await wait_save_tasks(app)
            await pilot.pause()
            assert isinstance(app.screen, SnippetSaveConfirmModal)

            await pilot.press("enter")
            await wait_save_tasks(app)
            await pilot.pause()

            payload = yaml.safe_load(config.read_text(encoding="utf-8"))
            assert payload["snippets"] == {"todo": "TODO($1): $0"}
            assert app._pending_snippet_saves == {"todo": "TODO($1): $0"}
            assert app._snippets_cache is not None
            assert app._snippets_cache["todo"] == "TODO($1): $0"
            assert not bar._stack.has_snippet_pane


async def test_snippet_pane_failed_write_keeps_draft(tmp_path: Path) -> None:
    config = tmp_path / "sase.yml"
    write_snippet_config(config, {})
    app = SaveFlowApp("agent prompt")

    with patch(
        "sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_snippets_confirm._refresh_snippet_save_warning",
        return_value=None,
    ):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            bar = app.query_one(PromptInputBar)
            await open_snippet_pane(
                pilot,
                bar,
                config,
                existing_body=None,
                body="draft body",
            )

            await pilot.press("enter")
            await wait_save_tasks(app)
            await pilot.pause()
            with patch(
                "sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_snippets_save.write_snippet_sync",
                side_effect=RuntimeError("boom"),
            ):
                await pilot.press("enter")
                await wait_save_tasks(app)
                await pilot.pause()

            assert bar._stack.has_snippet_pane
            assert bar.active_text() == "draft body"
            assert ("Failed to save snippet: boom", "error") in app.notifications


async def test_snippet_pane_no_change_closes_without_write(tmp_path: Path) -> None:
    config = tmp_path / "sase.yml"
    write_snippet_config(config, {"todo": "same body"})
    app = SaveFlowApp("agent prompt")

    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        await open_snippet_pane(
            pilot,
            bar,
            config,
            existing_body="same body",
            body="same body",
        )

        await pilot.press("enter")
        await wait_save_tasks(app)
        await pilot.pause()
        with patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_snippets_save.write_snippet_sync"
        ) as write_sync:
            await pilot.press("enter")
            await wait_save_tasks(app)
            await pilot.pause()

        write_sync.assert_not_called()
        assert not bar._stack.has_snippet_pane


async def test_snippet_pane_changed_on_disk_reload_updates_draft(
    tmp_path: Path,
) -> None:
    config = tmp_path / "sase.yml"
    write_snippet_config(config, {"todo": "old body"})
    app = SaveFlowApp("agent prompt")

    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        await open_snippet_pane(
            pilot,
            bar,
            config,
            existing_body="old body",
            body="draft body",
        )
        write_snippet_config(config, {"todo": "disk body changed"})

        await pilot.press("enter")
        await wait_save_tasks(app)
        await pilot.pause()
        assert isinstance(app.screen, SnippetSaveConfirmModal)

        await pilot.press("r")
        await pilot.pause()

        assert bar._stack.has_snippet_pane
        assert bar.active_text() == "draft body"
        snippet = bar._stack.snippet_item
        assert snippet is not None
        assert snippet.snippet_target is not None
        assert snippet.snippet_target.loaded_body == "old body"
        assert snippet.snippet_target.source_digest
