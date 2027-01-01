"""The ``Queue:`` field across row kinds, sessions, and clans."""

from __future__ import annotations

import pytest

from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel._agent_display_clan import (
    build_clan_detail_text,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_queue_field_helpers import (
    QUEUE_NOW,
    QUEUE_REQUESTED,
    QUEUE_SETTINGS,
    charged_agent,
    clan_member,
    pin_queue_clock,  # noqa: F401 (registers the autouse fixture)
    queue_clan,
    queue_field,
    queue_waiter,
)

# -- row kinds ----------------------------------------------------------------------


def test_remote_rows_never_borrow_this_machines_load() -> None:
    local: dict[str, object] = {
        "fleet_origin_alias": "apollo",
        "runner_occupied_capacity": 23.0,
        "runner_effective_limit": 32.0,
        "capacity_state": "holding",
        "capacity_charged": 4.0,
        **QUEUE_SETTINGS,
    }
    assert queue_field(make_agent(**local)) == "requested 4 units · own limit 16"
    done = make_agent(**{**local, "status": "DONE"})
    assert queue_field(done) == "needed 4 units · own limit 16"
    plain = make_agent(
        fleet_origin_alias="apollo",
        capacity_state="unknown",
        capacity_reason="no_entry",
    )
    assert queue_field(plain) == ""
    queued = make_agent(
        **{**local, "status": "QUEUED"}, slot_requested_at=QUEUE_REQUESTED
    )
    assert queue_field(queued) == (
        "in line on apollo · 5m in queue\nneeds 4 units · own limit 16"
    )
    scaled = make_agent(
        fleet_origin_alias="apollo",
        queue_capacity_multiplier=0.6,
        runner_effective_limit=32.0,
    )
    assert queue_field(scaled) == "own limit 0.6x of apollo's machine limit"


def test_live_serial_turns_show_their_settings_and_finished_ones_do_not() -> None:
    serial = {"parent_timestamp": "20260725080000", "agent_name": "lead--code"}
    assert queue_field(make_agent(status="WAITING", **serial, **QUEUE_SETTINGS)) == (
        "needs 4 units · own limit 16"
    )
    for status in ("DONE", "FAILED"):
        done = make_agent(status=status, **serial, **QUEUE_SETTINGS)
        assert queue_field(done) == ""
    assert queue_field(
        charged_agent("holding", capacity_charged=4.0, **{**serial, **QUEUE_SETTINGS})
    ) == ("holds 4 of the machine's 32 units · own limit 16")
    assert queue_field(queue_waiter(**serial)) == (
        "#5 of 5 · 5m in queue\n"
        "waiting for 11 units to free up (needs 4, 23 in use, own limit 16)"
    )
    parallel = make_agent(
        status="WAITING", agent_session_parallel=True, **serial, **QUEUE_SETTINGS
    )
    assert queue_field(parallel) == "needs 4 units · own limit 16"


@pytest.mark.parametrize(
    "kind",
    [
        {"agent_session_role": "monitor", "role_suffix": "--mon"},
        {"agent_session_role": "gate", "gate_id": "g1"},
    ],
)
def test_monitor_and_gate_turns_show_only_their_charge(kind: dict[str, object]) -> None:
    turn = charged_agent("holding", capacity_charged=1.0, **{**kind, **QUEUE_SETTINGS})
    assert queue_field(turn) == "holds 1 of the machine's 32 units"
    turn.capacity_charged = 0.0
    assert queue_field(turn) == "holds no units (weight 0)"


def test_steps_and_named_procs_have_no_field() -> None:
    step = make_agent(parent_workflow="flow", parent_timestamp="t", **QUEUE_SETTINGS)
    proc = make_agent(agent_type=AgentType.NAMED_PROC, **QUEUE_SETTINGS)
    assert step.is_workflow_step_child and proc.is_named_proc
    assert build_queue_section(step) is build_queue_section(proc) is None


def test_an_unnamed_agent_still_has_the_field() -> None:
    header, _ = build_header_text(queue_waiter(agent_name=None), cheap=True)
    assert "Name: unassigned\nQueue: #5 of 5 · " in header.plain


def test_a_session_uses_the_settings_of_the_turn_that_holds_the_units() -> None:
    starter = charged_agent(
        "holding",
        capacity_charged=2.0,
        agent_name="lead",
        agent_session="lead",
        agent_session_role="root",
        plan_chain_root=True,
        raw_suffix="20260725080000",
        **QUEUE_SETTINGS,
    )
    turn = charged_agent(
        "holding",
        capacity_charged=2.0,
        cl_name="code",
        raw_suffix="20260725080100",
        parent_timestamp="20260725080000",
        agent_session="lead",
        agent_session_role="code",
        queue_weight=2.0,
        queue_capacity=8,
        queue_capacity_explicit=True,
    )
    starter.followup_agents.append(turn)
    assert starter.is_agent_session_container_row
    assert queue_field(starter) == "holds 2 of the machine's 32 units · own limit 8"
    # Two turns hold units, so neither one's settings explain the sum.
    other = charged_agent(
        "holding",
        capacity_charged=1.0,
        cl_name="more",
        raw_suffix="20260725080200",
        parent_timestamp="20260725080000",
        agent_session="lead",
        agent_session_role="code",
    )
    starter.followup_agents.append(other)
    starter.capacity_charged = 3.0
    assert queue_field(starter) == "holds 3 of the machine's 32 units"


# -- clans ----------------------------------------------------------------------------


def _clan_field(container: Agent) -> list[str]:
    lines = build_clan_detail_text(container, now=QUEUE_NOW).plain.splitlines()
    start = next((i for i, x in enumerate(lines) if x.startswith("Queue: ")), None)
    if start is None:
        return []
    rest = [line for line in lines[start + 1 :] if line.startswith("       ")]
    return [lines[start], *rest[:1]]


def test_clan_sums_its_charge_with_or_without_a_budget() -> None:
    clan = queue_clan(clan_member("one"), clan_member("two"))
    clan.capacity_state = "holding"
    clan.capacity_charged = 8.0
    assert _clan_field(clan) == ["Queue: holds 8 of the machine's 32 units"]
    for member in clan.runtime_children:
        member.queue_capacity = 5
        member.queue_capacity_explicit = True
    assert _clan_field(clan) == [
        "Queue: holds 8 of the machine's 32 units · own limit 5 per member"
    ]
    clan.fleet_origin_alias = "apollo"
    assert _clan_field(clan) == ["Queue: own limit 5 per member"]


def test_clan_shows_a_lone_waiter_in_the_field_and_not_in_the_status() -> None:
    def queued(name: str, position: int) -> Agent:
        return clan_member(
            name,
            "QUEUED",
            slot_requested_at=QUEUE_REQUESTED,
            wait_priority=20,
            wait_priority_explicit=True,
            runner_slot_queue_position=position,
            runner_slot_queue_size=4,
            runner_capacity_blockers=(
                {
                    "code": "hold-barrier",
                    "message": "held by agent:lead (expires in 2h)",
                },
            ),
            runner_eligible=False,
        )

    clan = queue_clan(clan_member("one", "DONE"), queued("two", 3))
    assert _clan_field(clan) == [
        "Queue: #3 of 4 · 5m in queue · priority 20 · held by agent:lead (expires in 2h)"
    ]
    assert "Status: QUEUED [Q1 D1]\n" in build_clan_detail_text(clan).plain

    both = queue_clan(queued("one", 1), queued("two", 3))
    assert _clan_field(both) == []
