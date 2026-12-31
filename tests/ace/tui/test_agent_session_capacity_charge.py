"""A session row carries the charge of the turn that is doing its work."""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.ace.tui.widgets._queue_weight_badge import _capacity_mark_text
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section

from ._agent_runner_slots_helpers import _agent
from .test_agent_capacity_accounting import _entry, _holding, _snapshot


def _session(*turns: Agent, **root_fields: object) -> list[Agent]:
    root = _agent(
        "lead",
        agent_session="lead",
        agent_session_role="root",
        plan_chain_root=True,
        **{"status": "DONE", "pid": None, **root_fields},
    )
    rows = [root, *turns]
    apply_status_overrides(rows)
    assert root.is_agent_session_container_row
    return rows


def _turn(name: str, minute: int, role: str = "code", **fields: object) -> Agent:
    return _agent(
        name,
        start_time=datetime(2026, 7, 12, 12, minute),
        parent_timestamp="lead",
        agent_name=name,
        agent_session="lead",
        agent_session_role=role,
        **{"status": "RUNNING", **fields},
    )


def _monitor(name: str = "lead--mon", minute: int = 1) -> Agent:
    return _turn(
        name,
        minute,
        "monitor",
        role_suffix="--mon",
        status="TESTING",
        monitor_state="running",
        monitor_start_status="TESTING",
    )


def _directory(row: Agent) -> str:
    assert row.artifacts_dir is not None
    return row.artifacts_dir


def _refresh(rows: list[Agent], *accounting: dict[str, object]) -> None:
    refresh_runner_slot_context(rows, raw_snapshot=_snapshot(list(accounting)))


def _field(row: Agent) -> str:
    section = build_queue_section(row)
    return "" if section is None else section.lines[0].plain


def test_a_finished_starter_shows_what_its_monitor_holds() -> None:
    monitor = _monitor()
    root, _ = rows = _session(monitor)
    _refresh(rows, _holding(_directory(monitor), name="lead--mon"))

    assert root.status == "TESTING"
    assert (root.capacity_state, root.capacity_charged) == ("holding", 1.0)
    assert _capacity_mark_text(root) == "▰1"
    assert _field(root) == "holds 1 of the machine's 8 units"


def test_a_queued_turn_queues_its_session() -> None:
    turn = _turn(
        "lead--code", 1, status="WAITING", slot_requested_at="2026-07-12T12:00:00Z"
    )
    root, _ = rows = _session(turn)
    # The real Rust snapshot judges the waiter here.
    busy = _agent(
        "busy", status="RUNNING", queue_weight=8.0, run_start_time=datetime(2026, 7, 12)
    )
    refresh_runner_slot_context([*rows, busy], effective_limit=8)

    assert root.wait_display_source is turn
    assert (root.status, root.capacity_state) == ("QUEUED", "waiting")
    section = build_queue_section(root)
    assert section is not None
    assert section.lines[0].plain.startswith("#1 of 1 · ")
    assert section.lines[1].plain == (
        "waiting for 1 unit to free up (needs 1, 8 in use, machine limit 8)"
    )


def test_a_shared_claim_counts_once_and_separate_claims_add_up() -> None:
    first, second = _turn("lead--code", 1), _turn("lead--more", 2)
    root, *_ = rows = _session(first, second)
    rider = _entry(
        _directory(second),
        name="lead--more",
        state="riding_claim",
        holder_dir=_directory(first),
    )
    _refresh(rows, _holding(_directory(first), name="code", weight=2.0), rider)
    assert (root.capacity_state, root.capacity_charged) == ("holding", 2.0)
    assert root.capacity_claim_owner_key == "owner-a"

    _refresh(
        rows,
        _holding(_directory(first), name="code", weight=2.0, owner="a"),
        _holding(_directory(second), name="more", weight=0.0, owner="b"),
        _holding(_directory(root), name="lead", weight=1.0, owner="c"),
    )
    assert root.capacity_charged == 3.0
    assert root.capacity_claim_owner_key is None
    # The turns keep their own charges.
    assert (first.capacity_charged, second.capacity_charged) == (2.0, 0.0)


@pytest.mark.parametrize(
    ("state", "reason", "text"),
    [
        ("riding_claim", None, "shares units held by other"),
        (
            "not_holding",
            "pending_question",
            "holds no units while it waits for an answer",
        ),
        ("not_holding", "not_started", "holds no units"),
        ("unknown", "no_pid", "units not known: no process recorded"),
    ],
)
def test_without_a_holder_the_most_telling_turn_speaks(
    state: str, reason: str | None, text: str
) -> None:
    turn = _turn("lead--code", 1)
    root, _ = rows = _session(turn)
    done = _entry(_directory(root), name="lead", state="not_holding", reason="done")
    live = _entry(
        _directory(turn),
        name="lead--code",
        state=state,
        reason=reason,
        holder_dir="/tmp/other" if state == "riding_claim" else None,
    )
    _refresh(rows, done, live)
    assert (root.capacity_state, root.capacity_reason) == (state, reason)
    assert _field(root) == text


def test_a_released_claim_leaves_nothing_stale_behind() -> None:
    turn = _turn("lead--code", 1)
    root, _ = rows = _session(turn)
    _refresh(rows, _holding(_directory(turn), name="lead--code", weight=4.0))
    assert root.capacity_charged == 4.0
    _refresh(rows)
    assert (root.capacity_state, root.capacity_reason) == ("unknown", "no_entry")
    assert root.capacity_charged is None
    assert root.capacity_claim_owner_key is None


def test_a_finished_session_says_nothing_about_missing_records() -> None:
    turn = _turn("lead--code", 1, status="DONE", pid=None)
    root, _ = rows = _session(turn)
    _refresh(rows)
    assert root.capacity_state == "unknown"
    assert _capacity_mark_text(root) is None
    assert _field(root) == _field(turn) == ""


def test_clan_totals_do_not_count_a_session_twice() -> None:
    clan = {"agent_clan": "team", "agent_clan_generation": "20260712120000"}
    monitor = _monitor()
    other = _agent("other", status="RUNNING", **clan)
    rows = _session(monitor, **clan)
    for field, value in clan.items():
        setattr(monitor, field, value)
    projected = project_clan_tree([*rows, other])
    container = projected[0]
    assert container.is_clan_container
    for _ in range(2):
        _refresh(
            projected,
            _holding(_directory(monitor), name="lead--mon", weight=3.0, owner="a"),
            _holding(_directory(other), name="other", weight=2.0, owner="b"),
        )
        root = next(row for row in projected if row.raw_suffix == "lead")
        assert (container.capacity_charged, root.capacity_charged) == (5.0, 3.0)


def test_waiter_facts_are_set_and_cleared_together() -> None:
    waiter = _agent("waiter", slot_requested_at="2026-07-12T12:00:00Z")
    snapshot = _snapshot([])
    snapshot["waiters"] = [
        {"artifact_dir": "/tmp/not-loaded", "queue_position": 1, "parked": True},
        {
            "artifact_dir": waiter.artifacts_dir,
            "queue_position": 2,
            "eligible": False,
            "parked": False,
            "capacity_shortfall": 0.0,
            "admission_limit": 8.0,
            "blockers": [{"code": "deference-window"}],
        },
    ]
    capacity = refresh_runner_slot_context([waiter], raw_snapshot=snapshot)
    assert (waiter.runner_capacity_shortfall, waiter.runner_eligible) == (0.0, False)
    (entry,) = capacity.queue
    assert (entry.capacity_shortfall, entry.queue_position) == (0.0, 2)
    # Deference is not a blocker, and an unloaded waiter still counts.
    assert (entry.parked, capacity.blocked_count) == (False, 1)

    snapshot["waiters"] = [{"artifact_dir": waiter.artifacts_dir, "queue_position": 1}]
    refresh_runner_slot_context([waiter], raw_snapshot=snapshot)
    assert waiter.runner_capacity_shortfall is None
    assert waiter.runner_eligible is None

    waiter.queue_weight = 4.0
    fallback = refresh_runner_slot_context([waiter])
    (entry,) = fallback.queue
    assert (entry.requested_weight, entry.queue_position) == (4.0, 1)
    assert waiter.runner_eligible is None
