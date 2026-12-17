"""Honoured reasoning-effort capabilities exposed by provider metadata."""

from __future__ import annotations

import pytest

from sase.llm_provider import registry
from sase.llm_provider._registry_metadata import provider_metadata


def test_builtin_effort_hooks_match_provider_cli_maps() -> None:
    from sase.llm_provider._agy_provider import AgyProvider
    from sase.llm_provider._codex_instructions import EFFORT_CLI_ARGS as codex_args
    from sase.llm_provider._grok_invocation import _EFFORT_CLI_ARGS as grok_args
    from sase.llm_provider._muse_launch import MUSE_EFFORT_CLI_ARGS
    from sase.llm_provider.claude import (
        ClaudeCodeProvider,
        _EFFORT_CLI_ARGS as claude_args,
    )
    from sase.llm_provider.codex import CodexProvider
    from sase.llm_provider.fakey import FakeyProvider, _EFFORT_CLI_ARGS as fakey_args
    from sase.llm_provider.muse_provider import MuseProvider
    from sase.llm_provider.opencode import (
        OpenCodeProvider,
        _EFFORT_CLI_ARGS as opencode_args,
    )
    from sase.llm_provider.qwen import QwenProvider
    from sase.llm_provider._grok_provider import GrokProvider

    providers = {
        "agy": (AgyProvider(), ()),
        "claude": (ClaudeCodeProvider(), tuple(claude_args)),
        "codex": (CodexProvider(), tuple(codex_args)),
        "fakey": (FakeyProvider(), tuple(fakey_args)),
        "grok": (GrokProvider(), tuple(grok_args)),
        "muse": (MuseProvider(), tuple(MUSE_EFFORT_CLI_ARGS)),
        "opencode": (OpenCodeProvider(), tuple(opencode_args)),
        "qwen": (QwenProvider(), ()),
    }

    for provider, (plugin, expected) in providers.items():
        assert plugin.llm_supported_reasoning_efforts() == list(expected), provider


def test_optional_effort_hook_normalizes_supported_levels_and_unknown() -> None:
    class Supported:
        def llm_supported_reasoning_efforts(self) -> list[str]:
            return [" low ", "high"]

    class Legacy:
        pass

    class Broken:
        def llm_supported_reasoning_efforts(self) -> list[str]:
            raise RuntimeError("unavailable")

    assert provider_metadata("supported", Supported())[
        "supported_reasoning_efforts"
    ] == [
        "low",
        "high",
    ]
    assert provider_metadata("legacy", Legacy())["supported_reasoning_efforts"] is None
    assert provider_metadata("broken", Broken())["supported_reasoning_efforts"] is None


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("missing", None),
        ("legacy", None),
        ("agy", frozenset()),
        ("claude", frozenset({"low", "xhigh"})),
    ],
)
def test_provider_effort_accessor_returns_declared_capability(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    expected: frozenset[str] | None,
) -> None:
    payload = {
        "providers": {
            "legacy": {"supported_reasoning_efforts": None},
            "agy": {"supported_reasoning_efforts": []},
            "claude": {"supported_reasoning_efforts": ["low", "xhigh"]},
        }
    }
    monkeypatch.setattr(
        "sase.llm_provider._registry_maps.cached_metadata_payload", lambda: payload
    )
    assert registry.provider_supported_reasoning_efforts(provider) == expected


def test_reasoning_effort_honour_defaults_unknown_to_show(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "providers": {
            "legacy": {"supported_reasoning_efforts": None},
            "agy": {"supported_reasoning_efforts": []},
            "claude": {"supported_reasoning_efforts": ["xhigh"]},
        }
    }
    monkeypatch.setattr(
        "sase.llm_provider._registry_maps.cached_metadata_payload", lambda: payload
    )

    assert registry.reasoning_effort_is_honoured(None, "xhigh")
    assert registry.reasoning_effort_is_honoured("missing", "xhigh")
    assert registry.reasoning_effort_is_honoured("legacy", "xhigh")
    assert registry.reasoning_effort_is_honoured("claude", "xhigh")
    assert not registry.reasoning_effort_is_honoured("agy", "xhigh")


def test_reasoning_effort_honour_degrades_on_registry_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> dict[str, object]:
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(
        "sase.llm_provider._registry_maps.cached_metadata_payload", fail
    )
    assert registry.provider_supported_reasoning_efforts("claude") is None
    assert registry.reasoning_effort_is_honoured("claude", "xhigh")
    assert registry.honoured_reasoning_effort("claude", "xhigh") == "xhigh"
    assert (
        registry.honoured_reasoning_effort(
            None, "xhigh", model="agy/gemini-4-neon-xhigh"
        )
        == "xhigh"
    )
    assert (
        registry.honoured_reasoning_effort(None, "xhigh", model="gemini-4-neon-xhigh")
        == "xhigh"
    )


@pytest.mark.parametrize(
    ("provider", "effort", "model", "expected"),
    [
        # Empty / blank effort always resolves to None.
        ("claude", None, "opus", None),
        ("claude", "", "opus", None),
        ("claude", "   ", "opus", None),
        # Explicit providers and level mismatches.
        ("agy", "xhigh", "gemini-4-neon-xhigh", None),
        ("qwen", "high", "qwen3-coder", None),
        ("codex", "max", "gpt-6.3-astra", None),
        ("codex", "xhigh", "gpt-6.3-astra", "xhigh"),
        ("claude", "none", "opus", None),
        ("claude", "max", "opus", "max"),
        ("claude", " high ", "opus", "high"),
        # Explicit provider/model prefix overrides stale provider and strips @effort.
        ("claude", "xhigh", "agy/gemini-4-neon-xhigh", None),
        ("agy", "xhigh", "claude/opus", "xhigh"),
        (None, "xhigh", "agy/gemini-4-neon-xhigh@xhigh", None),
        # Bare catalogued agy slug resolves via model_to_provider_map.
        (None, "xhigh", "gemini-4-neon-xhigh", None),
        (None, "xhigh", "gemini-4-neon-xhigh@xhigh", None),
        # OpenCode nested model IDs must not treat "anthropic" as a provider.
        ("opencode", "high", "anthropic/claude-sonnet-4-5", "high"),
        ("opencode", "none", "anthropic/claude-sonnet-4-5", None),
        (None, "high", "anthropic/claude-sonnet-4-5", "high"),
        (None, "none", "anthropic/claude-sonnet-4-5", None),
        # @alias values skip model-based provider inference.
        (None, "xhigh", "@xlarge", "xhigh"),
        ("agy", "xhigh", "@xlarge", None),
        # Unknown and legacy providers fail open.
        ("missing", "xhigh", "custom-model", "xhigh"),
        ("legacy", "xhigh", "legacy-model", "xhigh"),
        (None, "xhigh", "unknown-model", "xhigh"),
    ],
)
def test_honoured_reasoning_effort_resolution(
    monkeypatch: pytest.MonkeyPatch,
    provider: str | None,
    effort: str | None,
    model: str | None,
    expected: str | None,
) -> None:
    payload = {
        "providers": {
            "agy": {"supported_reasoning_efforts": []},
            "qwen": {"supported_reasoning_efforts": []},
            "codex": {
                "supported_reasoning_efforts": [
                    "none",
                    "minimal",
                    "low",
                    "medium",
                    "high",
                    "xhigh",
                ]
            },
            "claude": {
                "supported_reasoning_efforts": [
                    "low",
                    "medium",
                    "high",
                    "xhigh",
                    "max",
                ]
            },
            "opencode": {"supported_reasoning_efforts": ["low", "medium", "high"]},
            "legacy": {"supported_reasoning_efforts": None},
        },
        "model_to_provider": {
            "gemini-4-neon-xhigh": "agy",
            "anthropic/claude-sonnet-4-5": "opencode",
        },
    }
    monkeypatch.setattr(
        "sase.llm_provider._registry_maps.cached_metadata_payload", lambda: payload
    )

    assert registry.honoured_reasoning_effort(provider, effort, model=model) == expected
