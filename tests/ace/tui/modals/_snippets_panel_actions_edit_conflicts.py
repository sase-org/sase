"""Edit and conflict behavior for the Snippets panel."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Input, TextArea

from sase.ace.testing import wait_for
from sase.ace.tui.modals import snippets_panel_write as write_mod
from sase.ace.tui.modals.snippet_apply_retry_modal import (
    APPLY_FAILED_LABEL,
    SnippetApplyRetryModal,
)
from sase.ace.tui.modals.snippet_conflict_modal import SnippetConflictModal
from sase.ace.tui.modals.snippet_scope_toggle import SnippetScopeToggle
from sase.ace.tui.modals.snippets_panel import SnippetsPanel
from sase.ace.tui.modals.snippets_panel_add import SnippetFormModal
from sase.snippet.models import SnippetMutationOutcome
from sase.snippet.mutation import SnippetConflictError
from tests.ace.tui.modals._snippets_panel_actions_support import (
    ActionsApp,
    outcome,
    snapshot_with_dest,
)
from tests.ace.tui.modals.snippets_panel_test_helpers import (
    install_fixed_load,
    project_ref,
    snippet_entry,
)


def _patch_write_success(
    monkeypatch: pytest.MonkeyPatch, snapshots: dict[str, Any]
) -> None:
    monkeypatch.setattr(
        write_mod,
        "load_snippet_project_snapshot",
        lambda project: snapshots[project.key],
    )
    monkeypatch.setattr(write_mod, "invalidate_snippet_project", lambda _key: None)
    monkeypatch.setattr(write_mod, "build_post_write_action_offers", lambda *a, **k: ())


async def test_edit_scope_change_moves_then_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    snapshots = {
        "sase": snapshot_with_dest(ref, (snippet_entry("alpha", raw="OLD$0"),))
    }
    install_fixed_load(monkeypatch, (ref,), snapshots)
    recorded: list[tuple[str, Any, ...]] = []

    def fake_move(
        _project: str | None, trigger: str, **kwargs: Any
    ) -> SnippetMutationOutcome:
        recorded.append(
            (
                "move",
                trigger,
                kwargs["from_scope"],
                kwargs["to_scope"],
                kwargs.get("expected_digest"),
            )
        )
        return outcome(
            trigger, template="OLD$0", action="replaced", content_digest="after-move"
        )

    def fake_update(
        _project: str | None, trigger: str, template: str, **kwargs: Any
    ) -> SnippetMutationOutcome:
        recorded.append(
            (
                "update",
                trigger,
                template,
                kwargs.get("scope"),
                kwargs.get("expected_digest"),
            )
        )
        snapshots[ref.key] = snapshot_with_dest(
            ref,
            (
                snippet_entry(
                    trigger, raw=template, scope=kwargs.get("scope", "global")
                ),
            ),
        )
        return outcome(trigger, template=template, action="replaced")

    monkeypatch.setattr(write_mod, "move_snippet", fake_move)
    monkeypatch.setattr(write_mod, "update_snippet", fake_update)
    _patch_write_success(monkeypatch, snapshots)

    panel = SnippetsPanel()
    app = ActionsApp(panel)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: not panel._loading)
        await pilot.press("e")
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetFormModal))
        form = app.screen
        assert isinstance(form, SnippetFormModal)
        toggle = form.query_one("#snippets-form-scope", SnippetScopeToggle)
        assert toggle.scope == "global"
        assert toggle.overridden is True
        toggle.action_cycle_scope()
        assert toggle.scope == "sase"
        form.query_one("#snippets-form-template", TextArea).text = "NEW$0"
        form.action_submit()
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetsPanel))

    assert recorded == [
        ("move", "alpha", "global", "sase", "abc"),
        ("update", "alpha", "NEW$0", "sase", "after-move"),
    ]
    assert app.session_calls == ["snippet-edit"]


async def test_edit_scope_only_calls_move_snippet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    snapshots = {
        "sase": snapshot_with_dest(ref, (snippet_entry("alpha", raw="KEEP$0"),))
    }
    install_fixed_load(monkeypatch, (ref,), snapshots)
    recorded: list[str] = []

    def fake_move(
        _project: str | None, trigger: str, **kwargs: Any
    ) -> SnippetMutationOutcome:
        del kwargs
        recorded.append("move")
        snapshots[ref.key] = snapshot_with_dest(
            ref, (snippet_entry(trigger, raw="KEEP$0", scope="sase"),)
        )
        return outcome(trigger, template="KEEP$0", action="replaced")

    def fake_update(*_a: Any, **_k: Any) -> SnippetMutationOutcome:
        recorded.append("update")
        raise AssertionError(
            "update_snippet should not run when the template is unchanged"
        )

    monkeypatch.setattr(write_mod, "move_snippet", fake_move)
    monkeypatch.setattr(write_mod, "update_snippet", fake_update)
    _patch_write_success(monkeypatch, snapshots)

    panel = SnippetsPanel()
    app = ActionsApp(panel)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: not panel._loading)
        await pilot.press("e")
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetFormModal))
        form = app.screen
        assert isinstance(form, SnippetFormModal)
        form.query_one("#snippets-form-scope", SnippetScopeToggle).action_cycle_scope()
        form.action_submit()
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetsPanel))

    assert recorded == ["move"]


async def test_conflict_reload_keeps_draft_and_retries_with_disk_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    snapshots = {"sase": snapshot_with_dest(ref, (snippet_entry("alpha"),))}
    install_fixed_load(monkeypatch, (ref,), snapshots)
    expected_digests: list[str | None] = []

    def fake_add(
        _project: str | None, trigger: str, template: str, **kwargs: Any
    ) -> SnippetMutationOutcome:
        expected_digests.append(kwargs.get("expected_digest"))
        if len(expected_digests) == 1:
            raise SnippetConflictError(
                Path("/tmp/sase.yml"), expected="abc", actual="diskdigest"
            )
        snapshots[ref.key] = snapshot_with_dest(
            ref, (snippet_entry("alpha"), snippet_entry(trigger, raw=template))
        )
        return outcome(trigger, template=template)

    monkeypatch.setattr(write_mod, "add_snippet", fake_add)
    _patch_write_success(monkeypatch, snapshots)

    panel = SnippetsPanel()
    app = ActionsApp(panel)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: not panel._loading)
        await pilot.press("a")
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetFormModal))
        form = app.screen
        assert isinstance(form, SnippetFormModal)
        form.query_one("#snippets-form-trigger", Input).value = "beta"
        form.query_one("#snippets-form-template", TextArea).text = "BETA$0"
        form.action_submit()
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetConflictModal))
        await pilot.press("r")
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetFormModal))
        kept = app.screen
        assert isinstance(kept, SnippetFormModal)
        assert kept.query_one("#snippets-form-trigger", Input).value == "beta"
        assert kept.query_one("#snippets-form-template", TextArea).text == "BETA$0"
        kept.action_submit()
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetsPanel))

    assert expected_digests == ["abc", "diskdigest"]
    assert app.session_calls == ["snippet-add", "snippet-add"]


async def test_conflict_review_retry_writes_with_fresh_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    snapshots = {"sase": snapshot_with_dest(ref, (snippet_entry("alpha"),))}
    install_fixed_load(monkeypatch, (ref,), snapshots)
    expected_digests: list[str | None] = []

    def fake_add(
        _project: str | None, trigger: str, template: str, **kwargs: Any
    ) -> SnippetMutationOutcome:
        expected_digests.append(kwargs.get("expected_digest"))
        if len(expected_digests) == 1:
            raise SnippetConflictError(
                Path("/tmp/sase.yml"), expected="abc", actual="fresh"
            )
        snapshots[ref.key] = snapshot_with_dest(
            ref, (snippet_entry("alpha"), snippet_entry(trigger, raw=template))
        )
        return outcome(trigger, template=template)

    monkeypatch.setattr(write_mod, "add_snippet", fake_add)
    _patch_write_success(monkeypatch, snapshots)

    panel = SnippetsPanel()
    app = ActionsApp(panel)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: not panel._loading)
        await pilot.press("a")
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetFormModal))
        form = app.screen
        assert isinstance(form, SnippetFormModal)
        form.query_one("#snippets-form-trigger", Input).value = "beta"
        form.query_one("#snippets-form-template", TextArea).text = "BETA$0"
        form.action_submit()
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetConflictModal))
        conflict = app.screen
        assert isinstance(conflict, SnippetConflictModal)
        await pilot.press("d")
        await wait_for(pilot, lambda: conflict._reviewing)
        assert "Review conflict" in conflict._title_text()
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetsPanel))

    assert expected_digests == ["abc", "fresh"]
    assert app.session_calls == ["snippet-add", "snippet-add"]


async def test_apply_failed_offers_one_key_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    snapshots = {"sase": snapshot_with_dest(ref, (snippet_entry("alpha"),))}
    install_fixed_load(monkeypatch, (ref,), snapshots)

    def fake_add(
        _project: str | None, trigger: str, template: str, **kwargs: Any
    ) -> SnippetMutationOutcome:
        del kwargs
        snapshots[ref.key] = snapshot_with_dest(
            ref, (snippet_entry("alpha"), snippet_entry(trigger, raw=template))
        )
        return outcome(
            trigger,
            template=template,
            via_chezmoi=True,
            apply_target="/tmp/chezmoi-target",
            chezmoi_applied=False,
            apply_error="chezmoi apply exited 1",
        )

    retries: list[str] = []

    def fake_retry(apply_target: str) -> bool:
        retries.append(apply_target)
        return True

    monkeypatch.setattr(write_mod, "add_snippet", fake_add)
    monkeypatch.setattr(write_mod, "retry_snipstop_chezmoi_apply", fake_retry)
    _patch_write_success(monkeypatch, snapshots)

    panel = SnippetsPanel()
    app = ActionsApp(panel)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: not panel._loading)
        await pilot.press("a")
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetFormModal))
        form = app.screen
        assert isinstance(form, SnippetFormModal)
        form.query_one("#snippets-form-trigger", Input).value = "beta"
        form.query_one("#snippets-form-template", TextArea).text = "BETA$0"
        form.action_submit()
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetApplyRetryModal))
        retry_modal = app.screen
        assert isinstance(retry_modal, SnippetApplyRetryModal)
        title = retry_modal.query_one("#snippet-apply-retry-title").render()
        assert APPLY_FAILED_LABEL in getattr(title, "plain", str(title))
        await pilot.press("r")
        await wait_for(pilot, lambda: "snippet-apply-retry" in app.session_calls)

    assert retries == ["/tmp/chezmoi-target"]
    assert any(msg == APPLY_FAILED_LABEL for msg, _sev in app.notifications)


def test_conflict_payload_retains_draft_scope_and_caret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")

    def fake_add(*_a: Any, **_k: Any) -> SnippetMutationOutcome:
        raise SnippetConflictError(
            Path("/tmp/sase.yml"), expected="abc", actual="diskdigest"
        )

    monkeypatch.setattr(write_mod, "add_snippet", fake_add)
    result = write_mod.run_snippets_panel_write(
        kind="add",
        project=ref,
        trigger="demo",
        template="BODY$0",
        target="/tmp/sase.yml",
        expected_digest="abc",
        scope="sase",
        caret=(2, 4),
    )
    assert result.success is False
    assert result.payload is not None
    assert result.payload.error == "conflict"
    assert result.payload.draft_scope == "sase"
    assert result.payload.draft_caret == (2, 4)
    assert result.payload.draft_template == "BODY$0"
    assert result.payload.disk_digest == "diskdigest"
