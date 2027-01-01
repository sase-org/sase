"""The deck header's one ``Queue:`` field: queued rows, charges and settings."""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.tui.models._queue_budget import row_is_queued
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_runner_slots import (
    RunnerCapacitySnapshot,
    RunnerQueueEntry,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_header_renderable import (
    AgentHeaderRenderable,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_display_state import DetailHeaderSummary
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_queue_field_helpers import (
    QUEUE_SETTINGS,
    QUEUE_SHORT,
    charged_agent,
    pin_queue_clock,  # noqa: F401 (registers the autouse fixture)
    queue_field,
    queue_waiter,
)

# -- queued rows ----------------------------------------------------------------


def test_a_queued_agent_reads_place_then_reason() -> None:
    header, _ = build_header_text(queue_waiter(), cheap=True)
    assert header.plain.startswith(
        "AGENT TURN\n"
        "Name: waiter\n"
        "Queue: #5 of 5 · 5m in queue\n"
        "       waiting for 11 units to free up (needs 4, 23 in use, own limit 16)\n"
    )


@pytest.mark.parametrize(
    ("overrides", "place"),
    [
        ({"wait_priority": 20, "wait_priority_explicit": True}, " · priority 20"),
        ({"wait_priority": 20}, ""),
    ],
)
def test_an_explicit_priority_shows_once(
    overrides: dict[str, object], place: str
) -> None:
    text = queue_field(queue_waiter(**overrides))
    assert text.splitlines()[0] == f"#5 of 5 · 5m in queue{place}"
    assert text.count("priority") == (1 if place else 0)


def test_missing_place_facts_are_left_out() -> None:
    first = queue_field(queue_waiter(runner_slot_queue_size=None)).splitlines()[0]
    assert first == "#5 · 5m in queue"
    unknown = queue_waiter(runner_slot_queue_position=None, slot_requested_at=None)
    assert queue_field(unknown).splitlines()[0] == "in line, place not known yet"


def test_settings_stand_in_for_a_missing_reason() -> None:
    silent: dict[str, object] = {
        "runner_capacity_blockers": (),
        "runner_capacity_shortfall": None,
        "runner_admission_limit": None,
        "runner_eligible": None,
    }
    assert (
        queue_field(queue_waiter(**silent)).splitlines()[1]
        == "needs 4 units · own limit 16"
    )
    defaults = queue_waiter(
        **silent, queue_weight=None, queue_capacity=None, queue_capacity_explicit=False
    )
    assert queue_field(defaults) == "#5 of 5 · 5m in queue"


def test_a_hold_keeps_the_settings_that_its_sentence_leaves_out() -> None:
    hold = {"code": "hold-barrier", "message": "held by agent:lead (expires in 2h)"}
    held = queue_waiter(runner_capacity_blockers=(hold,), runner_capacity_shortfall=0.0)
    assert queue_field(held).splitlines()[1] == (
        "held by agent:lead (expires in 2h) · needs 4 units · own limit 16"
    )


def test_a_current_evaluation_outranks_the_last_polls_hold() -> None:
    # 2026-07-25 08:35 in the pinned zone, half an hour from now.
    expires = datetime.fromisoformat("2026-07-25T12:35:00+00:00").timestamp()
    released = queue_waiter(
        held_by="agent:lead",
        hold_expires_at=expires,
        runner_capacity_blockers=(),
        runner_capacity_shortfall=0.0,
        runner_eligible=True,
    )
    assert "held by" not in queue_field(released)
    assert "ready to start (needs 4, 23 in use, own limit 16)" in queue_field(released)

    unjudged: dict[str, object] = {
        "held_by": "agent:lead",
        "runner_capacity_blockers": (),
        "runner_capacity_shortfall": None,
        "runner_admission_limit": None,
        "runner_eligible": None,
    }
    assert "held by agent:lead (expires in 30m)" in queue_field(
        queue_waiter(**unjudged, hold_expires_at=expires)
    )
    assert "held by" not in queue_field(
        queue_waiter(**unjudged, hold_expires_at=expires - 3600)
    )


def test_every_view_uses_the_matched_waiter_and_its_real_rank() -> None:
    def entry(name: str, position: int) -> RunnerQueueEntry:
        return RunnerQueueEntry(
            identity=(AgentType.RUNNING, name, name),
            presented_name=name,
            threshold=None,
            wait_runners_explicit=False,
            priority=10,
            slot_requested_at="2026-07-25T12:03:00Z",
            status="QUEUED",
            requested_weight=8.0,
            requested_weight_explicit=True,
            admission_limit=32.0,
            blockers=QUEUE_SHORT,
            capacity_shortfall=2.0,
            queue_position=position,
        )

    # The first of the four waiters has no loaded row anywhere.
    agent = queue_waiter(
        cl_name="second",
        raw_suffix="second",
        agent_name="second",
        queue_capacity=None,
        queue_capacity_explicit=False,
        runner_slot_queue_position=2,
        runner_slot_queue_size=4,
    )
    capacity = RunnerCapacitySnapshot(
        effective_limit=32.0,
        queued_count=4,
        queue=(entry("second", 2), entry("third", 3), entry("fourth", 4)),
        occupied_capacity=26.0,
        blocked_count=3,
    )
    summary = DetailHeaderSummary(
        macros_used=[{"name": "a-macro-with-a-very-long-name" * 3, "kind": "swarm"}]
    )
    header, _ = build_header_text(
        agent, summary=summary, runner_capacity=capacity, detach_identity=True
    )
    assert isinstance(header, AgentHeaderRenderable)
    identity = header.identity_header
    assert identity is not None
    assert (
        "Queue: #2 of 4 · 2m in queue\n"
        "       waiting for 2 units to free up (needs 8, 26 in use, machine limit 32)\n"
    ) in identity.expanded.plain
    chips = identity.compact.plain.splitlines()[1]
    assert chips.startswith("Queue #2/4 · waiting for 2 units · ❋ #a-macro")
    ladder = header.plain.split("❖ QUEUE", 1)[1]
    assert ladder.startswith(" · 4 waiting · 3 blocked · 26 of 32 units in use\n")
    rows = ladder.splitlines()
    assert rows[1] == "   … +1 more"
    assert rows[2].startswith(" #2 second")
    assert " 2m · waiting for 2 units" in rows[2]


# -- which rows are at admission --------------------------------------------------


def test_only_a_real_rank_or_status_puts_a_row_in_the_queue() -> None:
    assert row_is_queued(queue_waiter())
    assert row_is_queued(queue_waiter(status="WAITING"))
    # A request time alone does not: its dependencies may still be running.
    assert not row_is_queued(
        queue_waiter(status="WAITING", runner_slot_queue_position=None)
    )
    gate = make_agent(
        status="QUEUED",
        agent_session_role="gate",
        gate_id="g1",
        gate_kind="custom",
        gate_state="completed",
        gate_stop_status="QUEUED",
    )
    monitor = make_agent(
        status="QUEUED",
        agent_session_role="monitor",
        role_suffix="--mon",
        monitor_start_status="QUEUED",
        monitor_state="running",
    )
    settled = make_agent(
        status="QUEUED",
        agent_session_role="monitor",
        role_suffix="--mon",
        monitor_stop_status="QUEUED",
        monitor_state="failed",
    )
    assert gate.is_gate and monitor.is_monitor and settled.is_monitor
    for row in (gate, monitor, settled):
        assert not row_is_queued(row)
        assert queue_field(row) == ""


def test_a_ranked_waiting_row_hides_its_satisfied_dependencies() -> None:
    ranked, _ = build_header_text(
        queue_waiter(status="WAITING", waiting_for=["dep"]), cheap=True
    )
    assert "Queue: #5 of 5" in ranked.plain
    assert "Wait:" not in ranked.plain
    earlier, _ = build_header_text(
        queue_waiter(
            status="WAITING", waiting_for=["dep"], runner_slot_queue_position=None
        ),
        cheap=True,
    )
    assert "Queue: needs 4 units · own limit 16\n" in earlier.plain
    assert "Wait: [agents] dep" in earlier.plain


# -- charges and settings -----------------------------------------------------------


@pytest.mark.parametrize(
    ("agent", "text"),
    [
        (
            charged_agent(
                "holding",
                capacity_charged=4.0,
                **{**QUEUE_SETTINGS, "queue_capacity": 100},
            ),
            "holds 4 of the machine's 32 units · own limit 100",
        ),
        (
            charged_agent("holding", capacity_charged=1.0),
            "holds 1 of the machine's 32 units",
        ),
        (
            charged_agent("holding", capacity_charged=4.0, runner_effective_limit=None),
            "holds 4 units",
        ),
        (
            charged_agent("holding", capacity_charged=4.0, runner_effective_limit=3.0),
            "holds 4 units · machine limit 3",
        ),
        (
            charged_agent("holding", capacity_charged=2.0, **QUEUE_SETTINGS),
            "requested 4 units · holds 2 of the machine's 32 units · own limit 16",
        ),
        (
            charged_agent(
                "holding",
                capacity_charged=0.0,
                queue_weight=0.0,
                queue_weight_explicit=True,
            ),
            "holds no units (weight 0)",
        ),
        (charged_agent("holding"), "units unknown"),
        (
            charged_agent("riding_claim", capacity_claim_holder_name="lead--plan"),
            "shares units held by lead--plan",
        ),
        (
            charged_agent("riding_claim", capacity_claim_holder_dir="/tmp/runs/lead"),
            "shares units held by lead",
        ),
        (
            charged_agent(
                "not_holding", capacity_reason="pending_question", status="QUESTION"
            ),
            "holds no units while it waits for an answer",
        ),
        (
            charged_agent("not_holding", capacity_reason="pending_gate", status="PLAN"),
            "holds no units while its gate is open",
        ),
        (charged_agent("not_holding", capacity_reason="not_started"), "holds no units"),
        (
            charged_agent("unknown", capacity_reason="no_entry"),
            "units not known: not in the latest scan",
        ),
        (
            charged_agent("unknown", capacity_reason="unavailable"),
            "units not known: this machine's load could not be read",
        ),
        (
            charged_agent("unknown", capacity_reason="no_pid"),
            "units not known: no process recorded",
        ),
        (
            charged_agent(
                "unknown", capacity_reason="invalid_weight", queue_weight_invalid=True
            ),
            "units not known: its weight is not valid",
        ),
        (charged_agent("unknown"), "units unknown"),
        # Before the first snapshot, and for a start with no charge yet.
        (charged_agent(None, **QUEUE_SETTINGS), "needs 4 units · own limit 16"),
        (charged_agent(None), ""),
        (
            charged_agent(
                "not_holding",
                capacity_reason="not_started",
                status="STARTING",
                **QUEUE_SETTINGS,
            ),
            "needs 4 units · own limit 16",
        ),
        # Only a Running row draws the mark that an unknown charge explains.
        (charged_agent("unknown", capacity_reason="no_entry", status="WAITING"), ""),
    ],
)
def test_a_live_row_says_what_it_holds(agent: Agent, text: str) -> None:
    assert queue_field(agent) == text


@pytest.mark.parametrize("status", ["DONE", "FAILED"])
def test_a_finished_row_shows_only_what_it_was_launched_with(status: str) -> None:
    stale = charged_agent(
        "holding", capacity_charged=4.0, status=status, **QUEUE_SETTINGS
    )
    assert queue_field(stale) == "needed 4 units · own limit 16"
    plain = charged_agent("unknown", capacity_reason="no_entry", status=status)
    assert queue_field(plain) == ""
    header, _ = build_header_text(plain, cheap=True)
    assert "Queue:" not in header.plain
    raised = charged_agent(
        None, status=status, **{**QUEUE_SETTINGS, "queue_capacity": 2}
    )
    assert queue_field(raised) == "needed 4 units · own limit 2"
    scaled = charged_agent(None, status=status, queue_capacity_multiplier=0.6)
    assert queue_field(scaled) == (
        "own limit 0.6x of the machine limit (20* at the current limit of 32)"
    )


@pytest.mark.parametrize(
    ("overrides", "text"),
    [
        (
            {"queue_capacity_multiplier": 0.6},
            "own limit 20* = 0.6x of the machine limit 32",
        ),
        (
            {"queue_capacity_multiplier": 0.6, "runner_effective_limit": None},
            "own limit 0.6x of the machine limit",
        ),
        (
            {"queue_capacity_multiplier": 0.1, "queue_weight": 4.0},
            "needs 4 units · own limit 4* = 0.1x of the machine limit 32",
        ),
        (
            {"queue_capacity_multiplier": 0.1, "queue_weight": 5.0},
            "needs 5 units · own limit 5, raised from 4* to fit its weight"
            " · 4* = 0.1x of the machine limit 32",
        ),
        (
            {
                "queue_capacity": 2,
                "queue_capacity_explicit": True,
                "queue_weight": 4.0,
            },
            "needs 4 units · own limit 4, raised from 2 to fit its weight",
        ),
        (
            {"queue_capacity": 0, "queue_capacity_explicit": True},
            "own limit 0, so it starts only when nothing is in use",
        ),
        ({"queue_capacity": 0}, ""),
        ({"queue_weight": 1.0, "queue_weight_explicit": True}, ""),
        ({"wait_priority": 5, "wait_priority_explicit": True}, "priority 5"),
    ],
)
def test_waiting_rows_show_only_settings_that_were_set(
    overrides: dict[str, object], text: str
) -> None:
    values = {"status": "WAITING", "runner_effective_limit": 32.0, **overrides}
    assert queue_field(make_agent(**values)) == text


def test_the_numbers_wear_the_badge_colours() -> None:
    def styles(agent: Agent, number: str) -> set[str]:
        section = build_queue_section(agent)
        assert section is not None
        text = section.logical_text
        start = text.plain.rindex(number)
        return {
            str(span.style)
            for span in text.spans
            if span.start <= start and span.end >= start + len(number)
        }

    waiting = make_agent(
        status="WAITING", runner_effective_limit=32.0, **QUEUE_SETTINGS
    )
    assert "#87D7D7" in styles(waiting, "4")
    assert "#87AFD7" in styles(waiting, "16")
    waiting.queue_capacity = 100
    assert "#FFD700" in styles(waiting, "100")
    assert "#FFD700" in styles(queue_waiter(runner_admission_limit=40.0), "40")
    blocked = queue_waiter(
        runner_capacity_blockers=({"code": "invalid-request-weight"},)
    )
    assert "#FFAF5F" in styles(blocked, "cannot start")
