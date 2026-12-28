"""Fixed weekly readings and pools for Launch Control tests."""

from pathlib import Path

import pytest

from sase.ace.tui.modals import models_panel
from sase.llm_provider import _registry_availability, registry
from sase.llm_provider.provider_disable import disable_provider
from sase.llm_provider.provider_priority import set_provider_priority
from sase.llm_provider.temporary_override_state import (
    TemporaryLLMOverride,
    store_alias_override,
)
from sase.llm_provider.usage import pacing
from tests.llm_provider._provider_config_helpers import mock_provider_config
from tests.llm_provider._usage_pacing_helpers import NOW, READINGS, usage_read


def _facts(name: str) -> dict[str, object]:
    return {
        "provider": name,
        "registered": True,
        "user_facing": True,
        "cli_available": True,
    }


def add_override(key: str, provider: str = "codex", model: str = "o3") -> None:
    record = TemporaryLLMOverride(
        provider, model, f"{provider}/{model}", NOW - 1, None, "ace"
    )
    store_alias_override(key, record)


def setup_pacing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str = "on"
) -> None:
    monkeypatch.delenv("SASE_MODEL_ALIAS_OVERRIDES", raising=False)
    monkeypatch.setattr(models_panel, "_now", lambda: NOW)
    monkeypatch.setattr(pacing, "_snapshot_cache", None)
    monkeypatch.setattr(pacing, "provider_usage_state_path", lambda: tmp_path / "usage")
    monkeypatch.setattr(
        pacing,
        "load_provider_usage",
        lambda **kw: usage_read({} if state == "missing" else READINGS),
    )
    monkeypatch.setattr(registry, "registered_provider_names", lambda: list(READINGS))
    for module in (pacing, _registry_availability, registry):
        monkeypatch.setattr(module, "provider_routing_facts", _facts)
    mock_provider_config(
        monkeypatch,
        {
            "pacing": {
                "enabled": state != "off",
                "prefer": ["claude", "codex", "agy", ["grok", "muse"]],
            },
            "model_aliases": {
                "builtin": {
                    "xsmall": "claude/sonnet@medium | codex/gpt-6-luna@medium",
                    "small": "codex/gpt-6-luna@high | grok/grok-4.6@medium",
                    "medium": "codex/gpt-6-luna@xhigh | muse/muse-spark",
                    "large": "claude/opus@high | codex/gpt-6.3-astra@xhigh | agy/gemini-4-neon-xhigh",
                    "xlarge": "claude/opus@xhigh || codex/gpt-6.3-astra@xhigh",
                }
            },
        },
    )
    if state in {"blocked", "overridden"}:
        add_override("medium")
    if state == "blocked":
        add_override("setting:default_model")
        disable_provider("claude", None, source="ace", mode="soft", now=NOW)
        set_provider_priority(
            "codex", None, source="ace", facts=_facts("codex"), now=NOW
        )
