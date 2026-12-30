"""The ``queue.role_weights`` setting and the turn-weight precedence table."""

from __future__ import annotations

from typing import Any

import pytest

from sase.core.runner_slots import queue_role_weights, resolve_turn_queue_weight
from tests._queue_role_weight_helpers import ROLE_WEIGHTS, role_weights


def test_the_default_setting_has_no_role_weight() -> None:
    from importlib.resources import files

    from sase.config.loading import load_default_config

    shipped = load_default_config(files)["queue"]["role_weights"]
    assert shipped == {"coder": None, "epic_phase": None, "epic_land": None}
    with role_weights(shipped):
        assert queue_role_weights() == {}


def test_configured_roles_are_read_and_unset_ones_left_out() -> None:
    with role_weights({"coder": 4, "epic_phase": 2.5, "epic_land": None}):
        assert queue_role_weights() == {"coder": 4.0, "epic_phase": 2.5}


@pytest.mark.parametrize("value", [0, -1, True, "4", float("inf"), float("nan"), [4]])
def test_an_invalid_role_weight_is_ignored_with_a_warning(
    value: object, caplog: pytest.LogCaptureFixture
) -> None:
    with role_weights({"coder": value, "epic_land": 3}):
        assert queue_role_weights() == {"epic_land": 3.0}
    assert "queue.role_weights.coder" in caplog.text


@pytest.mark.parametrize("queue", [None, [], {"role_weights": 4}])
def test_a_malformed_section_has_no_role_weights(
    queue: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.config.load_merged_config", lambda: {"queue": queue})
    assert queue_role_weights() == {}


PLANNER = {"queue_weight": 2.0, "agent_session_role": "plan"}
CODER = {
    "queue_weight": 4.0,
    "queue_weight_explicit": True,
    "queue_weight_role": "coder",
    "agent_session_role": "code",
}


@pytest.mark.parametrize(
    ("request_fields", "expected"),
    [
        # panel > prompt > role > the turn before > 1
        (
            {
                "predecessor": PLANNER,
                "turn_role": "coder",
                "prompt_weight": 3.0,
                "panel_weight": 5.0,
            },
            (5.0, True, "coder", "panel", True),
        ),
        (
            {"predecessor": PLANNER, "turn_role": "coder", "prompt_weight": 3.0},
            (3.0, True, "coder", "prompt", True),
        ),
        (
            {"predecessor": PLANNER, "turn_role": "coder"},
            (4.0, True, "coder", "role", True),
        ),
        (
            {"predecessor": PLANNER, "turn_role": None},
            (2.0, False, None, "predecessor", False),
        ),
        ({"predecessor": {}, "turn_role": None}, (1.0, False, None, "default", False)),
        ({"predecessor": None, "turn_role": None}, (1.0, False, None, "default", True)),
        # A later turn keeps the role, whatever it is called.
        (
            {"predecessor": CODER, "turn_role": "coder"},
            (4.0, True, "coder", "predecessor", False),
        ),
        (
            {"predecessor": CODER, "turn_role": None, "prompt_weight": 2.0},
            (2.0, True, "coder", "prompt", True),
        ),
        # A coder that started without a role weight does not start one later.
        (
            {
                "predecessor": {"queue_weight": 1.0, "agent_session_role": "code"},
                "turn_role": "coder",
            },
            (1.0, False, None, "predecessor", False),
        ),
        # Zero is a choice, not a missing weight.
        (
            {"predecessor": PLANNER, "turn_role": "coder", "prompt_weight": 0.0},
            (0.0, True, "coder", "prompt", True),
        ),
        # A monitor's own zero is not the session's weight.
        (
            {
                "predecessor": {
                    **CODER,
                    "queue_weight": 0.0,
                    "monitor_queue_weight_overridden": True,
                    "monitor_inherited_queue_weight": 4.0,
                    "monitor_inherited_queue_weight_explicit": True,
                },
                "turn_role": None,
            },
            (4.0, True, "coder", "predecessor", False),
        ),
    ],
)
def test_the_precedence_table(
    request_fields: dict[str, Any], expected: tuple[object, ...]
) -> None:
    with role_weights(ROLE_WEIGHTS):
        resolved = resolve_turn_queue_weight(**request_fields)
    assert (
        resolved.weight,
        resolved.explicit,
        resolved.role,
        resolved.source,
        resolved.acquires_claim,
    ) == expected


def test_a_role_without_a_weight_changes_nothing() -> None:
    with role_weights({}):
        resolved = resolve_turn_queue_weight(predecessor=PLANNER, turn_role="coder")
    assert (resolved.weight, resolved.explicit, resolved.role) == (2.0, False, None)
    assert resolved.starts_role
    assert not resolved.acquires_claim


def test_the_shipped_schema_accepts_the_setting() -> None:
    import json
    from pathlib import Path

    import jsonschema

    import sase.config

    schema = json.loads(
        (Path(sase.config.__file__).parent / "sase.schema.json").read_text("utf-8")
    )
    section = schema["properties"]["queue"]
    jsonschema.validate({"role_weights": {"coder": 4, "epic_phase": None}}, section)
    for invalid in ({"coder": 0}, {"coder": "4"}, {"planner": 1}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({"role_weights": invalid}, section)
