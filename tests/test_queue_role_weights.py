"""Project roles and the turn-weight precedence table."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.core.runner_slots import project_roles, resolve_turn_queue_weight
from tests._queue_role_weight_helpers import ROLE_WEIGHTS, role_weights


def test_only_the_worker_has_a_shipped_weight_of_its_own() -> None:
    from importlib.resources import files

    from sase.config.loading import load_default_config

    settings = {
        name: dict(role) for name, role in load_default_config(files)["roles"].items()
    }
    assert all(role.pop("description") for role in settings.values())
    assert settings == {
        "worker": {"weight": 2},
        "planner": {},
        "researcher": {},
        "default": {"weight": 1, "capacity": None},
    }


@pytest.mark.parametrize("value", [0, -1, True, "4", float("inf"), float("nan"), [4]])
def test_invalid_settings_warn_and_fall_back_per_field(
    value: object, caplog: pytest.LogCaptureFixture
) -> None:
    with patch(
        "sase.core.runner_slots._queue_weight._role_config",
        return_value={
            "default": {"weight": 2, "capacity": 10, "description": "general"},
            "worker": {"weight": value, "capacity": "oops", "description": False},
            "bad-role": {},
            "review_2": {"weight": 3},
        },
    ):
        assert set(project_roles(None)) == {
            "worker",
            "default",
            "planner",
            "researcher",
            "review_2",
        }
        result = resolve_turn_queue_weight(predecessor=None, turn_role="worker")
        assert (result.weight, result.capacity, result.description) == (
            2,
            10,
            "general",
        )
    for field in ("worker.weight", "worker.capacity", "worker.description", "bad-role"):
        assert f"roles.{field}" in caplog.text


@pytest.mark.parametrize("invalid", [None, [], {"worker": 4}])
def test_a_malformed_section_has_builtin_roles(invalid: object) -> None:
    with patch(
        "sase.core.runner_slots._queue_weight._role_config", return_value=invalid
    ):
        assert project_roles(None)["worker"] == {}


PLANNER = {"queue_weight": 2.0, "agent_session_role": "plan"}
CODER = {
    "queue_weight": 4.0,
    "queue_weight_explicit": True,
    "agent_role": "worker",
    "agent_session_role": "code",
}


@pytest.mark.parametrize(
    ("request_fields", "expected"),
    [
        # panel > prompt > role > the turn before > 1
        (
            {
                "predecessor": PLANNER,
                "turn_role": "worker",
                "prompt_weight": 3.0,
                "panel_weight": 5.0,
            },
            (5.0, True, "worker", "panel", True),
        ),
        (
            {"predecessor": PLANNER, "turn_role": "worker", "prompt_weight": 3.0},
            (3.0, True, "worker", "prompt", True),
        ),
        (
            {"predecessor": PLANNER, "turn_role": "worker"},
            (4.0, True, "worker", "role", True),
        ),
        (
            {"predecessor": PLANNER, "turn_role": None},
            (2.0, False, "default", "predecessor", False),
        ),
        (
            {"predecessor": {}, "turn_role": None},
            (1.0, False, "default", "predecessor", False),
        ),
        (
            {"predecessor": None, "turn_role": None},
            (1.0, False, "default", "default", True),
        ),
        # A later turn keeps the role, whatever it is called.
        (
            {"predecessor": CODER, "turn_role": "worker"},
            (4.0, True, "worker", "predecessor", False),
        ),
        (
            {"predecessor": CODER, "turn_role": None, "prompt_weight": 2.0},
            (2.0, True, "worker", "prompt", True),
        ),
        # A coder that started without a role weight does not start one later.
        (
            {
                "predecessor": {"queue_weight": 1.0, "agent_session_role": "code"},
                "turn_role": "worker",
            },
            (1.0, True, "worker", "predecessor", False),
        ),
        # Zero is a choice, not a missing weight.
        (
            {"predecessor": PLANNER, "turn_role": "worker", "prompt_weight": 0.0},
            (0.0, True, "worker", "prompt", True),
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
            (4.0, True, "worker", "predecessor", False),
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


def test_a_different_role_without_a_weight_uses_default() -> None:
    with role_weights({}):
        resolved = resolve_turn_queue_weight(predecessor=PLANNER, turn_role="worker")
    assert (resolved.weight, resolved.explicit, resolved.role) == (1.0, True, "worker")
    assert resolved.starts_role
    assert resolved.acquires_claim


def test_the_shipped_schema_accepts_the_setting() -> None:
    import json

    import jsonschema

    import sase.config

    schema = json.loads(
        (Path(sase.config.__file__).parent / "sase.schema.json").read_text("utf-8")
    )
    section = schema["properties"]["roles"]
    jsonschema.validate(
        {
            "worker": {"weight": 4, "capacity": "0.75x"},
            "custom_2": {"description": None, "capacity": "5/8"},
        },
        section,
    )
    for invalid in (
        {"worker": {"weight": 0}},
        {"worker": {"weight": "4"}},
        {"planner": 1},
        {"Bad-name": {}},
        {"custom": {"capacity": 0}},
        {"custom": {"capacity": "0.00x"}},
        {"custom": {"capacity": "0/8"}},
        {"custom": {"capacity": "5/0"}},
        {"custom": {"capacity": "1001/8"}},
        {"custom": {"capacity": "5/1001"}},
        {"a": {"unknown": 1}},
    ):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(invalid, section)


def test_project_roles_ignore_cwd_and_follow_each_field_across_layers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.config.core import (
        set_include_local_config,
        load_merged_config_for_local_path,
    )

    # The selected primary and the process cwd disagree. The service host
    # normally disables the local layer altogether.
    user = tmp_path / "user"
    user.mkdir()
    (user / "sase.yml").write_text(
        "timezone: UTC\nroles:\n  worker: {capacity: 0.75x, description: user}\n"
        "  default: {weight: 3, capacity: 6}\n  custom: {weight: null}\n"
    )
    overlay = user / "sase_machine.yml"
    overlay.write_text("roles: {worker: {description: machine}}\n")
    other = tmp_path / "other"
    (other / "sase").mkdir(parents=True)
    local = other / "sase/sase.yml"
    local.write_text(
        "timezone: Europe/London\nroles:\n  worker: {weight: 4, capacity: 2, description: local}\n"
        "  custom: {weight: 7, description: review}\n"
    )
    (tmp_path / "sase.yml").write_text("roles: {worker: {weight: 99}}\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    spec = tmp_path / ".sase/projects/other/other.sase"
    spec.parent.mkdir(parents=True)
    spec.write_text(f"WORKSPACE_DIR: {other}\n")
    monkeypatch.setattr("sase.config.core.CONFIG_DIR", user)
    monkeypatch.setattr(
        "sase.config._sources.selected_overlay_paths", lambda: [overlay]
    )
    set_include_local_config(False)
    try:
        worker = resolve_turn_queue_weight(
            predecessor=None, turn_role="worker", project="other"
        )
        assert (
            worker.weight,
            worker.capacity,
            worker.capacity_multiplier,
            worker.description,
        ) == (4.0, None, 0.75, "machine")
        custom = resolve_turn_queue_weight(
            predecessor=None, turn_role="custom", project="other"
        )
        assert (custom.weight, custom.capacity, custom.description) == (3, 6, "review")
        assert load_merged_config_for_local_path(local)["timezone"] == "Europe/London"
        local.write_text("roles: {worker: {weight: 8}}\n")
        assert (
            resolve_turn_queue_weight(
                predecessor=None, turn_role="worker", project="other"
            ).weight
            == 8
        )
        # The built-in worker weight comes before the user's ``default`` role.
        assert (
            resolve_turn_queue_weight(
                predecessor=None, turn_role="worker", project=None
            ).weight
            == 2
        )
    finally:
        set_include_local_config(True)


def test_inventory_reports_the_winning_role_source() -> None:
    from sase.config.core import ConfigLayer
    from sase.config.inventory import build_config_inventory

    layers = [
        ConfigLayer(
            name=name,
            path=None,
            exists=True,
            list_strategy="concatenate",
            data={"roles": {"worker": {"weight": weight}}, "timezone": name},
        )
        for name, weight in (
            ("default", 1),
            ("user", 2),
            ("overlay:mine", 4),
            ("local", 8),
        )
    ]
    schema = {
        "type": "object",
        "properties": {
            "roles": {
                "type": "object",
                "properties": {
                    "worker": {
                        "type": "object",
                        "properties": {"weight": {"type": "number"}},
                    }
                },
            },
            "timezone": {"type": "string"},
        },
    }
    with patch("sase.config.inventory.load_config_layers", return_value=layers):
        inventory = build_config_inventory(schema=schema)
    weight = inventory.field("roles.worker.weight")
    assert weight.effective_value == 4
    assert [item.layer for item in weight.contributions if item.winning] == [
        "overlay:mine"
    ]
    assert inventory.field("timezone").effective_value == "local"


@pytest.mark.parametrize("role", ["coder", "epic_phase", "epic_land"])
def test_legacy_live_turn_keeps_its_role_weight_and_claim(role: str) -> None:
    with role_weights(ROLE_WEIGHTS):
        turn = resolve_turn_queue_weight(
            predecessor={"queue_weight_role": role, "queue_weight": 2.5},
            turn_role="worker",
        )
    assert (turn.role, turn.weight, turn.acquires_claim) == ("worker", 2.5, False)
