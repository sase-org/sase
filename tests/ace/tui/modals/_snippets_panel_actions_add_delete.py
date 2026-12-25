"""Add and delete behavior for the Snippets panel."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Input, TextArea

from sase.ace.testing import wait_for
from sase.ace.tui.modals import snippets_panel_write as write_mod
from sase.ace.tui.modals.confirm_action_modal import ConfirmActionModal
from sase.ace.tui.modals.snippet_conflict_modal import SnippetConflictModal
from sase.ace.tui.modals.snippets_panel import SnippetsPane, SnippetsPanel
from sase.ace.tui.modals.snippets_panel_add import SnippetFormModal
from sase.ace.tui.modals.snippets_panel_delete import (
    build_snippet_delete_subject,
    neighbor_trigger_after_delete,
)
from sase.ace.tui.proc_producer_sites import PRODUCTION_PRODUCERS
from sase.legacy_xprompt_names import LEGACY_XPROMPT_SOURCE_KIND
from sase.snippet.models import SnippetMutationOutcome
from sase.snippet.mutation import SnippetConflictError
from tests.ace.tui.modals._snippets_panel_actions_support import (
    ActionsApp,
    outcome,
    snapshot_with_dest,
)
from tests.ace.tui.modals.snippets_panel_test_helpers import (
    install_fixed_load,
    panel_static_text,
    project_ref,
    snippet_entry,
)


def test_snippet_write_producer_is_registered() -> None:
    ids = {site.site_id for site in PRODUCTION_PRODUCERS}
    assert "snippet.write" in ids


def test_delete_subject_lists_backlinks_and_reveal() -> None:
    hidden = snippet_entry(
        "todo",
        kind=LEGACY_XPROMPT_SOURCE_KIND,
        path="/tmp/macro.md",
        writable=False,
        macro_name="todo",
    )
    winning = snippet_entry(
        "todo",
        inbound=("greet",),
        contributions=(
            hidden.origin,
            snippet_entry("todo", path="/tmp/sase.yml").origin,
        ),
    )
    subject = build_snippet_delete_subject(winning)
    assert "Trigger: todo" in subject
    assert "File: /tmp/sase.yml" in subject
    assert "1 snippet calls this trigger: greet" in subject
    assert "Reveals: /tmp/macro.md" in subject


def test_neighbor_trigger_after_delete_middle_and_last() -> None:
    triggers = ("alpha", "beta", "gamma")
    assert neighbor_trigger_after_delete(triggers, "beta") == "gamma"
    assert neighbor_trigger_after_delete(triggers, "gamma") == "beta"
    assert neighbor_trigger_after_delete(("solo",), "solo") is None


async def test_valid_add_writes_through_engine_and_selects_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    snapshots = {
        "sase": snapshot_with_dest(ref, (snippet_entry("alpha"),)),
    }
    install_fixed_load(monkeypatch, (ref,), snapshots)
    recorded: list[tuple[Any, ...]] = []

    def fake_add(
        project_ref: str | None,
        trigger: str,
        template: str,
        **kwargs: Any,
    ) -> SnippetMutationOutcome:
        recorded.append((project_ref, trigger, template, kwargs.get("force")))
        snapshots[ref.key] = snapshot_with_dest(
            ref, (snippet_entry("alpha"), snippet_entry(trigger, raw=template))
        )
        return outcome(trigger, template=template)

    monkeypatch.setattr(write_mod, "add_snippet", fake_add)
    monkeypatch.setattr(
        write_mod,
        "load_snippet_project_snapshot",
        lambda project: snapshots[project.key],
    )
    monkeypatch.setattr(write_mod, "invalidate_snippet_project", lambda _key: None)
    monkeypatch.setattr(write_mod, "build_post_write_action_offers", lambda *a, **k: ())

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
        await wait_for(pilot, lambda: panel._current_trigger == "beta")

    assert recorded == [("sase", "beta", "BETA$0", False)]
    assert app.session_calls == ["snippet-add"]
    assert app.invalidated == ["snippets-panel-write"]
    assert app._pending_snippet_saves["beta"] == "BETA$0"
    assert app.refreshed_surfaces >= 1
    assert any("Added" in message for message, _sev in app.notifications)


async def test_edit_on_macro_opens_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    entry = snippet_entry(
        "helper",
        kind=LEGACY_XPROMPT_SOURCE_KIND,
        path="/tmp/helper.md",
        writable=False,
        macro_name="helper",
    )
    install_fixed_load(monkeypatch, (ref,), {"sase": snapshot_with_dest(ref, (entry,))})
    opened: list[str] = []

    def fake_open(self: SnippetsPane) -> None:
        del self
        opened.append("source")

    monkeypatch.setattr(SnippetsPane, "action_open_source", fake_open)
    panel = SnippetsPanel()
    app = ActionsApp(panel)

    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: not panel._loading)
        await pilot.press("e")
        await wait_for(pilot, lambda: opened == ["source"])
        assert isinstance(app.screen, SnippetsPanel)
        assert not isinstance(app.screen, SnippetFormModal)

    assert app.session_calls == []


async def test_delete_selects_neighbor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    entries = (
        snippet_entry("alpha"),
        snippet_entry("beta"),
        snippet_entry("gamma"),
    )
    snapshots = {"sase": snapshot_with_dest(ref, entries)}
    install_fixed_load(monkeypatch, (ref,), snapshots)

    def fake_delete(
        _project: str | None, trigger: str, **kwargs: Any
    ) -> SnippetMutationOutcome:
        remaining = tuple(
            item
            for item in snapshots[ref.key].catalog.entries
            if item.trigger != trigger
        )
        snapshots[ref.key] = snapshot_with_dest(ref, remaining)
        return outcome(trigger, action="deleted")

    monkeypatch.setattr(write_mod, "delete_snippet", fake_delete)
    monkeypatch.setattr(
        write_mod,
        "load_snippet_project_snapshot",
        lambda project: snapshots[project.key],
    )
    monkeypatch.setattr(write_mod, "invalidate_snippet_project", lambda _key: None)
    monkeypatch.setattr(write_mod, "build_post_write_action_offers", lambda *a, **k: ())

    panel = SnippetsPanel()
    app = ActionsApp(panel)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: not panel._loading)
        await pilot.press("j")
        await wait_for(pilot, lambda: panel._current_trigger == "beta")
        await pilot.press("d")
        await wait_for(pilot, lambda: isinstance(app.screen, ConfirmActionModal))
        await pilot.press("y")
        await wait_for(pilot, lambda: panel._current_trigger == "gamma")

    assert app.session_calls == ["snippet-delete"]
    assert "beta" not in app._pending_snippet_saves
    assert any("Restore with:" in message for message, _sev in app.notifications)


async def test_conflict_retains_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    snapshots = {"sase": snapshot_with_dest(ref, (snippet_entry("alpha"),))}
    install_fixed_load(monkeypatch, (ref,), snapshots)

    def fake_add(*_a: Any, **_k: Any) -> SnippetMutationOutcome:
        raise SnippetConflictError(Path("/tmp/sase.yml"))

    monkeypatch.setattr(write_mod, "add_snippet", fake_add)
    monkeypatch.setattr(write_mod, "invalidate_snippet_project", lambda _key: None)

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
        confirm = app.screen
        assert isinstance(confirm, SnippetConflictModal)
        assert "kept" in confirm._message_text().lower()
        await pilot.press("escape")
        await wait_for(pilot, lambda: isinstance(app.screen, SnippetFormModal))
        kept = app.screen
        assert isinstance(kept, SnippetFormModal)
        assert kept.query_one("#snippets-form-trigger", Input).value == "beta"
        assert kept.query_one("#snippets-form-template", TextArea).text == "BETA$0"

    assert app.session_calls == ["snippet-add"]
    assert app.invalidated == []
    assert any(sev == "error" for _msg, sev in app.notifications)


async def test_footer_shows_conditional_delete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = project_ref("sase", "sase")
    install_fixed_load(
        monkeypatch,
        (ref,),
        {"sase": snapshot_with_dest(ref, (snippet_entry("alpha"),))},
    )
    panel = SnippetsPanel()
    app = ActionsApp(panel)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: not panel._loading)
        footer = panel_static_text(panel, "snippets-panel-footer")
        assert "d delete" in footer
        assert "e edit" in footer
        assert "a add" not in footer
