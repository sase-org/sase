"""Role lines (``%queue(..., role=...)``) in the deck header's ``Queue:`` field."""

from __future__ import annotations

import json
from datetime import datetime
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.cells import cell_len
from rich.console import Console

from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models._dedup import _merge_agent_fields
from sase.ace.tui.models._loaders._compact_meta_enrichment import (
    enrich_agent_from_compact_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment import (
    enrich_agent_from_meta,
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.fleet_agents import project_fleet_agents
from sase.ace.tui.widgets._agent_list_render_agent import format_agent_option
from sase.ace.tui.widgets.prompt_panel._agent_display_header_renderable import (
    AgentHeaderRenderable,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_hint_cache import (
    _queue_field_signature,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from sase.ace.tui.widgets.prompt_panel._queue_detail_signature import (
    queue_detail_signature,
)
from sase.core.agent_scan_facade import scan_agent_artifacts, scan_agent_artifacts_list
from sase.core.runner_slots.role_grant import (
    GRANT_HANDED_ON,
    GRANT_QUEUED,
    GRANTED_AT_ONCE,
)
from tests.ace.tui._fleet_summary_fixture import fleet_summary
from tests.ace.tui.fleet_fixture import fleet_host_response
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_queue_field_helpers import (
    charged_agent,
    pin_queue_clock,  # noqa: F401 (registers the autouse fixture)
    queue_field,
    scaled_waiter,
)

_ASKED = "2026-07-25T12:02:00+00:00"
_ENDED = "2026-07-25T12:04:00+00:00"
_WORKER_LINE = {"worker": {"queue_capacity_multiplier": 0.5, "priority": 20}}


def _grant(how: str = GRANTED_AT_ONCE, **fields: object) -> dict[str, object]:
    return {
        "role": "worker",
        "weight": 4.0,
        "how": how,
        "reason": "Run cargo test",
        "requested_at": _ASKED,
        "granted_at": _ASKED if how == GRANTED_AT_ONCE else None,
        "ended_at": None,
        **fields,
    }


def _planner(**overrides: object) -> Agent:
    values: dict[str, object] = {
        "agent_name": "plan",
        "capacity_charged": 1.0,
        "agent_role": "planner",
        "queue_roles": _WORKER_LINE,
    }
    values.update(overrides)
    return charged_agent("holding", **values)


def test_planner_shows_worker_turns_line_and_adds_no_row_badge() -> None:
    planner = _planner()
    plain = _planner(queue_roles=None)
    assert queue_field(planner).splitlines() == [
        "holds 1 of the machine's 32 units",
        "worker turns: own limit 16* = 0.5x of the machine limit 32 · priority 20",
    ]
    assert (
        format_agent_option(planner, 0, is_selected=False)[0]
        == (format_agent_option(plain, 0, is_selected=False)[0])
    )


def test_worker_turns_line_styles_role_and_numbers() -> None:
    section = build_queue_section(_planner())
    assert section is not None
    line = section.lines[1]
    assert any(
        line.plain[span.start : span.end] == "worker turns:" and span.style == "#5FD7AF"
        for span in line.spans
    )
    assert any(
        line.plain[span.start : span.end] == "16*" and span.style == "#87AFD7"
        for span in line.spans
    )
    over = build_queue_section(
        _planner(queue_roles={"worker": {"queue_capacity_multiplier": 1.5}})
    )
    assert over is not None
    assert any(
        over.lines[1].plain[span.start : span.end] == "48*" and span.style == "#FFD700"
        for span in over.lines[1].spans
    )


def test_plain_agent_also_shows_the_worker_turns_line() -> None:
    plain = charged_agent(
        "holding",
        agent_name="fix",
        capacity_charged=1.0,
        agent_role="default",
        queue_roles={"worker": {"queue_capacity": 20}},
    )
    assert queue_field(plain).splitlines() == [
        "holds 1 of the machine's 32 units",
        "worker turns: own limit 20",
    ]


@pytest.mark.parametrize(
    ("roles", "expected"),
    [
        (
            {"worker": {"queue_capacity": 16}},
            ["worker turns: own limit 16"],
        ),
        (
            {"worker": {"priority": 20}},
            ["worker turns: priority 20"],
        ),
        (
            {"worker": {"priority": 10}},
            ["worker turns: priority 10"],
        ),
        (
            {"worker": {"weight": 2.0}},
            ["worker turns: need 2 units"],
        ),
        (
            {"worker": {"weight": 1.0}},
            ["worker turns: need 1 unit"],
        ),
        (
            {"worker": {"weight": 0.0}},
            ["worker turns: need 0 units"],
        ),
        (
            {"worker": {"queue_capacity_multiplier": 0.5, "priority": 20, "weight": 2}},
            [
                "worker turns: need 2 units"
                " · own limit 16* = 0.5x of the machine limit 32 · priority 20"
            ],
        ),
        (
            {
                "worker": {"queue_capacity": 6},
                "reviewer": {"priority": 5},
            },
            [
                "reviewer turns: priority 5",
                "worker turns: own limit 6",
            ],
        ),
    ],
)
def test_only_set_values_and_role_names_appear(
    roles: dict[str, dict[str, object]], expected: list[str]
) -> None:
    assert queue_field(_planner(queue_roles=roles)).splitlines()[1:] == expected


@pytest.mark.parametrize(
    ("status", "grant", "role"),
    [
        ("RUNNING", _grant(GRANTED_AT_ONCE), "worker"),
        ("RUNNING", _grant(GRANT_HANDED_ON), "planner"),
        ("RUNNING", _grant(GRANT_QUEUED, granted_at=_ASKED), "worker"),
    ],
)
def test_borrowing_the_role_hides_its_line_and_skips_its_limit(
    status: str, grant: dict[str, object], role: str
) -> None:
    agent = _planner(
        status=status,
        capacity_charged=4.0 if role == "worker" else 1.0,
        agent_role=role,
        role_grant=grant,
    )
    lines = queue_field(agent).splitlines()
    assert lines == [f"holds {4 if role == 'worker' else 1} of the machine's 32 units"]


def test_borrowing_in_queue_hides_the_worker_turns_line() -> None:
    queued_borrow = scaled_waiter(
        queue_capacity=None,
        queue_capacity_multiplier=None,
        queue_capacity_explicit=False,
        runner_occupied_capacity=30.0,
        runner_admission_limit=32.0,
        runner_capacity_shortfall=2.0,
        agent_role="worker",
        role_grant=_grant(GRANT_QUEUED),
        queue_roles=_WORKER_LINE,
    )
    text = queue_field(queued_borrow)
    assert "worker turns:" not in text
    assert "machine limit 32" in text


def test_after_an_ended_borrow_the_line_returns_while_the_turn_goes_on() -> None:
    agent = _planner(
        agent_role="planner",
        role_grant=_grant(GRANTED_AT_ONCE, ended_at=_ENDED),
    )
    assert queue_field(agent).splitlines()[1] == (
        "worker turns: own limit 16* = 0.5x of the machine limit 32 · priority 20"
    )


def test_queued_coder_shows_the_line_as_its_own_limit_without_worker_turns() -> None:
    coder = scaled_waiter(
        0.5,
        runner_occupied_capacity=23.0,
        runner_admission_limit=16.0,
        runner_capacity_shortfall=11.0,
        wait_priority=20,
        wait_priority_explicit=True,
        agent_role="worker",
        queue_roles=_WORKER_LINE,
    )
    assert queue_field(coder).splitlines() == [
        "#5 of 5 · 5m in queue · priority 20",
        "waiting for 11 units to free up (needs 4, 23 in use, own limit 16*)",
        "16* = 0.5x of the machine limit 32",
    ]


def test_cleared_queued_coder_does_not_bring_back_the_role_line() -> None:
    cleared = scaled_waiter(
        queue_capacity=0,
        queue_capacity_multiplier=None,
        queue_capacity_explicit=False,
        runner_occupied_capacity=30.0,
        runner_admission_limit=32.0,
        runner_capacity_shortfall=2.0,
        agent_role="worker",
        queue_roles=_WORKER_LINE,
    )
    text = queue_field(cleared)
    assert "worker turns:" not in text
    assert "own limit" not in text
    assert "machine limit 32" in text


def test_running_and_waiting_coders_show_the_role_line_as_a_typed_limit() -> None:
    running = charged_agent(
        "holding",
        capacity_charged=4.0,
        queue_weight=4.0,
        queue_weight_explicit=True,
        agent_role="worker",
        queue_roles=_WORKER_LINE,
    )
    assert queue_field(running) == (
        "holds 4 of the machine's 32 units"
        " · own limit 16* = 0.5x of the machine limit 32 · priority 20"
    )
    waiting = make_agent(
        status="WAITING",
        runner_effective_limit=32.0,
        queue_weight=4.0,
        queue_weight_explicit=True,
        agent_role="worker",
        queue_roles=_WORKER_LINE,
    )
    assert queue_field(waiting) == (
        "needs 4 units · own limit 16* = 0.5x of the machine limit 32 · priority 20"
    )
    # A plain limit on the coder wins over the role line; the line's priority stays.
    overridden = charged_agent(
        "holding",
        capacity_charged=4.0,
        queue_weight=4.0,
        queue_weight_explicit=True,
        queue_capacity=12,
        queue_capacity_explicit=True,
        agent_role="worker",
        queue_roles=_WORKER_LINE,
    )
    assert queue_field(overridden) == (
        "holds 4 of the machine's 32 units · own limit 12 · priority 20"
    )


def test_a_configured_role_limit_wins_over_a_line_that_did_not_apply() -> None:
    """An edit removed the line's limit, and the role's own setting took over."""
    fields: dict[str, object] = {
        "capacity_charged": 4.0,
        "queue_weight": 4.0,
        "queue_weight_explicit": True,
        "queue_capacity_multiplier": 0.75,
        "queue_capacity_role": "worker",
        "agent_role": "worker",
        "queue_roles": _WORKER_LINE,
    }
    assert queue_field(charged_agent("holding", **fields)) == (
        "holds 4 of the machine's 32 units · own limit 24* = 0.75x of the machine"
        " limit 32, from the worker role · priority 20"
    )
    assert "own limit" not in queue_field(
        charged_agent("holding", status="DONE", **fields)
    )


def _row(agent: Agent) -> str:
    return format_agent_option(agent, 0, is_selected=False)[0].plain


def _coder(**overrides: object) -> Agent:
    values: dict[str, object] = {
        "capacity_charged": 4.0,
        "queue_weight": 4.0,
        "queue_weight_explicit": True,
        "agent_role": "worker",
        "queue_roles": _WORKER_LINE,
    }
    values.update(overrides)
    return charged_agent("holding", **values)


def test_a_running_coders_row_marks_the_role_line_as_a_typed_limit() -> None:
    assert "▰4 c16*" in _row(_coder())
    assert "▰4 c6" in _row(_coder(queue_roles={"worker": {"queue_capacity": 6}}))
    # A line that sets no limit, and one for a role the turn only borrowed.
    assert " c" not in _row(_coder(queue_roles={"worker": {"priority": 20}}))
    assert " c16*" not in _row(_coder(role_grant=_grant()))
    # The coder's own limit, typed or from its role's settings, still wins.
    typed = {"queue_capacity": 12, "queue_capacity_explicit": True}
    assert "▰4 c12" in _row(_coder(**typed))
    configured = {"queue_capacity_multiplier": 0.75, "queue_capacity_role": "worker"}
    assert "▰4 c24*" in _row(_coder(**configured))


def test_a_queued_row_takes_its_limit_from_the_queue_and_not_from_the_line() -> None:
    cleared: dict[str, object] = {
        "queue_capacity": 0,
        "queue_capacity_multiplier": None,
        "queue_capacity_explicit": False,
        "agent_role": "worker",
        "queue_roles": _WORKER_LINE,
    }
    assert "c16*" not in _row(scaled_waiter(0.5, **cleared))
    # Before its first place is known, the row can still read WAITING.
    unplaced = scaled_waiter(
        0.5, **cleared, status="WAITING", runner_slot_queue_position=None
    )
    assert "c16*" not in _row(unplaced)


def test_a_role_lines_share_follows_a_new_machine_limit() -> None:
    from sase.ace.tui.actions.agents._capacity_budget_refresh import (
        DrawnBudgets,
        _shows_budget_units,
    )

    coder = _coder()
    drawn = DrawnBudgets(SimpleNamespace(_agents=[coder]))
    assert drawn.changed_rows() == {}
    coder.runner_effective_limit = 20.0
    assert list(drawn.changed_rows().values()) == [coder]
    assert "▰4 c10*" in _row(coder)
    assert _shows_budget_units(coder) and not _shows_budget_units(_planner())


@pytest.mark.parametrize("status", ["DONE", "FAILED"])
def test_finished_sessions_leave_the_worker_turns_line_out(status: str) -> None:
    assert queue_field(_planner(status=status)) == ""


def test_a_session_main_row_follows_its_current_turn() -> None:
    shared = {"cl_name": "s", "agent_session": "s", "runner_effective_limit": 32.0}
    root = charged_agent(
        "holding",
        **shared,
        status="DONE",
        capacity_charged=1.0,
        agent_name="s--plan",
        raw_suffix="20260725080000",
        agent_session_role="root",
        plan_chain_root=True,
        agent_role="planner",
        queue_roles=_WORKER_LINE,
    )
    feedback = charged_agent(
        "holding",
        **shared,
        status="RUNNING",
        capacity_charged=1.0,
        agent_name="s--1",
        raw_suffix="20260725080100",
        parent_timestamp=root.raw_suffix,
        agent_session_role="feedback",
        agent_role="planner",
        queue_roles={"worker": {"queue_capacity": 6}},
    )
    apply_status_overrides([root, feedback])
    root.capacity_state = "holding"
    root.capacity_charged = 1.0
    assert queue_field(root).splitlines() == [
        "holds 1 of the machine's 32 units",
        "worker turns: own limit 6",
    ]

    # Once the coder starts running, the session row shows the coder's own limit.
    feedback.status = "DONE"
    feedback.capacity_state = None
    coder = charged_agent(
        "holding",
        **shared,
        status="RUNNING",
        capacity_charged=4.0,
        queue_weight=4.0,
        queue_weight_explicit=True,
        agent_name="s--code",
        raw_suffix="20260725080200",
        parent_timestamp=root.raw_suffix,
        agent_session_role="code",
        agent_role="worker",
        queue_roles=_WORKER_LINE,
    )
    apply_status_overrides([root, feedback, coder])
    root.capacity_state = "holding"
    root.capacity_charged = 4.0
    assert queue_field(root) == (
        "holds 4 of the machine's 32 units"
        " · own limit 16* = 0.5x of the machine limit 32 · priority 20"
    )


def test_remote_rows_show_the_line_only_when_their_machine_sends_it() -> None:
    sent = fleet_summary(agent_id="new", agent_name="apollo.new")
    sent["queue_roles"] = _WORKER_LINE
    borrowing = fleet_summary(agent_id="borrow", agent_name="apollo.borrow")
    borrowing["queue_roles"] = _WORKER_LINE
    borrowing["role_grant"] = {
        key: value for key, value in _grant().items() if value is not None
    }
    older = fleet_summary(agent_id="old", agent_name="apollo.old")
    response = fleet_host_response(alias="apollo", summaries=(sent, borrowing, older))
    rows = project_fleet_agents(catalog_response=response).fleet_rows
    fields = {row.agent_name: queue_field(row) for row in rows}
    assert fields == {
        "apollo.new": "worker turns: own limit 0.5x of apollo's machine limit · priority 20",
        "apollo.borrow": "",
        "apollo.old": "",
    }


def test_every_loader_and_dedup_carry_agent_role_and_queue_roles(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "projects/demo/artifacts/ace-run/20260725140000"
    directory.mkdir(parents=True)
    meta = {
        "name": "a",
        "agent_role": "planner",
        "queue_roles": _WORKER_LINE,
    }
    (directory / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    (full,) = scan_agent_artifacts(tmp_path / "projects").records
    (compact,) = scan_agent_artifacts_list(tmp_path / "projects").records
    assert full.agent_meta is not None and compact.meta is not None

    rows = [make_agent() for _ in range(3)]
    enrich_agent_from_meta(rows[0], str(directory))
    enrich_agent_from_meta_wire(rows[1], full.agent_meta, None)
    enrich_agent_from_compact_meta(rows[2], compact.meta, None)
    assert [(row.agent_role, row.queue_roles) for row in rows] == [
        ("planner", _WORKER_LINE)
    ] * 3

    merged = make_agent()
    _merge_agent_fields(merged, rows[0])
    assert (merged.agent_role, merged.queue_roles) == ("planner", _WORKER_LINE)


def test_damaged_queue_roles_are_ignored_safely() -> None:
    damaged = _planner(
        queue_roles={"worker": {"weight": -1, "priority": 20}, "Bad Role": 3}
    )
    assert queue_field(damaged).splitlines() == [
        "holds 1 of the machine's 32 units",
        "worker turns: priority 20",
    ]
    unusable = _planner(queue_roles={"worker": {"weight": -1}})
    assert queue_field(unusable) == "holds 1 of the machine's 32 units"


def test_queue_roles_changes_invalidate_detail_and_hint_caches() -> None:
    agent = _planner(queue_roles=None)
    before = (queue_detail_signature(agent, None), _queue_field_signature(agent))
    agent.queue_roles = _WORKER_LINE
    after = (queue_detail_signature(agent, None), _queue_field_signature(agent))
    assert before[0] != after[0]
    assert before[1] != after[1]
    agent.runner_effective_limit = 16.0
    resized = queue_detail_signature(agent, None)
    assert resized != after[0]


@pytest.mark.parametrize("width", [44, 110])
@pytest.mark.parametrize("detached", [False, True])
def test_worker_turns_line_wraps_under_the_value_column(
    width: int, detached: bool
) -> None:
    header, _ = build_header_text(_planner(), cheap=True, detach_identity=detached)
    assert isinstance(header, AgentHeaderRenderable)
    shown: object = header
    if detached:
        assert header.identity_header is not None
        shown = header.identity_header.expanded
    stream = StringIO()
    Console(file=stream, width=width, color_system=None).print(shown, end="")
    lines = [line.rstrip() for line in stream.getvalue().splitlines()]
    start = next(i for i, line in enumerate(lines) if line.startswith("Queue: holds 1"))
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if not line.startswith("       "):
            break
        block.append(line)
    assert all(cell_len(line) <= width for line in block)
    assert all(line.startswith(" " * 7) and line[7] != " " for line in block[1:])
    assert (
        "worker turns: own limit 16* = 0.5x of the machine limit 32 · priority 20"
        in (" ".join(" ".join(block).split()))
    )
