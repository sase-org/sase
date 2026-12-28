"""The usage pace CLI projects one cached snapshot without changing live choices."""

from __future__ import annotations

import json

import pytest

from sase.core.rust import require_rust_binding
from sase.llm_provider import config, load_balancing
from sase.llm_provider.provider_disable import TemporaryProviderDisable
from sase.llm_provider.provider_priority import (
    TemporaryProviderPriority,
    provider_routing_context_from_parts,
)
from sase.llm_provider.usage import pacing
from sase.llm_provider.usage.config import get_usage_pacing_settings
from sase.llm_provider.usage.store import ProviderUsageStoreRead
from sase.main import usage_handler
from tests.llm_provider._provider_config_helpers import mock_provider_config
from tests.main.parser_cli_helpers import parse_sase_args

_NOW = 1_800_000_000.0
_WEEK = 604_800
# Weekly percentages left and even-pace marks from the five-provider example.
_READINGS = {
    "claude": (83, 88),
    "codex": (94, 87),
    "agy": (96, 55),
    "grok": (97, 58),
    "muse": (85, 7),
}


def _read(readings: dict[str, tuple[int, int]]) -> ProviderUsageStoreRead:
    observations = [
        {
            "schema_version": 1,
            "provider": name,
            "context_id": "test",
            "account_generation": 1,
            "ordering_token": _NOW,
            "received_at": _NOW,
            "source": "probe",
            "outcome": "ok",
            "completeness": "complete",
            "windows": [
                {
                    "key": "weekly",
                    "label": "Weekly",
                    "used_percent": 100 - left,
                    "applicability": {"kind": "account"},
                    "observed_at": _NOW,
                    "resets_at": _NOW + _WEEK * (even - 5) / 95,
                    "duration_seconds": _WEEK,
                    "source": "probe",
                    "vendor_state": "allowed",
                }
            ],
        }
        for name, (left, even) in readings.items()
    ]
    snapshot = require_rust_binding("provider_usage_project_snapshot")(
        observations, _NOW
    )
    return ProviderUsageStoreRead(version=1, snapshot=snapshot, diagnostics=())


@pytest.fixture(autouse=True)
def _offline(monkeypatch, real_model_alias_defaults):
    # The shared frozen pools omit agy, whose @large entry wins @small here.
    mock_provider_config(monkeypatch, {})
    monkeypatch.delenv("SASE_MODEL_ALIAS_OVERRIDES", raising=False)
    monkeypatch.setattr(
        usage_handler, "_registered_provider_names", lambda: tuple(_READINGS)
    )
    monkeypatch.setattr(
        usage_handler, "_load_provider_usage_read", lambda: _read(_READINGS)
    )
    monkeypatch.setattr(pacing, "peek_active_alias_overrides", lambda now: {})
    monkeypatch.setattr(
        pacing,
        "peek_provider_routing_context",
        lambda now: provider_routing_context_from_parts({}, None, captured_at=now),
    )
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

    def unexpected(*args, **kwargs):
        pytest.fail("preview must not refresh, take the pool lock or prune overrides")

    monkeypatch.setattr(usage_handler, "submit_usage_refresh", unexpected)
    monkeypatch.setattr(load_balancing, "_locked_state", unexpected)
    monkeypatch.setattr(config, "_active_alias_overrides", unexpected)
    yield
    config._get_model_aliases_for_token.cache_clear()


def _run(*args: str) -> int:
    return usage_handler.handle_usage_command(parse_sase_args(["usage", "pace", *args]))


def test_pace_defaults_and_grouped_preferences(monkeypatch) -> None:
    settings = get_usage_pacing_settings()
    assert settings.prefer == ()
    assert settings.reserve_percent == 5
    mock_provider_config(
        monkeypatch,
        {"pacing": {"prefer": ["codex", ["grok", "muse"]], "reserve_percent": 12.5}},
    )
    settings = get_usage_pacing_settings(tuple(_READINGS))
    assert settings.prefer == (("codex",), ("grok", "muse"))
    assert settings.reserve_percent == 12.5


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ({"prefer": ["unknown"]}, "unknown provider"),
        ({"prefer": ["codex", ["grok", "codex"]]}, "repeated provider"),
        ({"reserve_percent": 51}, "0 to 50"),
        ({"reserve_percent": -1}, "0 to 50"),
    ],
)
def test_invalid_pacing_reports_one_field(monkeypatch, capsys, bad, message) -> None:
    mock_provider_config(monkeypatch, {"pacing": bad})
    assert _run("-j") == 1
    output = capsys.readouterr()
    error = json.loads(output.out)["error"]
    assert error["message"].startswith("llm_provider.pacing.")
    assert message in error["message"]
    assert not output.err


def test_pace_json_projects_all_sizes_before_filtering(monkeypatch, capsys) -> None:
    mock_provider_config(
        monkeypatch,
        {"pacing": {"prefer": ["claude", "codex", "agy", ["grok", "muse"]]}},
    )
    assert _run("-j", "-p", "claude", "-p", "grok", "-p", "muse") == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["preview"] is True
    assert preview["schema_version"] == 1
    assert preview["requested_providers"] == ["claude", "grok", "muse"]
    rows = preview["providers"]
    assert [(row["provider"], row["rank"]) for row in rows] == [
        ("claude", 1),
        ("grok", 4),
        ("muse", 4),
    ]
    assert rows[0]["reading"]["even_percent"] == pytest.approx(88)
    sizes = preview["sizes"]
    assert {size: row["pick"]["entry"]["provider"] for size, row in sizes.items()} == {
        "xlarge": "claude",
        "large": "claude",
        "medium": "codex",
        "small": "agy",
        "xsmall": "codex",
    }
    assert sizes["large"]["pick"]["entry"]["effort"] == "high"
    assert sizes["medium"]["pick"]["source_size"] == "large"
    assert sizes["medium"]["reason"] == "stepped_up"
    assert sizes["small"]["pick"]["entry"]["effort"] is None
    assert all(row["controls"] == [] for row in sizes.values())


def test_pace_plain_shows_marks_and_reasons_without_color(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        pacing, "peek_active_alias_overrides", lambda now: {"large": object()}
    )
    assert _run("-P") == 0
    output = capsys.readouterr().out
    assert "Usage pacing preview" in output and "\x1b" not in output
    claude = next(line for line in output.splitlines() if "claude" in line)
    assert "#" in claude and "|" in claude and "83%" in claude and "88%" in claude
    assert "over pace" in claude
    assert "claude/opus@xhigh" in output and "claude/opus@high" in output
    assert "to spare" in output and "@medium steps up" in output
    assert output.count("Pacing waits (temporary override)") == 1


def test_edited_pool_uses_written_alias_despite_overrides_and_priority(
    monkeypatch, capsys
) -> None:
    mock_provider_config(
        monkeypatch,
        {
            "model_aliases": {
                "builtin": {
                    "large": "@experts",
                    "xsmall": "codex/pinned",
                },
                "custom": {
                    "experts": {"model": "@expert | 2 codex/other@medium"},
                    "expert": {"model": "agy/custom/model"},
                },
            },
            "pacing": {"prefer": ["agy"]},
        },
    )
    monkeypatch.setenv(
        "SASE_MODEL_ALIAS_OVERRIDES",
        json.dumps({"expert": "claude/opus", "small": "codex/override"}),
    )
    monkeypatch.setattr(
        pacing, "peek_active_alias_overrides", lambda now: {"large": object()}
    )
    priority = TemporaryProviderPriority(1, "codex", _NOW - 10, None, "test")
    context = provider_routing_context_from_parts({}, priority, captured_at=_NOW)
    monkeypatch.setattr(pacing, "peek_provider_routing_context", lambda now: context)
    assert _run("--json") == 0
    preview = json.loads(capsys.readouterr().out)
    sizes = preview["sizes"]
    assert preview["provider_priority"] == "codex"
    assert sizes["small"]["pick"]["entry"] == {
        "provider": "agy",
        "model": "custom/model",
        "effort": None,
        "availability": "preferred",
    }
    assert sizes["small"]["controls"] == ["launch_override", "provider_priority"]
    assert sizes["large"]["controls"] == ["temporary_override", "provider_priority"]
    assert sizes["xsmall"]["controls"] == ["pin", "provider_priority"]
    assert sizes["medium"]["controls"] == ["provider_priority"]


def test_pace_preserves_soft_and_hard_disables(monkeypatch, capsys) -> None:
    disables = {
        name: TemporaryProviderDisable(2, name, _NOW - 10, None, "test", mode)
        for name, mode in (("claude", "soft"), ("codex", "hard"))
    }
    context = provider_routing_context_from_parts(disables, None, captured_at=_NOW)
    monkeypatch.setattr(pacing, "peek_provider_routing_context", lambda now: context)
    assert _run("-j") == 0
    preview = json.loads(capsys.readouterr().out)
    rows = {row["provider"]: row for row in preview["providers"]}
    assert rows["claude"]["availability"] == "sparing"
    assert rows["codex"]["availability"] == "unavailable"
    assert preview["sizes"]["xlarge"]["pick"]["entry"]["provider"] == "claude"
    assert preview["sizes"]["large"]["pick"]["entry"]["provider"] == "agy"


def test_pace_no_readings_leaves_normal_routing(monkeypatch, capsys) -> None:
    monkeypatch.setattr(usage_handler, "_load_provider_usage_read", lambda: _read({}))
    assert _run("--plain") == 0
    output = capsys.readouterr().out
    assert "unknown" in output
    assert "No usable weekly readings" in output
    assert output.count("Normal routing") == 5
