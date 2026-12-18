"""Typed escalation config and its generated schema contract."""

from __future__ import annotations

from typing import Any

import pytest
from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError

from sase.config.escalation import (
    DEFAULT_ESCALATION_LADDER,
    EscalationConfig,
    EscalationFloorsConfig,
    get_escalation_config,
)
from tests._config_schema_helpers import schema


def _patch_config(
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, Any],
) -> None:
    monkeypatch.setattr("sase.config.escalation.load_merged_config", lambda: config)


def test_escalation_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_config(monkeypatch, {})

    config = get_escalation_config()

    assert config == EscalationConfig()
    assert config.floors == EscalationFloorsConfig(
        question="@xlarge",
        tale_plan="@large",
        epic_plan="@large",
        legend_plan="@xlarge",
        strand="@xlarge",
    )
    assert config.floors.as_wire() == {
        "question": "@xlarge",
        "tale_plan": "@large",
        "epic_plan": "@large",
        "legend_plan": "@xlarge",
        "strand": "@xlarge",
    }
    assert config.ladder == DEFAULT_ESCALATION_LADDER
    assert config.top_models == (
        "claude/claude-fable-*",
        "agy/gemini-4-carbon-high",
    )
    assert config.respect_pinned_models is True
    assert config.strand_causes == ("kept", "unclosed")
    assert config.strand_chop_enabled is True
    assert config.max_incidents_per_session == 1


def test_custom_floors_and_null_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_config(
        monkeypatch,
        {
            "escalation": {
                "floors": {
                    "question": None,
                    "tale_plan": "small",
                    "epic_plan": "@large",
                    "strand": "xlarge",
                },
                "ladder": ["xsmall", "small", "large"],
                "top_models": [],
                "respect_pinned_models": False,
                "strand_causes": ["kept"],
                "strand_chop_enabled": True,
                "max_incidents_per_session": 3,
            }
        },
    )

    config = get_escalation_config()

    assert config.floors.question is None
    assert config.floors.tale_plan == "@small"
    assert config.floors.epic_plan == "@large"
    assert config.floors.legend_plan == "@xlarge"
    assert config.floors.strand == "@xlarge"
    assert config.ladder == ("@xsmall", "@small", "@large")
    assert config.top_models == ()
    assert config.respect_pinned_models is False
    assert config.strand_causes == ("kept",)
    assert config.strand_chop_enabled is True
    assert config.max_incidents_per_session == 3


def test_schema_accepts_escalation_policy() -> None:
    Draft7Validator(schema()).validate(
        {
            "escalation": {
                "floors": {
                    "question": "@xlarge",
                    "tale_plan": "@large",
                    "epic_plan": "@large",
                    "legend_plan": "@xlarge",
                    "strand": None,
                },
                "ladder": list(DEFAULT_ESCALATION_LADDER),
                "top_models": [
                    "claude/claude-fable-*",
                    "agy/gemini-4-carbon-high",
                ],
                "respect_pinned_models": True,
                "strand_causes": ["kept", "unclosed"],
                "strand_chop_enabled": False,
                "max_incidents_per_session": 1,
            }
        }
    )


@pytest.mark.parametrize(
    "config",
    [
        {"escalation": {"unknown": True}},
        {"escalation": {"floors": {"question": "@bogus space"}}},
        {"escalation": {"max_incidents_per_session": 0}},
        {"escalation": {"strand_causes": ["failed"]}},
    ],
)
def test_schema_rejects_invalid_escalation_policy(config: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Draft7Validator(schema()).validate(config)
