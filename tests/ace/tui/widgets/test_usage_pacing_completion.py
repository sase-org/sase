"""Usage pacing on the prompt's model menus and launch default."""

from __future__ import annotations

import asyncio
import threading

import pytest
from rich.text import Text

from sase.ace.tui.widgets import (
    _file_completion_base_inventories as inventories,
    _file_completion_workers as workers,
    launch_context_source,
)
from sase.ace.tui.widgets._prompt_input_bar_completion_rows_directives import (
    append_model_completion_row,
    model_completion_column_widths,
)
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.llm_provider import config, launch_default_peek, provider_priority_routing
from sase.llm_provider.provider_priority import provider_routing_context_from_parts
from sase.llm_provider.temporary_override import TemporaryLLMOverride
from sase.llm_provider.usage import pacing, peek
from sase.macro import model_completion
from tests._macro_model_completion_helpers import (
    clear_model_completion_cache as clear_model_completion_cache,
)
from tests.llm_provider._provider_config_helpers import mock_provider_config
from tests.llm_provider._usage_pacing_helpers import NOW, mock_pacing_inputs, usage_read

from ._model_alias_completion_shared import ColdModelAliasCompletionTestApp


def _context(now=None):
    return provider_routing_context_from_parts({}, None, captured_at=NOW)


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path, real_model_alias_defaults):
    mock_provider_config(
        monkeypatch,
        {
            "pacing": {"enabled": True, "prefer": ["claude", "codex", "agy"]},
            "default_model": "@medium",
        },
    )
    mock_pacing_inputs(monkeypatch, tmp_path)
    monkeypatch.setattr(
        peek, "provider_usage_state_path", pacing.provider_usage_state_path
    )
    monkeypatch.setattr(peek, "_peek_deadline", 0)
    monkeypatch.setattr(peek, "_peek_token", None)
    monkeypatch.setattr(peek, "_peek_state_token", None)
    monkeypatch.setattr(launch_default_peek, "_token_cache_deadline", 0)
    monkeypatch.setattr(launch_default_peek, "_token_cache_value", ())
    monkeypatch.setattr(
        provider_priority_routing, "capture_provider_routing_context", _context
    )
    for module in (workers, inventories):
        monkeypatch.setattr(module, "peek_provider_routing_context", _context)
    yield
    config._get_model_aliases_for_token.cache_clear()


def _change_usage():
    pacing.provider_usage_state_path().write_text("updated")
    pacing.load_provider_usage.return_value = usage_read({"claude": (95, 65)})
    peek._peek_deadline = 0
    launch_default_peek._token_cache_deadline = 0


def test_usage_alone_invalidates_default_and_warm_alias_rows():
    first = launch_context_source._resolve_default_snapshot()
    assert first.model == "gpt-6.3-astra"
    assert "7 points to spare" in first.pacing_reason
    token = launch_default_peek.peek_launch_default_change_token()
    entries = model_completion.build_model_completion_catalog(
        routing_context=_context()
    )
    roles = {entry.value: entry for entry in entries if entry.alias_kind == "role"}
    assert roles["@xlarge"].provenance == "paced · first choice"
    assert roles["@medium"].provenance == "paced · stepped up"
    assert roles["@medium"].target_model == first.model
    assert roles["@xsmall"].provenance == "paced · own model"

    _change_usage()
    assert launch_default_peek.peek_launch_default_change_token() != token
    assert pacing.load_provider_usage.call_count == 1
    second = launch_context_source._resolve_default_snapshot()
    assert second.model == "opus" and second.effort == "high"
    assert "30 points to spare" in second.pacing_reason
    entries = model_completion.peek_cached_model_completion_catalog(
        routing_context=_context()
    )
    medium = next(row for row in entries if row.value == "@medium")
    assert medium.target_model == second.model
    assert medium.target_effort == second.effort
    override = TemporaryLLMOverride(
        "codex", "pinned", "codex/pinned", NOW, None, "test"
    )
    entries = model_completion.build_model_completion_catalog(
        routing_context=_context(), overrides={"medium": override}
    )
    medium = next(row for row in entries if row.value == "@medium")
    assert medium.target_model == "pinned" and medium.provenance == "override"


async def test_both_menus_use_worker_results_and_refresh_after_usage_change(
    monkeypatch,
):
    ui_thread = threading.get_ident()
    build = model_completion.build_alias_views

    def off_thread(**kwargs):
        assert threading.get_ident() != ui_thread
        return build(**kwargs)

    monkeypatch.setattr(model_completion, "build_alias_views", off_thread)
    await asyncio.to_thread(launch_context_source._resolve_default_snapshot)
    launch_default_peek.peek_launch_default_change_token()
    app = ColdModelAliasCompletionTestApp()
    async with app.run_test() as pilot:
        area = app.query_one(PromptInputBar).active_text_area()
        for prompt, model in (("=med", "gpt-6.3-astra"), ("%model:@med", "opus")):
            area.load_text(prompt)
            area.cursor_location = (0, len(prompt))
            if prompt.startswith("="):
                assert area._try_model_alias_completion()
            else:
                assert area._try_auto_directive_arg_completion()
            await app.workers.wait_for_complete()
            await pilot.pause()
            rows = area._file_completion_candidates
            assert [row.insertion for row in rows] == ["@medium"]
            content = Text()
            append_model_completion_row(
                content,
                rows[0],
                True,
                model_completion_column_widths(rows),
                match_query="med" if prompt.startswith("=") else "",
            )
            assert model in content.plain
            assert content.plain.endswith("paced · stepped up")
            if prompt.startswith("="):
                _change_usage()
                # The launch-context tick polls. Menu key handling is memory-only.
                launch_default_peek.peek_launch_default_change_token()
