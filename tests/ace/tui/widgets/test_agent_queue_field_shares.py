"""The ``Queue:`` field when a limit is a share of the machine limit."""

from __future__ import annotations

import pytest

from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_runner_slots import (
    RunnerCapacitySnapshot,
    RunnerQueueEntry,
)
from sase.ace.tui.widgets._queue_weight_badge import agent_queue_budget_badge
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from sase.ace.tui.widgets.prompt_panel._agent_queue_section import (
    runner_queue_selection,
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_queue_field_helpers import (
    QUEUE_REQUESTED,
    QUEUE_SHORT,
    charged_agent,
    pin_queue_clock,  # noqa: F401 (registers the autouse fixture)
    queue_field,
    scaled_waiter,
)

_HOLD = {"code": "hold-barrier", "message": "held by agent:lead (expires in 2h)"}


def _badge(agent: Agent) -> str:
    badge = agent_queue_budget_badge(agent)
    return "" if badge is None else badge.plain


def test_a_queued_share_is_worked_out_on_its_own_line() -> None:
    section = build_queue_section(
        scaled_waiter(runner_slot_queue_position=1, runner_slot_queue_size=3)
    )
    assert section is not None
    assert [line.plain for line in section.lines] == [
        "#1 of 3 · 5m in queue",
        "waiting for 9 units to free up (needs 4, 29 in use, own limit 24*)",
        "24* = 0.75x of the machine limit 32",
    ]
    assert section.compact is not None
    assert section.compact.plain == "Queue #1/3 · waiting for 9 units"


@pytest.mark.parametrize(
    ("multiplier", "weight", "admission", "badge", "explanation"),
    [
        (0.625, 4.0, 20.0, "c20*", "20* = 5/8 of the machine limit 32"),
        (0.6, 4.0, 20.0, "c20*", "20* = 0.6x of the machine limit 32"),
        (1 / 3, 4.0, 11.0, "c11*", "11* = 1/3 of the machine limit 32"),
        (1.5, 4.0, 48.0, "c48*", "48* = 1.5x of the machine limit 32"),
        (0.1, 4.0, 4.0, "c4*", "4* = 0.1x of the machine limit 32"),
        (
            0.1,
            5.0,
            5.0,
            "c4*",
            "4* = 0.1x of the machine limit 32 · raised to 5 to fit its weight",
        ),
    ],
)
@pytest.mark.parametrize("reported", [True, False])
def test_the_field_explains_the_number_on_the_row(
    multiplier: float,
    weight: float,
    admission: float,
    badge: str,
    explanation: str,
    reported: bool,
) -> None:
    agent = scaled_waiter(
        multiplier,
        queue_weight=weight,
        runner_admission_limit=admission if reported else None,
    )
    lines = queue_field(agent).splitlines()
    assert _badge(agent) == badge
    star = "" if "raised" in explanation else "*"
    assert lines[1].endswith(f", own limit {admission:g}{star})")
    assert lines[2:] == [explanation]
    assert explanation.startswith(f"{badge[1:]} = ")


def test_a_share_above_the_machine_limit_is_gold_with_its_star() -> None:
    section = build_queue_section(scaled_waiter(1.5, runner_admission_limit=48.0))
    assert section is not None
    for line in section.lines[1:]:
        start = line.plain.index("48*")
        assert any(
            span.style == "#FFD700" and (span.start, span.end) == (start, start + 3)
            for span in line.spans
        )


@pytest.mark.parametrize(
    ("overrides", "rest"),
    [
        (
            {"runner_capacity_blockers": (_HOLD,), "runner_capacity_shortfall": 0.0},
            [
                "held by agent:lead (expires in 2h) · needs 4 units"
                " · own limit 24* = 0.75x of the machine limit 32"
            ],
        ),
        (
            {"runner_capacity_blockers": (_HOLD, *QUEUE_SHORT)},
            [
                "held by agent:lead (expires in 2h) · waiting for 9 units to free up "
                "(needs 4, 29 in use, own limit 24*)",
                "24* = 0.75x of the machine limit 32",
            ],
        ),
        (
            {
                "runner_capacity_blockers": (),
                "runner_admission_limit": None,
                "runner_eligible": None,
            },
            ["needs 4 units · own limit 24* = 0.75x of the machine limit 32"],
        ),
        (
            {
                "runner_capacity_blockers": ({"code": "invalid-request-weight"},),
                "queue_weight_invalid": True,
                "runner_admission_limit": 40.0,
            },
            [
                "cannot start: its weight is not valid",
                "24* = 0.75x of the machine limit 32",
            ],
        ),
        (
            {
                "runner_capacity_blockers": ({"code": "invalid-capacity-limit"},),
                "runner_effective_limit": 0.0,
                "runner_admission_limit": None,
            },
            [
                "cannot start: the machine limit is not valid",
                "own limit 0.75x of the machine limit",
            ],
        ),
        (
            {"runner_effective_limit": None},
            [
                "waiting for 9 units to free up (needs 4, 29 in use, own limit 24)",
                "share 0.75x of the machine limit",
            ],
        ),
    ],
)
def test_each_queued_share_is_explained_exactly_once(
    overrides: dict[str, object], rest: list[str]
) -> None:
    assert queue_field(scaled_waiter(**overrides)).splitlines()[1:] == rest


def test_a_serial_turn_explains_only_a_number_that_its_sentence_uses() -> None:
    serial = {"parent_timestamp": "20260725080000", "agent_name": "lead--code"}
    assert queue_field(scaled_waiter(**serial)).splitlines()[2:] == [
        "24* = 0.75x of the machine limit 32"
    ]
    held = scaled_waiter(
        **serial, runner_capacity_blockers=(_HOLD,), runner_capacity_shortfall=0.0
    )
    assert queue_field(held).splitlines()[1:] == ["held by agent:lead (expires in 2h)"]
    unknown = scaled_waiter(**serial, runner_effective_limit=None)
    assert len(queue_field(unknown).splitlines()) == 2


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("admission", [12.0, None])
def test_an_evaluated_share_uses_the_ladders_limit_and_not_a_stale_rows(
    held: bool, admission: float | None
) -> None:
    agent = scaled_waiter(cl_name="first", raw_suffix="first", agent_name="first")
    entry = RunnerQueueEntry(
        identity=agent.identity,
        presented_name="first",
        threshold=None,
        wait_runners_explicit=True,
        capacity_multiplier=0.75,
        priority=10,
        slot_requested_at=QUEUE_REQUESTED,
        status="QUEUED",
        requested_weight=4.0,
        requested_weight_explicit=True,
        admission_limit=admission,
        blockers=(_HOLD,) if held else QUEUE_SHORT,
        queue_position=1,
    )
    capacity = RunnerCapacitySnapshot(
        effective_limit=16.0, queued_count=1, queue=(entry,), occupied_capacity=10.0
    )
    section = build_queue_section(agent, runner_queue_selection(agent, capacity))
    assert section is not None
    rest = [line.plain for line in section.lines[1:]]
    if held:
        assert rest == [
            "held by agent:lead (expires in 2h) · needs 4 units"
            " · own limit 12* = 0.75x of the machine limit 16"
        ]
    else:
        assert rest == [
            # The row's own shortfall was worked out from its old limit.
            "waiting for units to free up (needs 4, 10 in use, own limit 12*)",
            "12* = 0.75x of the machine limit 16",
        ]
    header, _ = build_header_text(agent, cheap=True, runner_capacity=capacity)
    assert " c12* " in header.plain.split("❖ QUEUE", 1)[1]


def _scaled_session(*turns: tuple[float, float]) -> Agent:
    """Return a session started at ``0.75x``, with (share, charge) turns that hold."""
    starter = charged_agent(
        "holding",
        capacity_charged=sum(charge for _share, charge in turns),
        agent_name="lead",
        agent_session="lead",
        agent_session_role="root",
        plan_chain_root=True,
        raw_suffix="20260725080000",
        queue_capacity_multiplier=0.75,
        queue_capacity_explicit=True,
    )
    for index, (share, charge) in enumerate(turns, 1):
        starter.followup_agents.append(
            charged_agent(
                "holding",
                capacity_charged=charge,
                cl_name=f"code-{index}",
                raw_suffix=f"2026072508{index:02d}00",
                parent_timestamp="20260725080000",
                agent_session="lead",
                agent_session_role="code",
                queue_weight=charge,
                queue_capacity_multiplier=share,
                queue_capacity_explicit=True,
            )
        )
    return starter


def test_a_live_sessions_row_and_field_follow_the_turn_that_holds_the_units() -> None:
    session = _scaled_session((0.5, 2.0))
    assert _badge(session) == "c16*"
    assert queue_field(session) == (
        "holds 2 of the machine's 32 units"
        " · own limit 16* = 0.5x of the machine limit 32"
    )
    # Two holders leave no one share to show, and the starter's would mislead.
    ambiguous = _scaled_session((0.5, 2.0), (0.25, 1.0))
    assert _badge(ambiguous) == ""
    assert queue_field(ambiguous) == "holds 3 of the machine's 32 units"


@pytest.mark.parametrize("status", ["DONE", "FAILED"])
def test_a_finished_share_is_shown_at_the_current_limit_only(status: str) -> None:
    stale = charged_agent(
        "holding",
        status=status,
        capacity_charged=4.0,
        queue_capacity_multiplier=0.75,
        queue_weight=30.0,
        queue_weight_explicit=True,
        runner_admission_limit=30.0,
    )
    text = "needed 30 units · own limit 0.75x of the machine limit"
    assert _badge(stale) == "c24*"
    assert queue_field(stale) == f"{text} (24* at the current limit of 32)"
    stale.runner_effective_limit = 16.0
    assert queue_field(stale) == f"{text} (12* at the current limit of 16)"
    stale.runner_effective_limit = None
    assert (_badge(stale), queue_field(stale)) == ("c?", text)


def test_a_container_names_the_machine_for_its_remote_waiting_turn() -> None:
    turn = scaled_waiter(runner_capacity_blockers=(), runner_eligible=None)
    session = make_agent(
        status="QUEUED",
        agent_name="lead",
        fleet_origin_alias="apollo",
        runner_effective_limit=32.0,
    )
    session.wait_display_source = turn
    assert _badge(session) == "c?"
    assert queue_field(session).splitlines()[1] == (
        "needs 4 units · own limit 0.75x of apollo's machine limit"
    )
