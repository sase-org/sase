"""Target writes selected by the unified macro/snippet save panel."""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml  # type: ignore[import-untyped]

from sase.ace.testing import wait_for
from sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_targets import (
    write_binding_sync,
)
from sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_snippets import (
    write_snippet_sync,
)
from sase.ace.tui.modals import UnifiedMacroSaveResult
from sase.ace.tui.modals.snippet_conflict_modal import SnippetConflictModal
from sase.ace.tui.modals.snippet_save_confirm_modal import SnippetSaveConfirmModal
from sase.ace.tui.widgets.prompt_stack import MacroBinding as MacroBinding
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
from sase.macro.prompt_frontmatter import PromptFrontmatter
from sase.macro.save import SaveTargetFormat
from sase.snippet.models import SnippetMutationOutcome

from ._prompt_save_macro_helpers import _SaveFlowApp, _SaveHarness, _wait_save_tasks


async def test_unified_markdown_result_writes_typed_name_authoritatively(
    tmp_path: Path,
) -> None:
    harness = _SaveHarness()
    target = UnifiedMacroSaveResult(
        mode="macro",
        name="ns/foo",
        path=str(tmp_path / "ns_foo.md"),
        location_path=str(tmp_path),
        target_format=SaveTargetFormat.MARKDOWN,
        entry_name=None,
        display_path="./ns_foo.md",
        exists=False,
        frontmatter=PromptFrontmatter(name="ns/foo", description="Saved"),
    )
    with patch("sase.macro.save_state.save_last_used_location", return_value=True):
        await harness._write_macro_target(target, "new body")

    written = Path(target.path).read_text(encoding="utf-8")
    assert "name: ns/foo" in written
    assert "description: Saved" in written
    assert written.endswith("new body\n")
    assert harness.notifications == [("Created macro 'ns/foo'", None)]
    assert harness.git_offers == [(target.path, True, "ns/foo", "macro")]


async def test_unified_config_result_inserts_macro(tmp_path: Path) -> None:
    config = tmp_path / "sase" / "sase.yml"
    config.parent.mkdir()
    config.write_text("theme: dark\n", encoding="utf-8")
    harness = _SaveHarness()
    target = UnifiedMacroSaveResult(
        mode="macro",
        name="review",
        path=str(config),
        location_path=str(config),
        target_format=SaveTargetFormat.CONFIG,
        entry_name="review",
        display_path="./sase/sase.yml",
        exists=False,
        frontmatter=PromptFrontmatter(description="Review code"),
    )
    with patch("sase.macro.save_state.save_last_used_location", return_value=True):
        await harness._write_macro_target(target, "check this")

    payload = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert payload["macros"]["review"] == {
        "description": "Review code",
        "content": "check this",
    }


def test_bound_markdown_write_uses_resolved_write_path(
    tmp_path: Path,
    monkeypatch,
) -> None:
    home = tmp_path / "home"
    source_root = home / ".local" / "share" / "chezmoi" / "home"
    read_path = home / "sase" / "macros" / "review.md"
    write_path = source_root / "sase" / "macros" / "review.md"
    read_path.parent.mkdir(parents=True)
    write_path.parent.mkdir(parents=True)
    read_path.write_text("applied\n", encoding="utf-8")
    write_path.write_text("old source\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr("sase.macro.write_targets.CHEZMOI_HOME", source_root)
    monkeypatch.setattr("sase.macro.write_targets.get_use_chezmoi", lambda: True)
    binding = MacroBinding.for_file(read_path, reference="#review")

    write_binding_sync(binding, PromptFrontmatter(description="Saved"), "new body")

    assert read_path.read_text(encoding="utf-8") == "applied\n"
    written = write_path.read_text(encoding="utf-8")
    assert "description: Saved" in written
    assert written.endswith("new body\n")


async def test_unified_snippet_result_writes_only_active_pane_and_refreshes(
    tmp_path: Path,
) -> None:
    config = tmp_path / "sase" / "sase.yml"
    config.parent.mkdir()
    config.write_text("snippets: {}\n", encoding="utf-8")
    harness = _SaveHarness()
    target = UnifiedMacroSaveResult(
        mode="snippet",
        name="review",
        path=str(config),
        location_path=str(config),
        target_format=None,
        entry_name="review",
        display_path="./sase/sase.yml",
        exists=False,
        frontmatter=PromptFrontmatter(),
    )

    with patch("sase.macro.save_state.save_last_used_location", return_value=True):
        await harness._write_snippet_target(target, "beta")

    payload = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert payload["snippets"] == {"review": "beta"}
    assert harness._user_snippets == {}
    assert harness._pending_snippet_saves == {"review": "beta"}
    assert harness._snippets_cache == {"Review": "Beta", "review": "beta"}
    assert harness.git_offers == [(str(config), True, "review", "snippet")]


async def test_chezmoi_source_save_expands_in_same_mounted_prompt_before_apply(
    tmp_path: Path,
) -> None:
    source_config = tmp_path / "chezmoi" / "dot_config" / "sase" / "sase.yml"
    source_config.parent.mkdir(parents=True)
    source_config.write_text("snippets: {}\n", encoding="utf-8")
    target = UnifiedMacroSaveResult(
        mode="snippet",
        name="welcome",
        path=str(source_config),
        location_path=str(source_config),
        target_format=None,
        entry_name="welcome",
        display_path="chezmoi source",
        exists=False,
        frontmatter=PromptFrontmatter(),
    )
    app = _SaveFlowApp("draft")
    app._user_snippets = {"applied": "Applied"}
    app._snippets_cache = {
        "applied": "Applied",
        "macro": "Hello $1$0",
    }
    app._prompt_catalog = SimpleNamespace(
        explicit_snippets={
            "applied": "Applied",
            "macro": "Hello $1$0",
        }
    )

    with patch("sase.macro.save_state.save_last_used_location", return_value=True):
        async with app.run_test() as pilot:
            text_area = app.query_one(PromptTextArea)
            assert text_area.is_mounted

            await app._write_snippet_target(target, "#[macro] from $1")

            assert app._pending_snippet_saves == {"welcome": "#[macro] from $1"}
            assert app._snippets_cache["applied"] == "Applied"
            assert app._snippets_cache["macro"] == "Hello $1$0"
            assert app._snippets_cache["welcome"] == "Hello $1 from $2$0"
            assert app._snippets_cache["Welcome"] == "Hello $1 from $2$0"

            text_area.load_text("Welcome")
            text_area.cursor_location = (0, len("Welcome"))
            with patch.object(
                type(text_area),
                "_ace_app",
                new_callable=lambda: property(lambda _self: app),
            ):
                assert text_area._try_expand_snippet() is True
            assert app.query_one(PromptTextArea) is text_area
            assert text_area.text == "Hello  from "
            await pilot.pause()


async def test_second_save_replaces_pending_trigger_deterministically(
    tmp_path: Path,
) -> None:
    config = tmp_path / "sase.yml"
    config.write_text("snippets: {}\n", encoding="utf-8")
    target = UnifiedMacroSaveResult(
        mode="snippet",
        name="review",
        path=str(config),
        location_path=str(config),
        target_format=None,
        entry_name="review",
        display_path=str(config),
        exists=False,
        frontmatter=PromptFrontmatter(),
    )
    harness = _SaveHarness()

    with patch("sase.macro.save_state.save_last_used_location", return_value=True):
        await harness._write_snippet_target(target, "first")
        await harness._write_snippet_target(target, "second")

    assert harness._pending_snippet_saves == {"review": "second"}
    assert harness._snippets_cache == {"Review": "Second", "review": "second"}


async def test_live_save_preserves_authored_capital_collision_off_event_loop() -> None:
    from sase.ace.tui import prompt_catalog

    harness = _SaveHarness()
    harness._user_snippets = {"Foo": "authored capital"}
    event_loop_thread = threading.get_ident()
    composition_threads: list[int] = []
    real_compose = prompt_catalog.compose_pending_snippet_saves

    def record_compose(
        explicit_snippets: dict[str, str],
        pending_snippet_saves: dict[str, str],
    ) -> dict[str, str]:
        composition_threads.append(threading.get_ident())
        return real_compose(explicit_snippets, pending_snippet_saves)

    with patch.object(
        prompt_catalog,
        "compose_pending_snippet_saves",
        side_effect=record_compose,
    ):
        await harness._publish_saved_snippet("foo", "lower save")

    assert composition_threads
    assert all(thread_id != event_loop_thread for thread_id in composition_threads)
    assert harness._pending_snippet_saves == {"foo": "lower save"}
    assert harness._snippets_cache == {
        "Foo": "authored capital",
        "foo": "lower save",
    }


async def test_save_snippet_uses_resolved_chezmoi_target_for_post_write(
    tmp_path: Path,
) -> None:
    source = tmp_path / "chezmoi" / "dot_config" / "sase" / "sase.yml"
    home_target = tmp_path / "home" / ".config" / "sase" / "sase.yml"
    source.parent.mkdir(parents=True)
    source.write_text(yaml.safe_dump({"snippets": {}}), encoding="utf-8")
    harness = _SaveHarness()
    outcome = SnippetMutationOutcome(
        project_name="sase",
        trigger="todo",
        template="body",
        action="created",
        read_path=str(home_target),
        write_path=str(source),
        apply_target=str(home_target),
        source_kind="user",
        via_chezmoi=True,
        restore_command="sase snippet add todo body",
        affected_backlinks=(),
        revealed=None,
        removed_paths=(),
        dry_run=False,
        content_digest="digest",
        created=True,
        source_saved=True,
        chezmoi_applied=True,
    )

    with (
        patch("sase.macro.save_state.save_last_used_location", return_value=True),
        patch(
            "sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_snippets_save.write_snippet_sync",
            return_value=outcome,
        ),
    ):
        ok = await harness.save_snippet(
            write_path=str(source),
            read_path=str(home_target),
            location_path=str(source),
            display_path="~/.config/sase/sase.yml",
            trigger="todo",
            body="body",
            exists=False,
            apply_target=str(home_target),
            via_chezmoi=True,
        )

    assert ok is True
    assert harness.post_write_targets
    target = harness.post_write_targets[-1]
    assert target.write_path == source
    assert target.read_path == home_target
    assert target.apply_target == home_target
    assert target.via_chezmoi is True


def test_missing_snippet_file_digest_guards_first_write_race(tmp_path: Path) -> None:
    from sase.core.snipstop_facade import snipstop_content_digest

    config = tmp_path / "snippets.yml"
    missing_digest = snipstop_content_digest(b"")
    config.write_text("snippets:\n  todo: raced file\n", encoding="utf-8")
    raced_bytes = config.read_bytes()

    try:
        write_snippet_sync(
            str(config),
            "todo",
            "draft must not replace the raced file",
            expected_digest=missing_digest,
            expected_write_path=str(config),
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("a file created after indexing must raise a conflict")

    assert config.read_bytes() == raced_bytes


def test_managed_snippet_discovery_writes_source_and_retries_apply_target(
    tmp_path: Path, monkeypatch
) -> None:
    from sase.core.snipstop_facade import (
        retry_snipstop_chezmoi_apply,
        snipstop_content_digest,
    )
    from sase.macro.snippet_targets import load_snippet_config_locations

    home = tmp_path / "home"
    logical = home / ".config" / "snipstop" / "snippets.yml"
    source = (
        home
        / ".local"
        / "share"
        / "chezmoi"
        / "home"
        / "dot_config"
        / "snipstop"
        / "snippets.yml"
    )
    config = yaml.safe_dump({"settings": {"chezmoi": True}, "snippets": {}})
    logical.parent.mkdir(parents=True)
    source.parent.mkdir(parents=True)
    logical.write_text(config, encoding="utf-8")
    source.write_text(config, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    locations = load_snippet_config_locations()
    user_location = locations[0]
    assert Path(user_location.path) == source
    assert Path(user_location.read_path or "") == logical

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log_path = tmp_path / "chezmoi-calls.log"
    fake = fake_bin / "chezmoi"
    fake.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$CHEZMOI_CALLS"\n'
        'count=$(wc -l < "$CHEZMOI_CALLS")\n'
        '[ "$count" -ne 1 ] || exit 1\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("CHEZMOI_CALLS", str(log_path))
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")

    outcome = write_snippet_sync(
        str(logical),
        "todo",
        "managed body",
        expected_digest=snipstop_content_digest(source.read_bytes()),
        expected_write_path=str(source),
        expected_apply_target=str(logical),
        expected_via_chezmoi=True,
    )
    assert outcome.via_chezmoi is True
    assert outcome.source_saved is True
    assert outcome.chezmoi_applied is False
    source_after_save = source.read_bytes()
    calls_after_save = log_path.read_text(encoding="utf-8")
    assert str(logical) in calls_after_save
    assert logical.read_text(encoding="utf-8") == config

    assert retry_snipstop_chezmoi_apply(str(outcome.apply_target)) is True
    assert source.read_bytes() == source_after_save
    assert log_path.read_text(encoding="utf-8").count("\n") == 2


def test_managed_snippet_conflict_does_not_run_chezmoi(
    tmp_path: Path, monkeypatch
) -> None:
    from sase.core.snipstop_facade import snipstop_content_digest
    from sase.macro.snippet_targets import load_snippet_config_locations

    home = tmp_path / "home"
    logical = home / ".config" / "snipstop" / "snippets.yml"
    source = (
        home
        / ".local"
        / "share"
        / "chezmoi"
        / "home"
        / "dot_config"
        / "snipstop"
        / "snippets.yml"
    )
    config = yaml.safe_dump({"settings": {"chezmoi": True}, "snippets": {}})
    logical.parent.mkdir(parents=True)
    source.parent.mkdir(parents=True)
    logical.write_text(config, encoding="utf-8")
    source.write_text(config, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = tmp_path / "chezmoi-calls.log"
    fake = fake_bin / "chezmoi"
    fake.write_text('#!/bin/sh\necho called >> "$CHEZMOI_CALLS"\n', encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("CHEZMOI_CALLS", str(calls))
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")

    location = load_snippet_config_locations()[0]
    stale_digest = snipstop_content_digest(source.read_bytes())
    changed = yaml.safe_dump(
        {"settings": {"chezmoi": True}, "snippets": {"external": "edit"}}
    )
    source.write_text(changed, encoding="utf-8")
    try:
        write_snippet_sync(
            location.read_path or location.path,
            "todo",
            "must not overwrite",
            expected_digest=stale_digest,
            expected_write_path=location.path,
            expected_apply_target=location.read_path,
            expected_via_chezmoi=True,
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("stale managed snippet digest should conflict")

    assert source.read_text(encoding="utf-8") == changed
    assert not calls.exists()


async def test_gx_stale_digest_conflict_keeps_draft_and_scope(
    tmp_path: Path,
) -> None:
    """A concurrent disk edit behind a gX save surfaces a conflict, not a silent write."""
    from sase.core.snipstop_facade import snipstop_content_digest

    config = tmp_path / "sase.yml"
    config.write_text(
        yaml.safe_dump({"snippets": {"todo": "original body"}}), encoding="utf-8"
    )
    indexed_digest = snipstop_content_digest(config.read_bytes())
    # A concurrent edit lands after gX indexed its digest.
    config.write_text(
        yaml.safe_dump({"snippets": {"todo": "concurrent edit"}}), encoding="utf-8"
    )
    app = _SaveFlowApp("agent prompt")
    target = UnifiedMacroSaveResult(
        mode="snippet",
        name="todo",
        path=str(config),
        location_path=str(config),
        target_format=None,
        entry_name="todo",
        display_path=str(config),
        exists=True,
        frontmatter=PromptFrontmatter(),
        scope="sase",
        source_digest=indexed_digest,
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        task = asyncio.ensure_future(app._write_snippet_target(target, "gx draft"))
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetConflictModal))
        modal = app.screen
        assert isinstance(modal, SnippetConflictModal)
        assert modal._state.trigger == "todo"
        assert modal._state.draft_body == "gx draft"
        assert modal._state.draft_scope == "sase"
        assert modal._state.disk_body == "concurrent edit"
        await pilot.press("escape")
        await task
        await pilot.pause()

    payload = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert payload["snippets"] == {"todo": "concurrent edit"}


async def test_gx_conflict_reload_opens_guarded_draft_and_preserves_prompt(
    tmp_path: Path,
) -> None:
    from sase.core.snipstop_facade import snipstop_content_digest

    config = tmp_path / "snippets.yml"
    config.write_text(
        yaml.safe_dump({"snippets": {"todo": "first disk version"}}),
        encoding="utf-8",
    )
    old_digest = snipstop_content_digest(config.read_bytes())
    target = UnifiedMacroSaveResult(
        mode="snippet",
        name="todo",
        path=str(config),
        location_path=str(config),
        target_format=None,
        entry_name="todo",
        display_path=str(config),
        exists=True,
        frontmatter=PromptFrontmatter(),
        scope="sase",
        scope_overridden=True,
        original_scope="global",
        source_digest=old_digest,
    )
    config.write_text(
        yaml.safe_dump({"snippets": {"todo": "second disk version"}}),
        encoding="utf-8",
    )
    app = _SaveFlowApp("agent prompt")

    with patch(
        "sase.ace.tui.actions.agent_workflow._prompt_bar_save_macro_snippets_confirm._refresh_snippet_save_warning",
        return_value=None,
    ):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            bar = app.query_one(PromptInputBar)
            origin = bar.active_text_area()
            origin.cursor_location = (0, 4)
            bar._sync_state_from_widgets()
            origin_pane_id = bar._pane_id(bar._stack.selected_item)
            task = asyncio.create_task(
                app._write_snippet_target(
                    target,
                    "gx draft",
                    origin_bar=bar,
                    origin_pane_id=origin_pane_id,
                )
            )
            await wait_for(pilot, lambda: isinstance(app.screen, SnippetConflictModal))
            config.write_text(
                yaml.safe_dump({"snippets": {"todo": "reviewed disk version"}}),
                encoding="utf-8",
            )
            await pilot.press("r")
            await task
            await pilot.pause()

            assert bar._stack.has_snippet_pane
            assert bar.active_text() == "gx draft"
            assert bar._stack.agent_items[0].text == "agent prompt"
            assert bar._stack.agent_items[0].cursor == (0, 4)
            pane = bar._stack.snippet_item
            assert pane is not None and pane.snippet_target is not None
            assert pane.snippet_target.trigger == "todo"
            assert pane.snippet_target.scope == "sase"
            assert pane.snippet_target.scope_overridden is True
            assert pane.snippet_target.source_digest == snipstop_content_digest(
                config.read_bytes()
            )

            await pilot.press("enter")
            await _wait_save_tasks(app)
            await pilot.pause()
            assert isinstance(app.screen, SnippetSaveConfirmModal)
            await pilot.press("enter")
            await _wait_save_tasks(app)
            await pilot.pause()

    saved = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert saved["scopes"]["sase"]["todo"] == "gx draft"
