"""Pure Scope helpers, live badges, YAML preview, and conflict widgets."""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.widgets import Static

from sase.ace.tui.modals.snippet_apply_retry_modal import (
    APPLY_FAILED_LABEL,
    SnippetApplyRetryModal,
)
from sase.ace.tui.modals.snippet_conflict_modal import (
    SnippetConflictModal,
    SnippetConflictState,
)
from sase.ace.tui.modals.snippet_scope_toggle import SnippetScopeToggle
from sase.ace.tui.modals.snippet_scope_ux import (
    SCOPE_GLOBAL,
    SCOPE_SASE,
    infer_scope_unless_overridden,
    preview_capability_badge,
    snippet_destination_preview,
    snipstop_preview_yaml,
    unified_snippet_diff,
)


def test_preview_capability_badges_cover_plain_word_labels() -> None:
    assert preview_capability_badge("hello$0", SCOPE_GLOBAL) == "Capture ✓"
    assert (
        preview_capability_badge("Hello ${1:name}$0", SCOPE_GLOBAL)
        == "Capture ✓ · 1 field"
    )
    assert (
        preview_capability_badge("Hello $1 from $2$0", SCOPE_GLOBAL)
        == "Capture ✓ · 2 fields"
    )
    assert (
        preview_capability_badge("Hello ${1:world} and ${1:again} $2$0", SCOPE_GLOBAL)
        == "Capture ✓ · 2 fields"
    )
    assert (
        preview_capability_badge("line one\nline two$0", SCOPE_GLOBAL)
        == "Global · Capture skips multiple lines"
    )
    assert preview_capability_badge("Hello #{name}$0", SCOPE_SASE) == "SASE only"
    assert (
        preview_capability_badge("anything", SCOPE_GLOBAL, is_macro_derived=True)
        == "Macro · read only"
    )


def test_infer_scope_preserves_explicit_override() -> None:
    assert infer_scope_unless_overridden("Hello #{name}", overridden=False) == "sase"
    assert (
        infer_scope_unless_overridden(
            "Hello #{name}", overridden=True, current=SCOPE_GLOBAL
        )
        == "global"
    )


def test_destination_preview_and_yaml_and_diff() -> None:
    preview = snippet_destination_preview(
        "~/.config/snipstop/snippets.yml", trigger="demo", count=3
    )
    assert preview == ("→ ~/.config/snipstop/snippets.yml · ⇥ demo · 3 snippets here")
    empty_trigger = snippet_destination_preview("snippets.yml", trigger="", count=0)
    assert "⇥ <trigger>" in empty_trigger

    global_yaml = snipstop_preview_yaml("demo", "hello$0", SCOPE_GLOBAL)
    assert global_yaml.startswith("snippets:")
    assert "demo:" in global_yaml
    sase_yaml = snipstop_preview_yaml("demo", "hello$0", SCOPE_SASE)
    assert sase_yaml.startswith("scopes:")
    assert "sase:" in sase_yaml

    diff = unified_snippet_diff(
        trigger="demo",
        draft_body="new$0",
        disk_body="old$0",
        scope=SCOPE_GLOBAL,
        display_path="~/.config/snipstop/snippets.yml",
    )
    assert "a/snippets.yml" in diff
    assert "b/snippets.yml" in diff
    assert "old$0" in diff
    assert "new$0" in diff


class _ModalApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def compose(self) -> ComposeResult:
        yield Static("")


class _ToggleApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def compose(self) -> ComposeResult:
        yield SnippetScopeToggle(SCOPE_GLOBAL, id="scope")


async def test_scope_toggle_marks_override() -> None:
    app = _ToggleApp()
    async with app.run_test(size=(80, 12)) as pilot:
        await pilot.pause()
        toggle = app.query_one("#scope", SnippetScopeToggle)
        assert toggle.scope == SCOPE_GLOBAL
        assert toggle.overridden is False
        toggle.action_cycle_scope()
        assert toggle.scope == SCOPE_SASE
        assert toggle.overridden is True
        toggle.action_set_global()
        assert toggle.scope == SCOPE_GLOBAL
        assert toggle.overridden is True


async def test_conflict_modal_reload_review_retry_and_escape() -> None:
    reload_results: list[object] = []
    app = _ModalApp()
    state = SnippetConflictState(
        path="/tmp/sase.yml",
        trigger="demo",
        draft_body="draft$0",
        draft_scope=SCOPE_SASE,
        disk_body="disk$0",
        disk_digest="fresh",
        unified_diff="--- a/sase.yml\n+++ b/sase.yml\n-disk$0\n+draft$0\n",
        caret=(0, 3),
    )
    async with app.run_test(size=(100, 28)) as pilot:
        app.push_screen(SnippetConflictModal(state), reload_results.append)
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, SnippetConflictModal)
        assert "kept" in modal._message_text().lower()
        assert "SASE only" in modal._message_text()
        await pilot.press("d")
        await pilot.pause()
        assert modal._reviewing is True
        assert "Review conflict" in modal._title_text()
        await pilot.press("escape")
        await pilot.pause()
        assert modal._reviewing is False
        await pilot.press("r")
        await pilot.pause()
    assert reload_results == ["reload"]

    retry_results: list[object] = []
    app = _ModalApp()
    async with app.run_test(size=(100, 28)) as pilot:
        app.push_screen(SnippetConflictModal(state), retry_results.append)
        await pilot.pause()
        await pilot.press("d")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert retry_results == ["retry"]


async def test_apply_retry_modal_retry_and_dismiss() -> None:
    results: list[object] = []
    app = _ModalApp()
    async with app.run_test(size=(90, 20)) as pilot:
        app.push_screen(
            SnippetApplyRetryModal(
                trigger="demo",
                apply_target="/tmp/target",
                error="chezmoi apply exited 1",
            ),
            results.append,
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, SnippetApplyRetryModal)
        title = modal.query_one("#snippet-apply-retry-title", Static).render()
        assert APPLY_FAILED_LABEL in getattr(title, "plain", str(title))
        await pilot.press("r")
        await pilot.pause()
    assert results == [True]

    dismissed: list[object] = []
    app = _ModalApp()
    async with app.run_test(size=(90, 20)) as pilot:
        app.push_screen(
            SnippetApplyRetryModal(
                trigger="demo",
                apply_target="/tmp/target",
                error="",
            ),
            dismissed.append,
        )
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert dismissed == [False]
