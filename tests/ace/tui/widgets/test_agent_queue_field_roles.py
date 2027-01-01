"""The badge and the ``Queue:`` field when a role supplied the limit."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_runner_slots import (
    RunnerCapacitySnapshot,
    RunnerQueueEntry,
)
from sase.ace.tui.widgets._agent_list_rendering import format_agent_option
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
    queue_waiter,
    scaled_waiter,
)

_HOLD = {"code": "hold-barrier", "message": "held by agent:lead (expires in 2h)"}
_WORKER = {"queue_capacity_role": "worker"}
_SHARE_TEXT = "24* = 0.75x of the machine limit 32, from the worker role"
_ROOT = "20260725080000"


def _row(agent: Agent) -> str:
    return format_agent_option(agent, 0, is_selected=False)[0].plain


def _turn(name: str, minute: int, role: str = "code", **overrides: object) -> Agent:
    values: dict[str, object] = {
        "capacity_charged": 4.0,
        "cl_name": name,
        "agent_name": name,
        "raw_suffix": f"2026072508{minute:02d}00",
        "parent_timestamp": _ROOT,
        "agent_session": "dev",
        "agent_session_role": role,
        "queue_weight": 4.0,
        "queue_weight_explicit": True,
        "queue_capacity_multiplier": 0.75,
        **_WORKER,
    }
    values.update(overrides)
    state = str(values.pop("state", "holding"))
    return charged_agent(state, **values)


def _session(*turns: Agent, **overrides: object) -> Agent:
    """Return a session that a planner started at ``w2 c8``."""
    values: dict[str, object] = {
        "capacity_charged": 4.0,
        "agent_name": "dev",
        "agent_session": "dev",
        "agent_session_role": "root",
        "plan_chain_root": True,
        "raw_suffix": _ROOT,
        "queue_weight": 2.0,
        "queue_weight_explicit": True,
        "queue_capacity": 8,
        "queue_capacity_explicit": True,
    }
    values.update(overrides)
    session = charged_agent(str(values.pop("state", "holding")), **values)
    session.followup_agents.extend(turns)
    assert session.is_agent_session_container_row
    return session


# -- a turn and its session ---------------------------------------------------------


@pytest.mark.parametrize(
    ("limit", "badge", "text"),
    [
        ({}, "▰4 c24* (RUNNING)", f"own limit {_SHARE_TEXT}"),
        (
            {"runner_effective_limit": 20.0},
            "▰4 c15* (RUNNING)",
            "own limit 15* = 0.75x of the machine limit 20, from the worker role",
        ),
        (
            {
                "queue_capacity_multiplier": None,
                "queue_capacity": 16,
                "queue_capacity_explicit": True,
            },
            "▰4 c16 (RUNNING)",
            "own limit 16, from the worker role",
        ),
        (
            {"queue_capacity_role": None},
            "▰4 c24* (RUNNING)",
            "own limit 24* = 0.75x of the machine limit 32",
        ),
    ],
)
def test_a_running_turn_and_its_session_say_the_same(
    limit: dict[str, object], badge: str, text: str
) -> None:
    turn = _turn("dev--code", 1, **limit)
    machine = {
        key: value for key, value in limit.items() if key == "runner_effective_limit"
    }
    session = _session(turn, **machine)
    for row in (turn, session):
        assert badge in _row(row)
        assert "w4" not in _row(row) and "w2" not in _row(row)
        assert queue_field(row) == (
            f"holds 4 of the machine's {turn.runner_effective_limit:g} units · {text}"
        )


def test_a_turn_that_shares_units_shows_its_own_role_and_no_admission() -> None:
    holder = _turn(
        "dev--plan-2",
        1,
        "plan",
        status="DONE",
        queue_capacity_multiplier=0.5,
        queue_capacity_role="planner",
    )
    rider = _turn(
        "dev--code",
        2,
        state="riding_claim",
        capacity_charged=0.0,
        capacity_claim_holder_name="dev--plan-2",
        queue_capacity_multiplier=1.5,
    )
    share = "48* = 1.5x of the machine limit 32, from the worker role"
    assert queue_field(rider) == (
        f"shares units held by dev--plan-2 · own limit {share}"
    )
    session = _session(holder, rider)
    assert "▰4 c48* (RUNNING)" in _row(session)
    assert queue_field(session) == (
        f"holds 4 of the machine's 32 units · own limit {share}"
    )


def test_a_session_never_falls_back_to_its_starters_limit() -> None:
    charge = "holds 4 of the machine's 32 units"
    unlimited = _turn(
        "dev--code", 1, queue_capacity_multiplier=None, queue_capacity_role=None
    )
    monitor = _turn(
        "dev--mon",
        2,
        "monitor",
        role_suffix="--mon",
        monitor_state="running",
        monitor_start_status="RUNNING",
    )
    gate = _turn("dev--gate", 2, "gate", gate_id="g1", gate_state="settling")
    assert monitor.is_monitor and gate.is_gate
    for turns in ([unlimited], [monitor], [gate]):
        session = _session(*turns)
        assert "test_cl ▰4 (RUNNING)" in _row(session)
        assert queue_field(session) == charge
    # Two claims of their own name no single turn.
    both = _session(
        _turn("dev--a", 1), _turn("dev--b", 2, capacity_charged=1.0), capacity_charged=5
    )
    assert "test_cl ▰5 (RUNNING)" in _row(both)
    assert queue_field(both) == "holds 5 of the machine's 32 units"


@pytest.mark.parametrize("status", ["DONE", "FAILED"])
def test_a_role_limit_goes_when_its_agent_finishes(status: str) -> None:
    turn = _turn("dev--code", 1, status=status)
    for row in (turn, _session(turn, status=status)):
        assert "c24" not in _row(row)
        assert "worker role" not in queue_field(row)
    assert queue_field(turn) == ""
    alone = make_agent(
        status=status,
        queue_weight=4.0,
        queue_weight_explicit=True,
        runner_effective_limit=32.0,
        queue_capacity_multiplier=0.75,
        **_WORKER,
    )
    assert queue_field(alone) == "needed 4 units"
    alone.queue_capacity_role = None
    assert "own limit 0.75x of the machine limit (24*" in queue_field(alone)


# -- in the queue -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("waiter", "rest"),
    [
        (
            scaled_waiter(**_WORKER),
            [
                "waiting for 9 units to free up (needs 4, 29 in use, own limit 24*)",
                _SHARE_TEXT,
            ],
        ),
        (
            scaled_waiter(
                **_WORKER,
                runner_capacity_blockers=(_HOLD,),
                runner_capacity_shortfall=0.0,
            ),
            [
                "held by agent:lead (expires in 2h) · needs 4 units"
                f" · own limit {_SHARE_TEXT}"
            ],
        ),
        (
            scaled_waiter(0.1, queue_weight=5.0, runner_admission_limit=5.0, **_WORKER),
            [
                "waiting for 9 units to free up (needs 5, 29 in use, own limit 5)",
                "4* = 0.1x of the machine limit 32, from the worker role"
                " · raised to 5 to fit its weight",
            ],
        ),
        (
            scaled_waiter(1.5, runner_admission_limit=32.0, **_WORKER),
            [
                "waiting for 9 units to free up (needs 4, 29 in use, own limit 32)",
                "48* = 1.5x of the machine limit 32, from the worker role"
                " · cut to the machine limit 32",
            ],
        ),
        # Whole units explain themselves, so the sentence can name the role.
        (
            queue_waiter(**_WORKER),
            [
                "waiting for 11 units to free up"
                " (needs 4, 23 in use, own limit 16, from the worker role)"
            ],
        ),
        (
            queue_waiter(queue_capacity=2, runner_admission_limit=4.0, **_WORKER),
            [
                "waiting for 11 units to free up (needs 4, 23 in use, own limit 4)",
                "own limit 2, raised to 4 to fit its weight, from the worker role",
            ],
        ),
        (
            queue_waiter(queue_capacity=48, runner_admission_limit=32.0, **_WORKER),
            [
                "waiting for 11 units to free up (needs 4, 23 in use, own limit 32)",
                "own limit 48, cut to the machine limit 32, from the worker role",
            ],
        ),
        (
            queue_waiter(
                queue_weight_invalid=True,
                runner_capacity_blockers=({"code": "invalid-request-weight"},),
                **_WORKER,
            ),
            [
                "cannot start: its weight is not valid",
                "own limit 16, from the worker role",
            ],
        ),
    ],
)
def test_a_queued_role_limit_is_explained_once(waiter: Agent, rest: list[str]) -> None:
    section = build_queue_section(waiter)
    assert section is not None
    lines = [line.plain for line in section.lines]
    assert lines[1:] == rest
    assert "\n".join(lines).count("from the worker role") == 1
    assert section.compact is not None and "worker" not in section.compact.plain


@pytest.mark.parametrize("status", ["RUNNING", "WAITING"])
@pytest.mark.parametrize(
    ("limit", "text"),
    [
        (
            {"queue_capacity_multiplier": 1.5},
            "own limit 32, cut from 48* to the machine limit"
            " · 48* = 1.5x of the machine limit 32, from the worker role",
        ),
        (
            {"queue_capacity": 48, "queue_capacity_explicit": True},
            "own limit 32, cut from 48 to the machine limit, from the worker role",
        ),
        (
            {"queue_capacity": 2, "queue_capacity_explicit": True},
            "own limit 4, raised from 2 to fit its weight, from the worker role",
        ),
    ],
)
def test_rust_holds_a_role_to_the_machine_limit_and_a_typed_limit_not(
    status: str, limit: dict[str, object], text: str
) -> None:
    agent = make_agent(
        status=status,
        queue_weight=4.0,
        queue_weight_explicit=True,
        runner_effective_limit=32.0,
        **limit,
        **_WORKER,
    )
    assert queue_field(agent) == f"needs 4 units · {text}"
    agent.queue_capacity_role = None
    assert "cut from" not in queue_field(agent)
    assert "role" not in queue_field(agent)
    # Without this machine's limit there is nothing to hold it to.
    agent.queue_capacity_role = "worker"
    agent.runner_effective_limit = None
    assert "cut from" not in queue_field(agent)


# -- the ladder ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "entry", "named"),
    [
        ({"multiplier": 0.75}, {"capacity_multiplier": 0.75}, True),
        ({"multiplier": 0.75}, {"capacity_multiplier": 0.5}, False),
        ({"multiplier": 0.75}, {"threshold": 16}, False),
        ({"units": 16}, {"threshold": 16}, True),
        ({"units": 16}, {"threshold": 8}, False),
    ],
)
@pytest.mark.parametrize("admission", [True, False])
def test_the_ladder_takes_the_role_only_for_the_same_limit(
    row: dict[str, float], entry: dict[str, object], named: bool, admission: bool
) -> None:
    agent = scaled_waiter(cl_name="first", raw_suffix="first", agent_name="first")
    units = row.get("units")
    agent.set_queue_capacity(
        None if units is None else int(units),
        explicit=True,
        multiplier=row.get("multiplier"),
        role="worker",
    )
    waiter = RunnerQueueEntry(
        identity=agent.identity,
        presented_name="first",
        threshold=None,
        wait_runners_explicit=True,
        capacity_multiplier=None,
        priority=10,
        slot_requested_at=QUEUE_REQUESTED,
        status="QUEUED",
        requested_weight=4.0,
        requested_weight_explicit=True,
        blockers=QUEUE_SHORT,
        capacity_shortfall=9.0,
        queue_position=1,
    )
    waiter = replace(waiter, **entry)  # type: ignore[arg-type]
    if admission:
        share = waiter.capacity_multiplier
        limit = waiter.threshold if share is None else 32.0 * share
        assert limit is not None
        waiter = replace(waiter, admission_limit=float(limit))
    capacity = RunnerCapacitySnapshot(
        effective_limit=32.0, queued_count=1, queue=(waiter,), occupied_capacity=29.0
    )
    section = build_queue_section(agent, runner_queue_selection(agent, capacity))
    assert section is not None
    text = "\n".join(line.plain for line in section.lines)
    assert ("from the worker role" in text) is named
