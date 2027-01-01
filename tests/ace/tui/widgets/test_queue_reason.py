"""Every wording of why a queued agent has not started."""

from __future__ import annotations

import sys

import pytest

from sase.ace.tui.widgets.prompt_panel._queue_reason import (
    CANNOT_START_STYLE,
    QueueReason,
    QueueReasonFacts,
    QueueShare,
    format_units,
    queue_reason,
)

_HOLD = {
    "code": "hold-barrier",
    "message": "held by agent:lead (expires in 2h)",
}


def _facts(*codes: str | dict[str, object], **overrides: object) -> QueueReasonFacts:
    values: dict[str, object] = {
        "weight": 4.0,
        "limit": 16.0,
        "own_limit": True,
        "machine_limit": 32.0,
        "in_use": 23.0,
        "blockers": tuple(
            {"code": code} if isinstance(code, str) else code for code in codes
        ),
    }
    values.update(overrides)
    return QueueReasonFacts(**values)  # type: ignore[arg-type]


def _reason(facts: QueueReasonFacts) -> QueueReason:
    reason = queue_reason(facts)
    assert reason is not None
    return reason


@pytest.mark.parametrize(
    ("facts", "long", "short"),
    [
        (
            _facts("insufficient-capacity", shortfall=11.0),
            "waiting for 11 units to free up (needs 4, 23 in use, own limit 16)",
            "waiting for 11 units",
        ),
        (
            _facts("insufficient-capacity", shortfall=1.0),
            "waiting for 1 unit to free up (needs 4, 23 in use, own limit 16)",
            "waiting for 1 unit",
        ),
        (
            _facts("insufficient-capacity", shortfall=23.0, limit=4.0),
            "waiting for all 23 units in use to free up (needs 4, own limit 4)",
            "waiting for all 23 units",
        ),
        (
            _facts("insufficient-capacity", shortfall=1.0, in_use=1.0, limit=4.0),
            "waiting for the 1 unit in use to free up (needs 4, own limit 4)",
            "waiting for 1 unit",
        ),
        (
            _facts(eligible=True, own_limit=False, limit=32.0),
            "ready to start (needs 4, 23 in use, machine limit 32)",
            "ready to start",
        ),
        (
            _facts("queue-order"),
            "fits now, waiting its turn (needs 4, 23 in use, own limit 16)",
            "waiting its turn",
        ),
        (
            _facts("deference-window"),
            "fits now, briefly yielding to higher priority "
            "(needs 4, 23 in use, own limit 16)",
            "yielding to priority",
        ),
        (
            _facts(_HOLD),
            "held by agent:lead (expires in 2h)",
            "held by agent:lead (expires in 2h)",
        ),
        (
            _facts("weight-exceeds-limit", weight=8.0, limit=5.0, own_limit=False),
            "cannot start: needs 8 units, but the machine limit is 5",
            "cannot start",
        ),
        (
            _facts("invalid-request-weight", weight=None),
            "cannot start: its weight is not valid",
            "cannot start",
        ),
        (
            _facts("invalid-capacity-limit"),
            "cannot start: the machine limit is not valid",
            "cannot start",
        ),
        (
            _facts("capacity-overflow"),
            "cannot start because the total load is too large to calculate",
            "cannot start",
        ),
        (
            _facts("capacity-snapshot-invalid"),
            "waiting: this machine's load cannot be counted right now",
            "load unknown",
        ),
        (
            _facts({"code": "new-rule", "message": "A new rule applies."}),
            "A new rule applies",
            "A new rule applies",
        ),
        (_facts({"code": "new-rule"}), "blocked: new rule", "blocked: new rule"),
    ],
)
def test_each_blocker_has_a_sentence_and_a_short_form(
    facts: QueueReasonFacts, long: str, short: str
) -> None:
    reason = _reason(facts)
    assert (reason.long.plain, reason.short) == (long, short)
    assert reason.cannot_start is long.startswith("cannot start")


@pytest.mark.parametrize(
    ("limit", "drawn", "is_share", "raised"),
    [(16.0, "16*", True, False), (20.0, "20", False, True)],
)
def test_only_a_shares_own_number_gets_a_star(
    limit: float, drawn: str, is_share: bool, raised: bool
) -> None:
    facts = _facts(
        "insufficient-capacity",
        shortfall=11.0,
        limit=limit,
        share=QueueShare("0.5x", 16.0),
    )
    reason = _reason(facts)
    assert reason.long.plain == (
        f"waiting for 11 units to free up (needs 4, 23 in use, own limit {drawn})"
    )
    assert reason.short == "waiting for 11 units"
    assert reason.states_own_limit
    assert (facts.limit_is_share, facts.raises_share) == (is_share, raised)


def test_a_machine_limit_never_gets_a_star() -> None:
    reason = _reason(_facts("queue-order", own_limit=False, limit=32.0))
    assert reason.long.plain.endswith("machine limit 32)")
    assert not reason.states_own_limit


@pytest.mark.parametrize("in_use", [16.0, 23.0])
@pytest.mark.parametrize("shortfall", [0.0, 7.0])
def test_zero_weight_needs_the_load_below_a_positive_limit(
    in_use: float, shortfall: float
) -> None:
    reason = _reason(
        _facts("insufficient-capacity", weight=0.0, in_use=in_use, shortfall=shortfall)
    )
    assert reason.long.plain == (
        f"waiting for use to fall below 16 units (needs 0, {in_use:g} in use, "
        "own limit 16)"
    )
    assert reason.short == "needs load below 16"


def test_zero_weight_under_a_legacy_zero_limit_waits_for_everything() -> None:
    reason = _reason(
        _facts("insufficient-capacity", weight=0.0, limit=0.0, shortfall=23.0)
    )
    assert reason.long.plain == (
        "waiting for all 23 units in use to free up (needs 0, own limit 0)"
    )


@pytest.mark.parametrize(
    "shortfall", [None, 0.0, 1e-13, float("inf"), float("nan"), sys.float_info.max]
)
def test_an_unusable_shortfall_is_never_quoted(shortfall: float | None) -> None:
    reason = _reason(_facts("insufficient-capacity", shortfall=shortfall))
    assert reason.long.plain == (
        "waiting for units to free up (needs 4, 23 in use, own limit 16)"
    )
    assert reason.short == "waiting for units"


def test_the_shortfall_is_only_quoted_for_missing_capacity() -> None:
    reason = _reason(_facts("queue-order", shortfall=11.0))
    assert "11" not in reason.long.plain


def test_unknown_facts_are_left_out() -> None:
    bare = QueueReasonFacts(blockers=({"code": "insufficient-capacity"},))
    assert _reason(bare).long.plain == "waiting for units to free up"
    assert queue_reason(QueueReasonFacts()) is None
    # Missing blockers are not a promise that the agent can start.
    assert queue_reason(_facts()) is None


def test_several_blockers_read_in_order_without_repeats() -> None:
    reason = _reason(
        _facts(
            "capacity-condition",
            "insufficient-capacity",
            _HOLD,
            dict(_HOLD),
            shortfall=11.0,
        )
    )
    assert reason.long.plain == (
        "held by agent:lead (expires in 2h) · waiting for 11 units to free up "
        "(needs 4, 23 in use, own limit 16)"
    )
    assert reason.short == "held by agent:lead (expires in 2h)"

    first = _reason(_facts(_HOLD, "invalid-capacity-limit"))
    assert first.short == "cannot start"
    assert first.long.plain.startswith("cannot start: the machine limit is not valid ·")
    assert first.short_style == CANNOT_START_STYLE


def test_nothing_is_worked_out_from_an_invalid_weight_or_load() -> None:
    weight = _reason(
        _facts(
            "invalid-request-weight",
            "insufficient-capacity",
            "weight-exceeds-limit",
            weight=None,
            shortfall=11.0,
        )
    )
    assert weight.long.plain == "cannot start: its weight is not valid"
    load = _reason(
        _facts("capacity-snapshot-invalid", "insufficient-capacity", shortfall=11.0)
    )
    assert load.long.plain == "waiting: this machine's load cannot be counted right now"


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (1.0, "1 unit"),
        (4.0, "4 units"),
        (0.0, "0 units"),
        (0.1 + 0.7, "0.8 units"),
        (1.0 - 0.2, "0.8 units"),
        (3.0 * 0.1 + 0.7, "1 unit"),
    ],
)
def test_units_match_their_number_without_float_noise(value: float, text: str) -> None:
    assert format_units(value) == text
