"""Tests for the bounded runner-slot queue detail ladder."""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_runner_slots import (
    RunnerCapacitySnapshot,
    RunnerQueueEntry,
    refresh_runner_slot_context,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_display_header_renderable import (
    AgentHeader,
)
from sase.ace.tui.widgets.prompt_panel._agent_queue_section import (
    _queue_window,
    runner_queue_selection,
)


def _agent(
    name: str,
    *,
    position: int | None,
    size: int | None,
    threshold: int | None = 9,
    explicit: bool = False,
    priority: int | None = None,
    queue_weight: float | None = None,
    occupied_capacity: float | None = None,
    effective_limit: float | None = None,
    admission_limit: float | None = None,
    blockers: tuple[dict[str, object], ...] = (),
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/project/project.sase",
        status="QUEUED",
        start_time=datetime(2026, 7, 25, 12, 0),
        raw_suffix=name,
        agent_name=name,
        pid=100,
        artifacts_dir=f"/tmp/project/artifacts/ace-run/{name}",
        wait_runners=threshold,
        wait_runners_explicit=explicit,
        wait_priority=priority,
        queue_weight=queue_weight,
        slot_requested_at="2026-07-25T12:00:00Z",
        runner_slots_in_use=10,
        runner_occupied_capacity=occupied_capacity,
        runner_effective_limit=effective_limit,
        runner_admission_limit=admission_limit,
        runner_slot_queue_position=position,
        runner_slot_queue_size=size,
        runner_capacity_blockers=blockers,
    )


def _entry(
    name: str,
    *,
    threshold: int | None = 9,
    explicit: bool = False,
    priority: int = 10,
    requested_at: str = "2026-07-25T12:00:00Z",
    requested_weight: float = 1.0,
    occupied_capacity: float | None = None,
    admission_limit: float | None = None,
    blockers: tuple[dict[str, object], ...] = (),
    parked: bool = False,
    capacity_shortfall: float | None = None,
    queue_position: int | None = None,
) -> RunnerQueueEntry:
    return RunnerQueueEntry(
        identity=(AgentType.RUNNING, name, name),
        presented_name=name,
        threshold=threshold,
        wait_runners_explicit=explicit,
        priority=priority,
        slot_requested_at=requested_at,
        status="QUEUED",
        requested_weight=requested_weight,
        occupied_capacity=occupied_capacity,
        admission_limit=admission_limit,
        blockers=blockers,
        parked=parked,
        capacity_shortfall=capacity_shortfall,
        queue_position=queue_position,
    )


def _header(
    agent: Agent,
    queue: tuple[RunnerQueueEntry, ...],
    *,
    occupied_capacity: float | None = 10.0,
    effective_limit: float = 10.0,
    queued_count: int | None = None,
    blocked_count: int | None = None,
) -> AgentHeader:
    header, _ = build_header_text(
        agent,
        cheap=True,
        runner_capacity=RunnerCapacitySnapshot(
            effective_limit=effective_limit,
            slots_in_use=10,
            queued_count=len(queue) if queued_count is None else queued_count,
            blocked_count=blocked_count,
            queue=queue,
            occupied_capacity=occupied_capacity,
        ),
    )
    return header


def _style_at(text: AgentHeader, needle: str) -> str | None:
    position = text.plain.rindex(needle)
    for span in reversed(text.spans):
        if span.start <= position < span.end:
            return str(span.style)
    return None


def test_queue_window_renders_short_queue_whole_and_long_queue_with_gaps() -> None:
    short = tuple(_entry(f"agent-{index}") for index in range(7))
    assert [row.rank for row in _queue_window(short, 3, total=7)] == list(range(1, 8))
    assert all(row.hidden_count == 0 for row in _queue_window(short, 3, total=7))

    long = tuple(_entry(f"agent-{index}") for index in range(10))
    assert _drawn(_queue_window(long, 5, total=10)) == [1, "+2", 4, 5, 6, 7, 8, "+2"]


def _drawn(window) -> list[object]:
    return [
        row.rank if row.rank is not None else f"+{row.hidden_count}" for row in window
    ]


def test_queue_window_counts_waiters_whose_rows_are_not_loaded() -> None:
    sparse = tuple(
        _entry(f"agent-{position}", queue_position=position) for position in (2, 3, 6)
    )
    assert _drawn(_queue_window(sparse, 0, total=8)) == ["+1", 2, 3, "+2", 6, "+2"]

    long = tuple(
        _entry(f"agent-{index}", queue_position=index + 3) for index in range(10)
    )
    assert _drawn(_queue_window(long, 5, total=14)) == [
        "+2",
        3,
        "+2",
        6,
        7,
        8,
        9,
        10,
        "+4",
    ]


def test_selection_ranks_an_entry_without_a_rust_position_by_its_index() -> None:
    queue = (
        _entry("drain", threshold=0),
        _entry("equal-a", threshold=5),
        _entry("equal-b", threshold=5),
        _entry("selected", threshold=5),
    )
    selected = _agent("selected", position=4, size=4, threshold=5)
    selection = runner_queue_selection(
        selected,
        RunnerCapacitySnapshot(queue=queue),
    )
    assert selection is not None
    assert (selection.rank, selection.total) == (4, 4)


def test_queue_field_renders_front_label_and_section_requires_real_position(
    monkeypatch: pytest.MonkeyPatch,
    tz_divergence: None,
) -> None:
    now = datetime(2026, 7, 25, 8, 5, 0)
    monkeypatch.setattr("sase.ace.tui.models._agent_time_wait.local_now", lambda: now)
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_queue_section.local_now",
        lambda: now,
    )
    selected = _agent("selected", position=1, size=1)
    selected.slot_requested_at = "2026-07-25T12:02:30Z"
    header = _header(selected, (_entry("selected"),))
    # The matched waiter's request time wins, so both ages agree.
    assert "Queue: #1 of 1 · 5m in queue\n" in header.plain
    assert "❖ QUEUE · 1 waiting · 10 of 10 units in use\n" in header.plain

    without_position = _agent("selected", position=None, size=None)
    no_queue = _header(without_position, (_entry("selected"),))
    assert "❖ QUEUE" not in no_queue.plain


def test_queue_ladder_renders_duration_value(
    monkeypatch: pytest.MonkeyPatch,
    tz_divergence: None,
) -> None:
    now = datetime(2026, 7, 25, 8, 5, 0)
    monkeypatch.setattr("sase.ace.tui.models._agent_time_wait.local_now", lambda: now)
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_queue_section.local_now",
        lambda: now,
    )
    selected = _agent("selected", position=2, size=2)
    selected.slot_requested_at = "2026-07-25T12:00:00Z"
    header = _header(
        selected,
        (
            _entry("first", requested_at="2026-07-25T12:02:00Z"),
            _entry("selected", requested_at="2026-07-25T12:03:30Z"),
        ),
    )

    queue_text = header.plain.split("❖ QUEUE", 1)[1]
    assert "1m30s in queue" in header.plain
    assert "1m30s" in queue_text


def test_explicit_capacity_waiter_gets_the_same_queue_ladder() -> None:
    selected = _agent(
        "barrier",
        position=1,
        size=1,
        threshold=1,
        explicit=True,
        occupied_capacity=1.0,
        effective_limit=10.0,
        admission_limit=1.0,
    )
    selected.status = "WAITING"
    header = _header(
        selected,
        (
            _entry(
                "barrier",
                threshold=1,
                explicit=True,
                occupied_capacity=1.0,
                admission_limit=1.0,
                parked=True,
            ),
        ),
        occupied_capacity=1.0,
    )

    assert "       own limit 1\n" in header.plain
    assert "Wait:" not in header.plain
    assert "❖ QUEUE · 1 waiting · 1 of 10 units in use\n" in header.plain
    assert "c1" in header.plain
    assert "≤" not in header.plain


def test_queue_ladder_demotes_deeper_barrier_and_marks_selected_rank() -> None:
    queue = (
        _entry("eligible-first", threshold=9),
        _entry("selected", threshold=9),
        _entry("drain-barrier", threshold=0, explicit=True, parked=True),
    )
    header = _header(
        _agent("selected", position=2, size=3),
        queue,
    )

    assert "Queue: #2 of 3 · " in header.plain
    assert " ahead" not in header.plain
    assert _style_at(header, "#1") == "#5F87FF"
    assert _style_at(header, "#2") == "bold black on #5F87FF"
    assert _style_at(header, "#3") == "#AF87FF"
    assert _style_at(header, "drain-barrier") == "dim #FFD700"


def test_queue_heading_reports_blocked_count_when_known() -> None:
    header = _header(
        _agent("selected", position=1, size=3),
        (
            _entry("selected"),
            _entry("near", threshold=4, explicit=True, parked=True),
            _entry("deep", threshold=0, explicit=True, parked=True),
        ),
        queued_count=5,
        blocked_count=4,
    )

    # Two waiters have no loaded row, and one of the blocked ones is among them.
    assert "❖ QUEUE · 5 waiting · 4 blocked · 10 of 10 units in use\n" in header.plain
    assert "   … +2 more\n" in header.plain
    position = header.plain.index("4 blocked")
    assert any(
        span.start <= position < span.end and str(span.style) == "#AF87FF"
        for span in header.spans
    )


def test_queue_qualifiers_render_only_where_they_explain_ordering() -> None:
    default_queue = (
        _entry("first"),
        _entry("selected"),
    )
    default_header = _header(
        _agent("selected", position=2, size=2),
        default_queue,
    )
    assert "p10" not in default_header.plain
    assert "≤" not in default_header.plain

    qualified_queue = (
        _entry("barrier", threshold=0, explicit=True),
        _entry("priority-jump", priority=5),
        _entry("selected"),
    )
    qualified_header = _header(
        _agent("selected", position=3, size=3),
        qualified_queue,
    )
    assert "≤" not in qualified_header.plain
    assert qualified_header.plain.count("c0") == 1
    assert qualified_header.plain.count("p5") == 1
    assert "p10" not in qualified_header.plain


def test_queue_ladder_renders_weight_badges_and_capacity_explanations() -> None:
    blockers = (
        {
            "code": "insufficient-capacity",
            "needed_capacity": 0.5,
            "free_capacity": 0.25,
        },
    )
    selected = _agent(
        "selected",
        position=2,
        size=2,
        queue_weight=0.5,
        occupied_capacity=0.75,
        effective_limit=1.0,
        blockers=blockers,
    )

    header = _header(
        selected,
        (
            _entry("light", requested_weight=0.25),
            _entry(
                "selected",
                requested_weight=0.5,
                blockers=blockers,
                capacity_shortfall=0.25,
                admission_limit=1.0,
                parked=True,
            ),
        ),
        occupied_capacity=0.75,
        effective_limit=1.0,
    )

    assert (
        "       waiting for 0.25 units to free up "
        "(needs 0.5, 0.75 in use, machine limit 1)\n"
    ) in header.plain
    assert "❖ QUEUE · 2 waiting · 0.75 of 1 unit in use\n" in header.plain
    assert "light" in header.plain
    assert "w0.25" in header.plain
    assert "selected" in header.plain
    assert "w0.5" in header.plain
    assert header.plain.rstrip("─\n").endswith(" · waiting for 0.25 units")


def test_snapshot_queue_order_is_the_same_order_assigned_to_row_ranks() -> None:
    agents = [
        _agent("late", position=None, size=None, priority=20),
        _agent("urgent", position=None, size=None, priority=1),
        _agent("default", position=None, size=None),
    ]
    agents[0].slot_requested_at = "2026-07-25T12:00:00Z"
    agents[1].slot_requested_at = "2026-07-25T12:02:00Z"
    agents[2].slot_requested_at = "2026-07-25T12:01:00Z"

    capacity = refresh_runner_slot_context(agents, effective_limit=10)

    positions = {agent.identity: agent.runner_slot_queue_position for agent in agents}
    assert [positions[entry.identity] for entry in capacity.queue] == list(
        range(1, len(capacity.queue) + 1)
    )
