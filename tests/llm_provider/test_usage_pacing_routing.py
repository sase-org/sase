"""Usage-paced selectors share the Rust preview and leave rotation intact."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from sase.agent.hijack.config import build_alias_candidates
from sase.doctor.checks_config_model_aliases import check_config_model_aliases
from sase.llm_provider import config, load_balancing, registry
from sase.llm_provider.alias_view import build_alias_views
from sase.llm_provider.config import (
    model_alias_selector_details,
    resolve_model_alias_with_effort as resolve,
)
from sase.llm_provider.launch_selection import resolve_launch_selection
from sase.llm_provider.model_launch_settings import (
    DEFAULT_MODEL_FIELD,
    build_launch_model_setting_snapshot,
)
from sase.llm_provider.provider_disable import TemporaryProviderDisable
from sase.llm_provider.provider_priority import (
    TemporaryProviderPriority,
    provider_routing_context_from_parts,
)
from sase.llm_provider.temporary_override import set_alias_override
from sase.llm_provider.usage import pacing
from sase.macro.directives import PromptDirectives
from tests.llm_provider._provider_config_helpers import mock_provider_config
from tests.llm_provider._usage_pacing_helpers import NOW, READINGS, usage_read


def _context(*, now=NOW, priority=None, **modes):
    disables = {
        name: TemporaryProviderDisable(2, name, NOW - 1, None, "test", mode)
        for name, mode in modes.items()
    }
    return provider_routing_context_from_parts(disables, priority, captured_at=now)


def _configure(monkeypatch, *, enabled=True, **fields):
    mock_provider_config(
        monkeypatch,
        {
            "pacing": {"enabled": enabled, "prefer": ["claude", "codex", "agy"]},
            "default_model": "@medium",
            **fields,
        },
    )


def _unexpected(*args, **kwargs):
    pytest.fail("unexpected usage or rotation state access")


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path, real_model_alias_defaults):
    _configure(monkeypatch)
    monkeypatch.delenv("SASE_MODEL_ALIAS_OVERRIDES", raising=False)
    monkeypatch.setattr(registry, "registered_provider_names", lambda: list(READINGS))
    monkeypatch.setattr(config, "_resolved_target_is_available", lambda *a, **kw: True)
    monkeypatch.setattr(
        pacing,
        "provider_routing_facts",
        lambda name: {
            "provider": name,
            "registered": True,
            "user_facing": True,
            "cli_available": True,
        },
    )
    monkeypatch.setattr(pacing, "provider_usage_state_path", lambda: tmp_path / "usage")
    monkeypatch.setattr(
        pacing, "load_provider_usage", Mock(return_value=usage_read(READINGS))
    )
    monkeypatch.setattr(pacing, "_snapshot_cache", None)
    yield
    config._get_model_aliases_for_token.cache_clear()


def test_picks_agree_for_alias_display_setting_and_launch(monkeypatch):
    monkeypatch.setattr(load_balancing, "_locked_state", _unexpected)
    context = _context()
    views = {v.name: v for v in build_alias_views(routing_context=context)}
    for size, expected in {
        "xlarge": ("claude", "opus", "xhigh"),
        "large": ("claude", "opus", "high"),
        "medium": ("codex", "gpt-6.3-astra", "xhigh"),
        "small": ("agy", "gemini-4-neon-xhigh", None),
        "xsmall": ("codex", "gpt-6-luna", "medium"),
    }.items():
        resolved = resolve(f"@{size}", routing_context=context, consume=True)
        provider, model, effort = expected
        assert (resolved.target, resolved.effort) == (f"{provider}/{model}", effort)
        assert resolved.cursor_alias is None
        assert resolved.alias_trail == (size,)
        assert resolved.pacing["size"] == size
        view = views[size]
        assert (view.provider, view.model, view.effort) == expected
        details = model_alias_selector_details(size, routing_context=context)
        assert view.pacing == details.pacing == resolved.pacing
        assert view.selector_members == details.members
        selected = [m.target for m in details.members if m.selected]
        assert selected == ([] if size in ("small", "medium") else [resolved.target])

    setting = build_launch_model_setting_snapshot(
        DEFAULT_MODEL_FIELD, routing_context=context, consume=True
    )
    assert setting.pacing == views["medium"].pacing
    assert setting.selector_members == views["medium"].selector_members
    assert setting.pacing["pick"]["reading"]["room"] == pytest.approx(7)
    assert setting.pacing["reason"] == "stepped_up"
    assert setting.pacing["runners_up"]
    assert setting.pacing["generated_at"] == NOW
    for model in ("@medium", None):
        launch = resolve_launch_selection(
            PromptDirectives(model=model), consume=True, routing_context=context
        )
        assert (launch.provider, launch.model, launch.reasoning_effort) == (
            "codex",
            "gpt-6.3-astra",
            "xhigh",
        )
        assert launch.cursor_alias is None
    pacing.load_provider_usage.assert_called_once_with(now=NOW)


def test_cursor_continues_after_pacing_and_when_readings_expire(monkeypatch):
    _configure(monkeypatch, enabled=False)
    first = resolve("@medium", consume=True, routing_context=_context())
    assert first.target == "claude/sonnet" and first.cursor_alias == "medium"
    assert first.pacing is None
    pacing.load_provider_usage.assert_not_called()

    _configure(monkeypatch)
    for _ in range(2):
        picked = resolve("@medium", consume=True, routing_context=_context())
        assert picked.target == "codex/gpt-6.3-astra" and picked.cursor_alias is None
    next_member = resolve(
        "@medium", consume=True, routing_context=_context(now=NOW + 3601)
    )
    assert next_member.target == "codex/gpt-6-luna"
    assert next_member.cursor_alias == "medium" and next_member.pacing is None
    pacing.load_provider_usage.assert_called_once()
    _configure(monkeypatch, enabled=False)
    assert (
        resolve("@medium", routing_context=_context()).target
        == "agy/gemini-4-hydrogen-xhigh"
    )


def test_explicit_model_launch_keyword_priority_pin_and_temporary_override(monkeypatch):
    _configure(monkeypatch, model_aliases={"builtin": {"small": "claude/pinned"}})
    context = _context()
    assert resolve("codex/explicit", routing_context=context).target == "codex/explicit"
    assert resolve("@small", routing_context=context).target == "claude/pinned"
    overrides = {"medium": "claude/forced@medium"}
    setting = build_launch_model_setting_snapshot(
        DEFAULT_MODEL_FIELD, overrides, routing_context=context
    )
    assert (setting.provider, setting.model, setting.effort) == (
        "claude",
        "forced",
        "medium",
    )
    assert setting.pacing is None
    priority = TemporaryProviderPriority(1, "grok", NOW - 1, None, "test")
    picked = resolve("@medium", routing_context=_context(priority=priority))
    assert picked.pacing is None and picked.target == "grok/grok-4.6"
    set_alias_override("medium", "codex/personal", None, source="test")
    picked = resolve("@medium", routing_context=context)
    assert picked.target == "codex/personal"
    assert picked.applied_override is not None and picked.pacing is None
    pacing.load_provider_usage.assert_not_called()
    view = next(
        v for v in build_alias_views(routing_context=context) if v.name == "medium"
    )
    assert view.is_overridden and view.model == "personal" and view.pacing is None


def test_large_override_does_not_supply_borrowed_entries(monkeypatch):
    _configure(
        monkeypatch,
        model_aliases={
            "builtin": {"large": "@pool"},
            "custom": {
                "pool": {"model": "grok/custom | codex/edited@high"},
                "work": {"model": "@medium"},
                "fixed": {"model": "grok/ordinary || codex/backup"},
            },
        },
    )
    set_alias_override("large", "claude/personal", None, source="test")
    context = _context()
    assert resolve("@large", routing_context=context).target == "claude/personal"
    picked = resolve("@work", routing_context=context)
    assert picked.alias_trail == ("work", "medium")
    assert (picked.target, picked.effort) == ("codex/edited", "high")
    assert picked.pacing["pick"]["source_size"] == "large"
    assert resolve("@work@low", routing_context=context).effort == "low"
    fixed = resolve("@fixed", routing_context=context)
    assert fixed.pacing is None and fixed.target == "grok/ordinary"
    views = {v.name: v for v in build_alias_views(routing_context=context)}
    assert views["work"].pacing == views["medium"].pacing == picked.pacing
    assert views["pool"].pacing is None


def test_disables_and_uninstalled_providers(monkeypatch):
    context = _context(claude="soft", codex="hard")
    assert resolve("@xlarge", routing_context=context).target == "claude/opus"
    assert (
        resolve("@large", routing_context=context).target == "agy/gemini-4-neon-xhigh"
    )
    assert (
        resolve("@medium", routing_context=context).target == "agy/gemini-4-neon-xhigh"
    )
    facts = pacing.provider_routing_facts
    monkeypatch.setattr(
        pacing,
        "provider_routing_facts",
        lambda name: {**facts(name), "cli_available": name != "agy"},
    )
    result = resolve("@medium", routing_context=_context(claude="soft", codex="hard"))
    assert result.target == "muse/muse-spark-1.3-contributor"
    assert result.pacing["reason"] == "own_model"


def test_escalation_preserves_order_and_availability_even_for_indirect_aliases(
    monkeypatch,
):
    aliases = {"custom": {"work": {"model": "@medium"}}}
    ladder = ["@medium", "@work", "@large", "@xlarge"]
    _configure(monkeypatch, enabled=False, model_aliases=aliases)
    before = build_alias_candidates(ladder, provider_disables={})
    _configure(monkeypatch, model_aliases=aliases)
    after = build_alias_candidates(ladder, provider_disables={})
    assert before == after
    pacing.load_provider_usage.assert_not_called()
    details = model_alias_selector_details("medium", routing_context=_context())
    assert details.pacing and all(member.available for member in details.members)
    assert [
        f"{m.target}@{m.effort}" if m.effort else m.target for m in details.members
    ] == before["@medium"]


def test_edited_fallback_can_borrow_outside_its_members(monkeypatch):
    _configure(
        monkeypatch, model_aliases={"builtin": {"medium": "grok/custom || muse/custom"}}
    )
    monkeypatch.setattr(
        "sase.llm_provider.model_alias_resolution._active_provider_routing_context",
        _context,
    )
    picked = resolve("@medium", consume=True)
    assert picked.target == "codex/gpt-6.3-astra"
    check_config_model_aliases()


@pytest.mark.parametrize("failure", ["bad_config", "store"])
def test_pacing_errors_warn_once_and_use_ordinary_rotation(
    monkeypatch, caplog, failure
):
    if failure == "bad_config":
        _configure(monkeypatch, pacing={"enabled": True, "prefer": ["bogus"]})
    else:
        pacing.load_provider_usage.side_effect = OSError("test read error")
    for target in ("claude/sonnet", "codex/gpt-6-luna"):
        result = resolve("@medium", routing_context=_context(), consume=True)
        assert result.pacing is None and result.target == target
    assert caplog.text.count("Ignoring usage pacing") == 1


def test_context_freezes_readings_until_next_operation(monkeypatch):
    context = _context()
    before = resolve("@medium", routing_context=context)
    pacing.provider_usage_state_path().write_text("changed")
    pacing.load_provider_usage.return_value = usage_read({"claude": (95, 65)})
    same = build_launch_model_setting_snapshot(
        DEFAULT_MODEL_FIELD, routing_context=context
    )
    assert same.pacing == before.pacing
    assert same.model == "gpt-6.3-astra"
    assert resolve("@medium", routing_context=_context()).target == "claude/opus"
    assert pacing.load_provider_usage.call_count == 2
    monkeypatch.setattr(pacing, "current_config_token", lambda: ("changed",))
    resolve("@medium", routing_context=_context())
    assert pacing.load_provider_usage.call_count == 3


def test_event_loop_only_uses_memory_even_on_cold_cache(monkeypatch):
    async def on_loop():
        with monkeypatch.context() as m:
            m.setattr(config, "get_llm_provider_config", _unexpected)
            m.setattr(pacing, "current_config_token", _unexpected)
            m.setattr(pacing, "provider_routing_facts", _unexpected)
            m.setattr(pacing, "provider_usage_state_path", _unexpected)
            m.setattr(pacing, "load_provider_usage", _unexpected)
            return _context().usage_pacing

    assert asyncio.run(on_loop()) is None
    warm = _context().usage_pacing
    assert warm and asyncio.run(on_loop()) == warm
