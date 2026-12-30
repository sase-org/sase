"""Multiplier-capacity display: badges, header, wait lane, queue ladder, JSON."""

from __future__ import annotations

import pytest
from rich.text import Text

from sase.ace.tui.models._agent_runner_slot_capacity import (
    capacity_record_from_agent,
)
from sase.ace.tui.models.agent import AgentType
from sase.ace.tui.models.agent_runner_slots import (
    RunnerCapacitySnapshot,
    RunnerQueueEntry,
)
from sase.ace.tui.widgets._agent_list_render_cache import agent_render_key
from sase.ace.tui.widgets._agent_list_rendering import format_agent_option
from sase.ace.tui.widgets._queue_weight_badge import (
    QUEUE_WEIGHT_BADGE_PREFIX_STYLE,
    QUEUE_CAPACITY_BADGE_NUMBER_STYLE,
    QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE,
    QueueBudgetBadge,
    agent_queue_budget_badge,
    append_agent_queue_badges,
    format_queue_capacity_badge_value,
    queue_capacity_badge_number_style,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_queue_section import (
    _queue_entry_capacity_badge_width,
)
from sase.ace.tui.widgets.prompt_panel._agent_wait_section import build_wait_lanes
from sase.agents.cli_list import _agent_to_json
from sase.core.agent_scan_wire import AgentMetaWire, WaitingMarkerWire
from sase.integrations._agent_list_entry_builder import build_agent_list_entry
from tests._agent_list_entries_helpers import agent as cli_agent
from tests._agent_list_entries_helpers import record as cli_record
from tests.ace.tui.widgets._agent_display_helpers import make_agent

_OVER_LIMIT = QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE


def _multiplier_agent(**overrides):
    arguments = {
        "status": "QUEUED",
        "agent_name": "alpha",
        "queue_capacity_multiplier": 1.5,
        "queue_capacity_explicit": True,
        "slot_requested_at": "2026-07-25T12:00:00Z",
        "runner_effective_limit": 5.0,
    }
    arguments.update(overrides)
    return make_agent(**arguments)


def test_badge_value_formats_multiplier() -> None:
    assert (
        format_queue_capacity_badge_value(None, explicit=True, multiplier=1.5) == "1.5x"
    )
    assert (
        format_queue_capacity_badge_value(None, explicit=False, multiplier=1.5)
        == "1.5x"
    )
    assert (
        format_queue_capacity_badge_value(None, explicit=True, multiplier=None) is None
    )


def test_badge_value_prefers_integer_when_both_present() -> None:
    assert format_queue_capacity_badge_value(4, explicit=True, multiplier=1.5) == "4"


def test_badge_style_marks_multiplier_above_one_over_limit() -> None:
    assert (
        queue_capacity_badge_number_style(
            None, explicit=True, effective_limit=5.0, multiplier=1.5
        )
        == _OVER_LIMIT
    )
    assert (
        queue_capacity_badge_number_style(
            None, explicit=True, effective_limit=5.0, multiplier=0.5
        )
        == QUEUE_CAPACITY_BADGE_NUMBER_STYLE
    )
    assert (
        queue_capacity_badge_number_style(
            None, explicit=False, effective_limit=5.0, multiplier=1.5
        )
        == _OVER_LIMIT
    )


def test_agent_row_renders_multiplier_badge() -> None:
    text = Text()
    assert append_agent_queue_badges(text, _multiplier_agent()) is True
    assert "c1.5x=7.5" in text.plain


@pytest.mark.parametrize("weight", [1.0, 2.0])
def test_monitor_row_hides_inherited_positive_weight(weight: float) -> None:
    text = Text()
    monitor = make_agent(
        agent_session_role="monitor",
        role_suffix="--mon",
        queue_weight=weight,
        queue_weight_explicit=True,
    )

    assert append_agent_queue_badges(text, monitor) is False
    assert "w" not in text.plain


def test_monitor_row_shows_explicit_zero_weight_badge() -> None:
    text = Text()
    monitor = make_agent(
        agent_session_role="monitor",
        role_suffix="--mon",
        queue_weight=0.0,
        queue_weight_explicit=True,
    )

    assert append_agent_queue_badges(text, monitor) is True
    assert "w0" in text.plain


def test_queued_row_renders_multiplier_badge() -> None:
    left, _, _ = format_agent_option(
        _multiplier_agent(
            runner_slot_queue_position=2,
            runner_slot_queue_size=3,
        ),
        0,
        is_selected=False,
    )

    assert "c1.5x=7.5 (QUEUED #2/3)" in left.plain


def test_detail_header_shows_multiplier_budget_and_resolved_units() -> None:
    header, _ = build_header_text(_multiplier_agent(), cheap=True)

    assert "1.5x budget (7.5 capacity units)" in header.plain


def test_wait_lane_shows_multiplier_budget_and_resolved_units() -> None:
    lanes = build_wait_lanes(
        _multiplier_agent(),
        agent_status_buckets=None,
        clan_wait_member_statuses=None,
        tribe_wait_bindings=None,
        wait_bead_statuses=None,
    )

    capacity = next(value for tag, value in lanes if tag == "capacity")
    assert "capacity budget 1.5x (7.5)" in capacity.plain


def test_queue_ladder_entry_badges_multiplier() -> None:
    entry = RunnerQueueEntry(
        identity=(AgentType.RUNNING, "alpha", "alpha"),
        presented_name="alpha",
        threshold=None,
        wait_runners_explicit=True,
        capacity_multiplier=1.5,
        priority=10,
        slot_requested_at="2026-07-25T12:00:00Z",
        status="QUEUED",
    )

    assert _queue_entry_capacity_badge_width(entry, 5.0) == len("c1.5x=7.5")
    assert _queue_entry_capacity_badge_width(entry, 0.0) == len("c1.5x")

    text = Text()
    agent = _multiplier_agent(
        cl_name="alpha",
        raw_suffix="alpha",
        agent_name="alpha",
        runner_slot_queue_position=1,
        runner_slot_queue_size=1,
    )
    assert append_agent_queue_badges(text, agent) is True
    assert "c1.5x=7.5" in text.plain

    header, _ = build_header_text(
        agent,
        cheap=True,
        runner_capacity=RunnerCapacitySnapshot(
            effective_limit=5.0,
            slots_in_use=1,
            queued_count=1,
            queue=(entry,),
            occupied_capacity=1.0,
        ),
    )
    # Once in the queue ladder; the detail fields spell the budget out.
    assert header.plain.count("c1.5x=7.5") == 1


def test_render_key_changes_when_multiplier_changes() -> None:
    first = agent_render_key(
        _multiplier_agent(),
        0,
        is_selected=False,
        fold_annotation="",
        is_expanded=False,
        is_marked=False,
        hint_char=None,
        now=None,
    )
    second = agent_render_key(
        _multiplier_agent(queue_capacity_multiplier=0.5),
        0,
        is_selected=False,
        fold_annotation="",
        is_expanded=False,
        is_marked=False,
        hint_char=None,
        now=None,
    )
    integer = agent_render_key(
        make_agent(
            status="QUEUED",
            queue_capacity=4,
            queue_capacity_explicit=True,
            wait_runners=4,
            wait_runners_explicit=True,
            slot_requested_at="2026-07-25T12:00:00Z",
            runner_effective_limit=5.0,
        ),
        0,
        is_selected=False,
        fold_annotation="",
        is_expanded=False,
        is_marked=False,
        hint_char=None,
        now=None,
    )

    assert first != second
    assert first != integer


def test_capacity_record_carries_multiplier() -> None:
    record = capacity_record_from_agent(_multiplier_agent(), {})

    assert record["queue_capacity_multiplier"] == 1.5
    assert record["queue_capacity"] is None
    assert record["queue_capacity_explicit"] is True


def test_agent_list_entry_and_json_expose_multiplier() -> None:
    entry = build_agent_list_entry(
        cli_agent(status="WAITING"),
        record=cli_record(
            agent_meta=AgentMetaWire(
                queue_capacity_multiplier=1.5,
                queue_capacity_explicit=True,
            ),
            waiting=WaitingMarkerWire(
                queue_capacity_multiplier=1.5,
                queue_capacity_explicit=True,
                slot_requested_at="2026-07-25T12:00:00Z",
            ),
        ),
    )

    assert entry.wait.queue_capacity_multiplier == 1.5
    assert entry.wait.queue_capacity is None

    payload = _agent_to_json(entry)
    assert payload["queue_capacity_multiplier"] == 1.5
    assert payload["queue_capacity"] is None


def test_agent_list_entry_prefers_integer_over_multiplier() -> None:
    entry = build_agent_list_entry(
        cli_agent(status="WAITING"),
        record=cli_record(
            agent_meta=AgentMetaWire(
                queue_capacity=4,
                queue_capacity_explicit=True,
                queue_capacity_multiplier=1.5,
            ),
        ),
    )

    assert entry.wait.queue_capacity == 4
    assert entry.wait.queue_capacity_multiplier is None


def _loaded_multiplier_agent(**overrides):
    """Loader-shaped agent: multiplier persisted without the explicit flag."""
    arguments = {
        "status": "QUEUED",
        "agent_name": "alpha",
        "queue_capacity_multiplier": 1.5,
        "queue_capacity_explicit": False,
        "slot_requested_at": "2026-07-25T12:00:00Z",
        "runner_effective_limit": 5.0,
    }
    arguments.update(overrides)
    return make_agent(**arguments)


def test_loaded_multiplier_renders_badge_header_and_wait_lane() -> None:
    agent = _loaded_multiplier_agent()

    text = Text()
    assert append_agent_queue_badges(text, agent) is True
    assert "c1.5x=7.5" in text.plain

    header, _ = build_header_text(agent, cheap=True)
    assert "1.5x budget (7.5 capacity units)" in header.plain

    lanes = build_wait_lanes(
        agent,
        agent_status_buckets=None,
        clan_wait_member_statuses=None,
        tribe_wait_bindings=None,
        wait_bead_statuses=None,
    )
    capacity = next(value for tag, value in lanes if tag == "capacity")
    assert "capacity budget 1.5x (7.5)" in capacity.plain


def test_loaded_multiplier_capacity_record_stays_implicit() -> None:
    record = capacity_record_from_agent(_loaded_multiplier_agent(), {})

    assert record["queue_capacity_multiplier"] == 1.5
    assert record["queue_capacity"] is None
    assert record["queue_capacity_explicit"] is False


def test_queue_ladder_entry_badges_implicit_multiplier() -> None:
    entry = RunnerQueueEntry(
        identity=(AgentType.RUNNING, "alpha", "alpha"),
        presented_name="alpha",
        threshold=None,
        wait_runners_explicit=False,
        capacity_multiplier=1.5,
        priority=10,
        slot_requested_at="2026-07-25T12:00:00Z",
        status="QUEUED",
    )

    assert _queue_entry_capacity_badge_width(entry, 5.0) == len("c1.5x=7.5")
    assert _queue_entry_capacity_badge_width(entry, 0.0) == len("c1.5x")

    text = Text()
    agent = _loaded_multiplier_agent(
        cl_name="alpha",
        raw_suffix="alpha",
        agent_name="alpha",
        runner_slot_queue_position=1,
        runner_slot_queue_size=1,
    )
    assert append_agent_queue_badges(text, agent) is True
    assert "c1.5x=7.5" in text.plain


def test_waiting_digests_show_loaded_multiplier() -> None:
    from sase.ace.tui.models._agent_clan_sections import build_agent_member_digest
    from sase.ace.tui.widgets.prompt_panel._member_roster_digest import (
        agent_roster_digest,
    )

    agent = _loaded_multiplier_agent()
    clan_digest = build_agent_member_digest(
        agent, label=".alpha", agent_session_depth=0
    )
    assert "c1.5x=7.5" in clan_digest.waiting
    assert "c1.5x=7.5" in agent_roster_digest(agent).waiting
    agent.runner_effective_limit = None
    assert "c1.5x" in agent_roster_digest(agent).waiting

    integer_agent = make_agent(
        status="QUEUED",
        agent_name="alpha",
        wait_runners=4,
        slot_requested_at="2026-07-25T12:00:00Z",
        runner_effective_limit=5.0,
    )
    integer_digest = build_agent_member_digest(
        integer_agent, label=".alpha", agent_session_depth=0
    )
    assert "c4" in integer_digest.waiting
    assert "c4" in agent_roster_digest(integer_agent).waiting


def test_implicit_integer_capacity_renders_no_badge() -> None:
    agent = make_agent(
        status="QUEUED",
        agent_name="alpha",
        queue_capacity=4,
        queue_capacity_explicit=False,
        wait_runners=4,
        wait_runners_explicit=False,
        slot_requested_at="2026-07-25T12:00:00Z",
        runner_effective_limit=5.0,
    )

    assert format_queue_capacity_badge_value(4, explicit=False, multiplier=None) is None
    text = Text()
    assert append_agent_queue_badges(text, agent) is False
    assert "c4" not in text.plain


def _capacity_lane(agent) -> str:
    lanes = build_wait_lanes(
        agent,
        agent_status_buckets=None,
        clan_wait_member_statuses=None,
        tribe_wait_bindings=None,
        wait_bead_statuses=None,
    )
    return next(value for tag, value in lanes if tag == "capacity").plain


@pytest.mark.parametrize("admission_limit", [4.0, None])
def test_a_multiplier_below_the_weight_shows_its_own_and_the_lifted_units(
    admission_limit: float | None,
) -> None:
    agent = _multiplier_agent(
        queue_capacity_multiplier=0.5,
        queue_weight=4.0,
        queue_weight_explicit=True,
        runner_effective_limit=4.0,
        runner_admission_limit=admission_limit,
    )

    header, _ = build_header_text(agent, cheap=True)
    assert "0.5x budget (2.0 capacity units, raised to 4.0)" in header.plain
    assert "capacity budget 0.5x (2.0, raised to 4.0)" in _capacity_lane(agent)
    row = Text()
    assert append_agent_queue_badges(row, agent) is True
    assert row.plain == " w4 c0.5x=2"


@pytest.mark.parametrize("admission_limit", [4.0, None])
@pytest.mark.parametrize(
    ("capacity", "note"),
    [(1, "raised to 4.0, runs alone"), (2, "raised to 4.0")],
)
def test_a_lifted_integer_shows_requested_and_effective_units(
    admission_limit: float | None, capacity: int, note: str
) -> None:
    agent = make_agent(
        status="QUEUED",
        agent_name="alpha",
        queue_capacity=capacity,
        queue_capacity_explicit=True,
        queue_weight=4.0,
        queue_weight_explicit=True,
        slot_requested_at="2026-07-25T12:00:00Z",
        runner_effective_limit=8.0,
        runner_admission_limit=admission_limit,
    )

    header, _ = build_header_text(agent, cheap=True)
    assert f"{capacity} capacity units (raised to 4.0)" in header.plain
    assert f"capacity budget {capacity} ({note})" in _capacity_lane(agent)


@pytest.mark.parametrize(
    ("multiplier", "limit", "plain", "number_style"),
    [
        (0.6, 20.0, "c0.6x=12", QUEUE_CAPACITY_BADGE_NUMBER_STYLE),
        (1.15, 3.0, "c1.15x=3.45", _OVER_LIMIT),
        (1.5, 20.0, "c1.5x=30", _OVER_LIMIT),
    ],
)
def test_badge_names_the_units_and_dims_only_the_punctuation(
    multiplier: float, limit: float, plain: str, number_style: str
) -> None:
    badge = agent_queue_budget_badge(
        _multiplier_agent(
            queue_capacity_multiplier=multiplier, runner_effective_limit=limit
        )
    )
    assert badge is not None
    assert badge.plain == plain
    text = Text()
    badge.append_to(text, pad=False)
    assert text.plain == plain
    label, units = plain[1:].split("=")
    assert [(text.plain[span.start : span.end], span.style) for span in text.spans] == [
        ("c", QUEUE_WEIGHT_BADGE_PREFIX_STYLE),
        (label, number_style),
        ("=", QUEUE_WEIGHT_BADGE_PREFIX_STYLE),
        (units, number_style),
    ]


@pytest.mark.parametrize("limit", [None, 0.0, -1.0, float("inf"), float("nan")])
def test_badge_omits_units_without_a_usable_limit(limit: float | None) -> None:
    badge = agent_queue_budget_badge(_multiplier_agent(runner_effective_limit=limit))
    assert badge == QueueBudgetBadge("1.5x", True)
    assert badge.plain == "c1.5x"


@pytest.mark.parametrize("multiplier", [None, 0.6])
def test_an_integer_badge_never_gets_units(multiplier: float | None) -> None:
    badge = agent_queue_budget_badge(
        _multiplier_agent(
            queue_capacity=3,
            queue_capacity_multiplier=multiplier,
            runner_effective_limit=20.0,
        )
    )
    assert badge == QueueBudgetBadge("3", False)
    assert badge.plain == "c3"


def test_a_known_admission_limit_stands_in_for_an_unknown_machine_limit() -> None:
    agent = _multiplier_agent(runner_effective_limit=None, runner_admission_limit=7.5)
    header, _ = build_header_text(agent, cheap=True)
    assert "1.5x budget (7.5 capacity units)" in header.plain
    assert "capacity budget 1.5x (7.5)" in _capacity_lane(agent)


def test_remote_row_keeps_the_bare_multiplier() -> None:
    """A remote machine does not report its limit, so nothing is guessed."""
    from sase.ace.tui.models._agent_tree import project_mixed_agent_tree
    from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context

    local = _multiplier_agent(
        cl_name="local",
        raw_suffix="local",
        artifacts_dir="/tmp/local",
        runner_effective_limit=None,
    )
    remote = _multiplier_agent(
        cl_name="remote",
        raw_suffix="remote",
        fleet_origin_alias="apollo",
        runner_effective_limit=None,
    )
    refresh_runner_slot_context([local], effective_limit=20)
    badges = {
        row.cl_name: badge.plain
        for row in project_mixed_agent_tree([local], [remote])
        if (badge := agent_queue_budget_badge(row)) is not None
    }
    assert badges == {"local": "c1.5x=30", "remote": "c1.5x"}


def test_a_limit_change_reaches_the_render_key_and_the_text() -> None:
    def rendered(limit: float) -> tuple[object, str]:
        agent = _multiplier_agent(
            queue_capacity_multiplier=0.6, runner_effective_limit=limit
        )
        key = agent_render_key(
            agent,
            0,
            is_selected=False,
            fold_annotation="",
            is_expanded=False,
            is_marked=False,
            hint_char=None,
            now=None,
        )
        return key, format_agent_option(agent, 0, is_selected=False)[0].plain

    first_key, first = rendered(20.0)
    second_key, second = rendered(10.0)
    assert first_key != second_key
    assert "c0.6x=12" in first
    assert "c0.6x=6" in second


def test_queue_ladder_columns_stay_aligned_beside_an_integer_budget() -> None:
    def entry(name: str, **fields) -> RunnerQueueEntry:
        return RunnerQueueEntry(
            identity=(AgentType.RUNNING, name, name),
            presented_name=name,
            wait_runners_explicit=True,
            priority=20,
            slot_requested_at="2026-07-25T12:00:00Z",
            status="QUEUED",
            **fields,
        )

    selected = _multiplier_agent(
        cl_name="front",
        raw_suffix="front",
        agent_name="front",
        runner_effective_limit=20.0,
        runner_slot_queue_position=1,
        runner_slot_queue_size=3,
    )
    header, _ = build_header_text(
        selected,
        cheap=True,
        runner_capacity=RunnerCapacitySnapshot(
            effective_limit=20.0,
            queued_count=3,
            queue=(
                entry("front", threshold=5),
                entry("scaled", threshold=None, capacity_multiplier=0.6),
                entry("fixed", threshold=3),
            ),
        ),
    )
    lines = header.plain.splitlines()
    # The selected row's highlighted rank starts two cells farther left.
    scaled = next(line for line in lines if "scaled" in line)
    fixed = next(line for line in lines if "fixed" in line)
    assert "c0.6x=12 p20" in scaled
    assert "c3       p20" in fixed
    assert scaled.index("p20") == fixed.index("p20")


def test_ladder_and_header_agree_on_a_restored_integer_beside_a_multiplier() -> None:
    from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
    from sase.ace.tui.widgets._queue_lanes import queue_breakdown_text

    agent = _multiplier_agent(
        status="WAITING",
        cl_name="alpha",
        raw_suffix="alpha",
        artifacts_dir="/tmp/project/artifacts/ace-run/alpha",
        pid=100,
        queue_capacity=0,
        queue_capacity_explicit=False,
        runner_effective_limit=None,
    )
    capacity = refresh_runner_slot_context([agent], effective_limit=8)

    (entry,) = capacity.queue
    assert entry.wait_runners_explicit is False
    assert (entry.threshold, entry.capacity_multiplier) == (None, 1.5)
    assert queue_breakdown_text(capacity.queue_lanes, named=3).plain == " (1 c1.5x=12)"
    header, _ = build_header_text(agent, cheap=True, runner_capacity=capacity)
    assert "c1.5x=12" in header.plain
