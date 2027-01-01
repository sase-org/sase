"""Coverage for the shared `%queue` / `%q` contract."""

from __future__ import annotations

import math
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from sase.core.agent_launch_facade import (
    agent_unit_dispatch_prompt,
    plan_typed_launch_units,
)
from sase.core.agent_launch_wire import AgentUnitWire
from sase.macro.directives import DirectiveError, extract_prompt_directives
from sase.macro.queue_directive import (
    QueueCapacityMultiplier,
    queue_admission_limit,
    queue_capacity_json_fields,
    raise_capacity_to_weight,
    collect_queue_fields,
    format_queue_capacity_multiplier,
    format_queue_directive,
    _validate_queue_capacity,
    validate_queue_capacity_or_multiplier,
)
from sase.macro.queue_units import queue_multiplier_units


ROOT = Path(__file__).resolve().parents[1]
WEIGHTED_CAPACITY_CORE_FLOOR = (0, 33, 0)
_CORE_FLOOR_RE = re.compile(
    r"^sase-core-rs(?:==|>=)(\d+(?:\.\d+)*)(?:,<\d+(?:\.\d+)*)?$"
)


def _declared_core_floor() -> tuple[int, ...]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for dependency in data["project"]["dependencies"]:
        match = _CORE_FLOOR_RE.match(dependency)
        if match is not None:
            return tuple(int(part) for part in match.group(1).split("."))
    raise AssertionError("sase-core-rs dependency is missing from pyproject.toml")


def test_sase_core_rs_floor_is_published_queue_directive_release() -> None:
    assert _declared_core_floor() >= WEIGHTED_CAPACITY_CORE_FLOOR


def test_queue_adapter_collects_and_formats_through_rust() -> None:
    result = collect_queue_fields(
        [
            {
                "source": "%q:5",
                "source_span": [0, 4],
                "args": [{"value": "5"}],
                "has_plus_suffix": False,
            },
            {
                "source": "%queue(p=20, w=0.25)",
                "source_span": [5, 26],
                "args": [
                    {"name": "p", "value": "20"},
                    {"name": "w", "value": "0.25"},
                ],
                "has_plus_suffix": False,
            },
        ]
    )
    assert result["errors"] == []
    assert result["fields"] == {"capacity": 5, "priority": 20, "weight": 0.25}
    assert (
        format_queue_directive(capacity=5, priority=20, weight=0.25)
        == "%queue(capacity=5, priority=20, weight=0.25)"
    )
    duplicate = collect_queue_fields(
        [
            {
                "source": "%q(5, capacity=5)",
                "source_span": [0, 17],
                "args": [
                    {"value": "5"},
                    {"name": "capacity", "value": "5"},
                ],
                "has_plus_suffix": False,
            }
        ]
    )
    assert duplicate["fields"] is None
    assert duplicate["errors"][0]["code"] == "duplicate-queue-field"
    obsolete = collect_queue_fields(
        [
            {
                "source": "%q(3, runners=3)",
                "source_span": [0, 16],
                "args": [
                    {"value": "3"},
                    {"name": "runners", "value": "3"},
                ],
                "has_plus_suffix": False,
            }
        ]
    )
    assert obsolete["fields"] is None
    assert obsolete["errors"][0]["code"] == "obsolete-queue-runners"
    assert "capacity=" in obsolete["errors"][0]["message"]


def test_queue_weight_extracts_unconditionally() -> None:
    cleaned, directives = extract_prompt_directives("%q(w=0.25)\nDo work")

    assert cleaned == "Do work"
    assert directives.queue_weight == 0.25
    assert directives.queue_weight_explicit is True


def test_capacity_multiplier_extracts_formats_and_rebuilds() -> None:
    parsed = validate_queue_capacity_or_multiplier("1.50x")
    cleaned, directives = extract_prompt_directives("%q(1.5x, w=0.25)\nDo work")
    plan = plan_typed_launch_units(
        "%q(1.5x, w=0.25)\nDo work",
        selected_project="sase",
    )
    agent = plan.units[0].payload
    assert isinstance(agent, AgentUnitWire)
    rebuilt = agent_unit_dispatch_prompt(agent)

    assert parsed == QueueCapacityMultiplier(1.5)
    assert format_queue_capacity_multiplier(1.5) == "1.5x"
    assert format_queue_directive(capacity_multiplier=1.5, weight=0.25) == (
        "%queue(capacity=1.5x, weight=0.25)"
    )
    assert cleaned == "Do work"
    assert directives.queue_capacity is None
    assert directives.queue_capacity_multiplier == 1.5
    assert agent.queue_capacity is None
    assert agent.queue_capacity_multiplier == 1.5
    assert "%queue(capacity=1.5x, weight=0.25)" in rebuilt


@pytest.mark.parametrize(
    ("source", "value", "canonical"),
    [
        ("%q:3/4", 0.75, "%queue(capacity=0.75x)"),
        ("%q(3/4)", 0.75, "%queue(capacity=0.75x)"),
        ("%q(20/32, w=2)", 0.625, "%queue(capacity=5/8, weight=2)"),
        ("%q(capacity=1/3)", 1 / 3, "%queue(capacity=1/3)"),
    ],
)
def test_fraction_capacity_round_trip(
    source: str, value: float, canonical: str
) -> None:
    cleaned, directives = extract_prompt_directives(f"{source}\nDo work")
    assert cleaned == "Do work"
    assert directives.queue_capacity is None
    assert directives.queue_capacity_multiplier == value
    rewritten = format_queue_directive(
        capacity_multiplier=directives.queue_capacity_multiplier,
        weight=directives.queue_weight if directives.queue_weight_explicit else None,
    )
    assert rewritten == canonical
    _, reparsed = extract_prompt_directives(canonical)
    assert reparsed.queue_capacity_multiplier == value
    assert reparsed.queue_weight == directives.queue_weight


def test_three_quarters_matches_the_decimal_multiplier() -> None:
    fraction = validate_queue_capacity_or_multiplier("3/4")
    assert fraction == validate_queue_capacity_or_multiplier("0.75x")


@pytest.mark.parametrize(
    ("raw", "hint"),
    [
        ("many", "20.*0.6x.*3/4"),
        ("3/0", "1 to 1000.*3/4"),
        ("3 / 4", "no spaces"),
        ("3/4x", "Drop the x"),
        ("1.125x", "two decimal places"),
        ("0.625x", "two decimal places.*5/8"),
    ],
)
def test_capacity_errors_suggest_a_correction(raw: str, hint: str) -> None:
    with pytest.raises(ValueError, match=hint):
        validate_queue_capacity_or_multiplier(raw)
    with pytest.raises(DirectiveError, match=hint):
        extract_prompt_directives(f"%q({raw})\nDo work")


def test_queue_weight_alias_duplicate_errors() -> None:
    with pytest.raises(DirectiveError, match="Duplicate"):
        extract_prompt_directives("%q(w=1, weight=1)\nDo work")


def test_typed_launch_parses_queue_and_rebuilds_canonical_prompt() -> None:
    plan = plan_typed_launch_units(
        "%w(builder, time=5m) %q(3, p=20, w=2)\nDo work",
        selected_project="sase",
    )
    agent = plan.units[0].payload
    assert isinstance(agent, AgentUnitWire)
    assert agent.wait_runners == 3
    assert agent.wait_priority == 20
    assert agent.queue_weight == 2.0
    assert agent.queue_weight_explicit is True
    rebuilt = agent_unit_dispatch_prompt(agent)
    assert "%queue(capacity=3, priority=20, weight=2)" in rebuilt
    assert "%wait(runners=" not in rebuilt


def test_typed_launch_preserves_explicit_default_weight() -> None:
    plan = plan_typed_launch_units("%q(w=1.0)\nDo work", selected_project="sase")
    agent = plan.units[0].payload
    assert isinstance(agent, AgentUnitWire)
    rebuilt = agent_unit_dispatch_prompt(agent)

    assert agent.queue_weight == 1.0
    assert agent.queue_weight_explicit is True
    assert "%queue(weight=1)" in rebuilt


def test_typed_launch_rejects_retired_wait_queue_keywords() -> None:
    with pytest.raises(Exception, match="%queue"):
        plan_typed_launch_units(
            "%wait(runners=5)\nDo work",
            selected_project="sase",
        )
    with pytest.raises(Exception, match="%queue"):
        plan_typed_launch_units(
            "%wait(priority=5)\nDo work",
            selected_project="sase",
        )


def _queue_occurrence(source: str, args: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "source": source,
        "source_span": [0, len(source)],
        "args": args,
        "has_plus_suffix": False,
    }


@pytest.mark.parametrize(
    ("spelling", "name", "value"),
    [("%q(w=0)", "w", "0"), ("%queue(weight=0.0)", "weight", "0.0")],
)
def test_zero_weight_directive_collects_through_rust(
    spelling: str, name: str, value: str
) -> None:
    result = collect_queue_fields(
        [_queue_occurrence(spelling, [{"name": name, "value": value}])]
    )

    assert result["errors"] == []
    assert isinstance(result["fields"], dict)
    weight = result["fields"]["weight"]
    assert weight == 0.0
    assert math.copysign(1.0, weight) == 1.0


def test_zero_weight_with_capacity_budget_collects_through_rust() -> None:
    result = collect_queue_fields(
        [_queue_occurrence("%q(1, w=0)", [{"value": "1"}, {"name": "w", "value": "0"}])]
    )

    assert result["errors"] == []
    assert result["fields"] == {"capacity": 1, "weight": 0.0}


def test_negative_zero_weight_still_rejected() -> None:
    result = collect_queue_fields(
        [_queue_occurrence("%q(w=-0)", [{"name": "w", "value": "-0"}])]
    )

    assert result["fields"] is None
    assert result["errors"][0]["code"] == "invalid-queue-weight"


def test_format_zero_weight_emits_weight_zero() -> None:
    assert format_queue_directive(weight=0.0) == "%queue(weight=0)"


def test_zero_weight_extracts_explicit() -> None:
    cleaned, directives = extract_prompt_directives("%q(w=0)\nDo work")

    assert cleaned == "Do work"
    assert directives.queue_weight == 0.0
    assert directives.queue_weight_explicit is True


def test_typed_launch_dispatch_prompt_carries_zero_weight() -> None:
    plan = plan_typed_launch_units("%q(w=0)\nDo work", selected_project="sase")
    agent = plan.units[0].payload
    assert isinstance(agent, AgentUnitWire)
    assert agent.queue_weight == 0.0
    assert agent.queue_weight_explicit is True
    rebuilt = agent_unit_dispatch_prompt(agent)

    assert "%queue(weight=0)" in rebuilt


def test_validate_queue_capacity_rejects_booleans_and_invalid_numbers() -> None:
    assert _validate_queue_capacity("3") == 3
    assert _validate_queue_capacity(4294967295) == 4294967295
    with pytest.raises(ValueError, match="at least 1|positive"):
        _validate_queue_capacity(0)
    with pytest.raises(ValueError, match="boolean"):
        _validate_queue_capacity(True)
    with pytest.raises(ValueError, match="boolean"):
        _validate_queue_capacity(False)
    with pytest.raises(ValueError, match="positive integer"):
        _validate_queue_capacity(1.5)
    with pytest.raises(ValueError, match="positive integer"):
        _validate_queue_capacity(-1)
    with pytest.raises(ValueError):
        _validate_queue_capacity("4294967296")
    with pytest.raises(ValueError):
        _validate_queue_capacity("true")


@pytest.mark.parametrize(
    ("capacity", "multiplier", "weight", "limit", "expected"),
    [
        (None, 1.5, 1.0, 5.0, 8.0),
        (None, 0.5, 4.0, 4.0, 4.0),
        (None, 1.5, 1.0, None, None),
        (1, None, 1.25, None, 1.25),
        (6, None, 4.0, 5.0, 6.0),
    ],
)
def test_the_admission_limit_resolves_and_lifts_an_authored_budget(
    capacity: int | None,
    multiplier: float | None,
    weight: float,
    limit: float | None,
    expected: float | None,
) -> None:
    assert (
        queue_admission_limit(
            capacity=capacity,
            explicit=capacity is not None,
            multiplier=multiplier,
            weight=weight,
            effective_limit=limit,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("capacity", "weight", "expected"),
    [(1, 4.0, 4), (1, 1.25, 1), (2, 2.5, 2), (5, 4.0, 5), (1, 0.0, 1)],
)
def test_only_an_integer_weight_is_written_into_the_budget(
    capacity: int, weight: float, expected: int
) -> None:
    assert raise_capacity_to_weight(capacity, weight) == expected


@pytest.mark.parametrize(
    ("raw", "expected", "text"),
    [
        ("0.6x", QueueCapacityMultiplier(0.6), "0.6x"),
        (".6x", QueueCapacityMultiplier(0.6), "0.6x"),
        ("0.60x", QueueCapacityMultiplier(0.6), "0.6x"),
        ("2x", QueueCapacityMultiplier(2.0), "2x"),
        ("3/4", QueueCapacityMultiplier(0.75), "0.75x"),
        ("20/32", QueueCapacityMultiplier(0.625), "5/8"),
        ("1/3", QueueCapacityMultiplier(1 / 3), "1/3"),
        ("3", 3, "3"),
        (3, 3, "3"),
    ],
)
def test_a_capacity_is_units_or_a_multiplier(
    raw: object, expected: object, text: str
) -> None:
    parsed = validate_queue_capacity_or_multiplier(raw)

    assert parsed == expected
    assert type(parsed) is type(expected)
    assert str(parsed) == text
    assert validate_queue_capacity_or_multiplier(parsed) is parsed
    assert format_queue_directive(capacity=parsed, weight=2) == (
        f"%queue(capacity={text}, weight=2)"
    )


@pytest.mark.parametrize(
    "raw", ["0x", "1.5", "1.5X", "150%", "x", "0", "", True, 1.5, None]
)
def test_an_invalid_capacity_or_multiplier_is_rejected(raw: object) -> None:
    with pytest.raises(ValueError, match="capacity"):
        validate_queue_capacity_or_multiplier(raw)


@pytest.mark.parametrize("raw", ["1.5x", "3/4"])
def test_the_integer_validator_still_rejects_a_multiplier(raw: str) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        _validate_queue_capacity(raw)


@pytest.mark.parametrize("value", [0.0, -1.0, 1.0001, math.nan, math.inf, True])
def test_a_multiplier_cannot_hold_an_invalid_value(value: float) -> None:
    with pytest.raises(ValueError, match="multiplier"):
        QueueCapacityMultiplier(value)


def test_a_directive_takes_one_multiplier() -> None:
    with pytest.raises(ValueError, match="once"):
        format_queue_directive(
            capacity=QueueCapacityMultiplier(0.6), capacity_multiplier=1.5
        )


def test_capacity_json_fields_keep_the_integer_key_integer_only() -> None:
    assert queue_capacity_json_fields(None) == {}
    assert queue_capacity_json_fields(3) == {"capacity": 3}
    assert queue_capacity_json_fields(QueueCapacityMultiplier(0.6)) == {
        "capacity_multiplier": 0.6
    }


@pytest.mark.parametrize(
    ("multiplier", "limit", "units"),
    [
        (0.6, 20, 12.0),
        (0.6, 32, 20.0),
        (0.1, 32, 4.0),
        (1.15, 3.0, 4.0),
        (1.5, 5.0, 8.0),
        (1.0001, 32, None),
        (1.125, 32, 36.0),
        (1 / 3, 32, 11.0),
        (41 / 800, 20, 2.0),
        (5 / 8, 20, 13.0),
        (7 / 8, 20, 18.0),
        (5 / 8, 28, 18.0),
        (0.28, 25, 7.0),
        (0.6, 0, None),
        (0.6, -4.0, None),
        (0.6, None, None),
        (0.6, True, None),
        (0.6, math.inf, None),
        (0.6, math.nan, None),
        (None, 20, None),
        (True, 20, None),
        (0, 20, None),
        (-1.5, 20, None),
        (math.nan, 20, None),
        ("many", 20, None),
    ],
)
def test_multiplier_units_are_the_rounded_product_or_unknown(
    multiplier: object, limit: object, units: float | None
) -> None:
    assert queue_multiplier_units(multiplier, limit) == units
