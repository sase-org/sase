"""The deck header's one ``Queue:`` field, across row kinds and capacity states."""

from __future__ import annotations

from datetime import datetime
from io import StringIO
from itertools import product

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_runner_slots import (
    RunnerCapacitySnapshot,
    RunnerQueueEntry,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_clan import (
    build_clan_detail_text,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_header_renderable import (
    AgentHeaderRenderable,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_display_state import DetailHeaderSummary
from sase.ace.tui.models._queue_budget import row_is_queued
from sase.ace.tui.widgets._queue_weight_badge import agent_queue_budget_badge
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from sase.ace.tui.widgets.prompt_panel._agent_queue_section import (
    runner_queue_selection,
)
from tests.ace.tui.models._agent_tree_clan_status_helpers import make_base_agent
from tests.ace.tui.widgets._agent_display_helpers import make_agent

_NOW = datetime(2026, 7, 25, 8, 5)
_REQUESTED = "2026-07-25T12:00:00Z"
_SHORT = ({"code": "insufficient-capacity", "message": "Insufficient."},)


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch, tz_divergence: None) -> None:
    for module in ("_agent_queue_field", "_agent_queue_section"):
        monkeypatch.setattr(
            f"sase.ace.tui.widgets.prompt_panel.{module}.local_now", lambda: _NOW
        )


def _field(agent: Agent) -> str:
    """Return the field without its label, one row per line."""
    section = build_queue_section(agent)
    return "" if section is None else "\n".join(line.plain for line in section.lines)


def _waiter(**overrides: object) -> Agent:
    values: dict[str, object] = {
        "status": "QUEUED",
        "agent_name": "waiter",
        "queue_weight": 4.0,
        "queue_weight_explicit": True,
        "queue_capacity": 16,
        "queue_capacity_explicit": True,
        "slot_requested_at": _REQUESTED,
        "runner_occupied_capacity": 23.0,
        "runner_effective_limit": 32.0,
        "runner_admission_limit": 16.0,
        "runner_slot_queue_position": 5,
        "runner_slot_queue_size": 5,
        "runner_capacity_blockers": _SHORT,
        "runner_capacity_shortfall": 11.0,
        "runner_eligible": False,
    }
    values.update(overrides)
    return make_agent(**values)


def _charged(state: str | None, **overrides: object) -> Agent:
    values: dict[str, object] = {
        "agent_name": "worker",
        "runner_effective_limit": 32.0,
        "capacity_state": state,
        "capacity_accounting_available": True,
    }
    values.update(overrides)
    return make_agent(**values)


# -- queued rows ----------------------------------------------------------------


def test_a_queued_agent_reads_place_then_reason() -> None:
    header, _ = build_header_text(_waiter(), cheap=True)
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
    text = _field(_waiter(**overrides))
    assert text.splitlines()[0] == f"#5 of 5 · 5m in queue{place}"
    assert text.count("priority") == (1 if place else 0)


def test_missing_place_facts_are_left_out() -> None:
    first = _field(_waiter(runner_slot_queue_size=None)).splitlines()[0]
    assert first == "#5 · 5m in queue"
    unknown = _waiter(runner_slot_queue_position=None, slot_requested_at=None)
    assert _field(unknown).splitlines()[0] == "in line, place not known yet"


def test_settings_stand_in_for_a_missing_reason() -> None:
    silent: dict[str, object] = {
        "runner_capacity_blockers": (),
        "runner_capacity_shortfall": None,
        "runner_admission_limit": None,
        "runner_eligible": None,
    }
    assert _field(_waiter(**silent)).splitlines()[1] == "needs 4 units · own limit 16"
    defaults = _waiter(
        **silent, queue_weight=None, queue_capacity=None, queue_capacity_explicit=False
    )
    assert _field(defaults) == "#5 of 5 · 5m in queue"


def test_a_hold_keeps_the_settings_that_its_sentence_leaves_out() -> None:
    hold = {"code": "hold-barrier", "message": "held by agent:lead (expires in 2h)"}
    held = _waiter(runner_capacity_blockers=(hold,), runner_capacity_shortfall=0.0)
    assert _field(held).splitlines()[1] == (
        "held by agent:lead (expires in 2h) · needs 4 units · own limit 16"
    )


def test_a_current_evaluation_outranks_the_last_polls_hold() -> None:
    # 2026-07-25 08:35 in the pinned zone, half an hour from now.
    expires = datetime.fromisoformat("2026-07-25T12:35:00+00:00").timestamp()
    released = _waiter(
        held_by="agent:lead",
        hold_expires_at=expires,
        runner_capacity_blockers=(),
        runner_capacity_shortfall=0.0,
        runner_eligible=True,
    )
    assert "held by" not in _field(released)
    assert "ready to start (needs 4, 23 in use, own limit 16)" in _field(released)

    unjudged: dict[str, object] = {
        "held_by": "agent:lead",
        "runner_capacity_blockers": (),
        "runner_capacity_shortfall": None,
        "runner_admission_limit": None,
        "runner_eligible": None,
    }
    assert "held by agent:lead (expires in 30m)" in _field(
        _waiter(**unjudged, hold_expires_at=expires)
    )
    assert "held by" not in _field(_waiter(**unjudged, hold_expires_at=expires - 3600))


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
            blockers=_SHORT,
            capacity_shortfall=2.0,
            queue_position=position,
        )

    # The first of the four waiters has no loaded row anywhere.
    agent = _waiter(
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


# -- shares of the machine limit ------------------------------------------------------

_HOLD = {"code": "hold-barrier", "message": "held by agent:lead (expires in 2h)"}


def _scaled(multiplier: float = 0.75, **overrides: object) -> Agent:
    """Return a queued agent whose limit is a share of 32 units."""
    values: dict[str, object] = {
        "queue_capacity": None,
        "queue_capacity_multiplier": multiplier,
        "runner_occupied_capacity": 29.0,
        "runner_admission_limit": 24.0,
        "runner_capacity_shortfall": 9.0,
    }
    values.update(overrides)
    return _waiter(**values)


def _badge(agent: Agent) -> str:
    badge = agent_queue_budget_badge(agent)
    return "" if badge is None else badge.plain


def test_a_queued_share_is_worked_out_on_its_own_line() -> None:
    section = build_queue_section(
        _scaled(runner_slot_queue_position=1, runner_slot_queue_size=3)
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
    agent = _scaled(
        multiplier,
        queue_weight=weight,
        runner_admission_limit=admission if reported else None,
    )
    lines = _field(agent).splitlines()
    assert _badge(agent) == badge
    star = "" if "raised" in explanation else "*"
    assert lines[1].endswith(f", own limit {admission:g}{star})")
    assert lines[2:] == [explanation]
    assert explanation.startswith(f"{badge[1:]} = ")


def test_a_share_above_the_machine_limit_is_gold_with_its_star() -> None:
    section = build_queue_section(_scaled(1.5, runner_admission_limit=48.0))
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
            {"runner_capacity_blockers": (_HOLD, *_SHORT)},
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
    assert _field(_scaled(**overrides)).splitlines()[1:] == rest


def test_a_serial_turn_explains_only_a_number_that_its_sentence_uses() -> None:
    serial = {"parent_timestamp": "20260725080000", "agent_name": "lead--code"}
    assert _field(_scaled(**serial)).splitlines()[2:] == [
        "24* = 0.75x of the machine limit 32"
    ]
    held = _scaled(
        **serial, runner_capacity_blockers=(_HOLD,), runner_capacity_shortfall=0.0
    )
    assert _field(held).splitlines()[1:] == ["held by agent:lead (expires in 2h)"]
    unknown = _scaled(**serial, runner_effective_limit=None)
    assert len(_field(unknown).splitlines()) == 2


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("admission", [12.0, None])
def test_an_evaluated_share_uses_the_ladders_limit_and_not_a_stale_rows(
    held: bool, admission: float | None
) -> None:
    agent = _scaled(cl_name="first", raw_suffix="first", agent_name="first")
    entry = RunnerQueueEntry(
        identity=agent.identity,
        presented_name="first",
        threshold=None,
        wait_runners_explicit=True,
        capacity_multiplier=0.75,
        priority=10,
        slot_requested_at=_REQUESTED,
        status="QUEUED",
        requested_weight=4.0,
        requested_weight_explicit=True,
        admission_limit=admission,
        blockers=(_HOLD,) if held else _SHORT,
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
    starter = _charged(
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
            _charged(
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
    assert _field(session) == (
        "holds 2 of the machine's 32 units"
        " · own limit 16* = 0.5x of the machine limit 32"
    )
    # Two holders leave no one share to show, and the starter's would mislead.
    ambiguous = _scaled_session((0.5, 2.0), (0.25, 1.0))
    assert _badge(ambiguous) == ""
    assert _field(ambiguous) == "holds 3 of the machine's 32 units"


@pytest.mark.parametrize("status", ["DONE", "FAILED"])
def test_a_finished_share_is_shown_at_the_current_limit_only(status: str) -> None:
    stale = _charged(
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
    assert _field(stale) == f"{text} (24* at the current limit of 32)"
    stale.runner_effective_limit = 16.0
    assert _field(stale) == f"{text} (12* at the current limit of 16)"
    stale.runner_effective_limit = None
    assert (_badge(stale), _field(stale)) == ("c?", text)


def test_a_container_names_the_machine_for_its_remote_waiting_turn() -> None:
    turn = _scaled(runner_capacity_blockers=(), runner_eligible=None)
    session = make_agent(
        status="QUEUED",
        agent_name="lead",
        fleet_origin_alias="apollo",
        runner_effective_limit=32.0,
    )
    session.wait_display_source = turn
    assert _badge(session) == "c?"
    assert _field(session).splitlines()[1] == (
        "needs 4 units · own limit 0.75x of apollo's machine limit"
    )


# -- which rows are at admission --------------------------------------------------


def test_only_a_real_rank_or_status_puts_a_row_in_the_queue() -> None:
    assert row_is_queued(_waiter())
    assert row_is_queued(_waiter(status="WAITING"))
    # A request time alone does not: its dependencies may still be running.
    assert not row_is_queued(_waiter(status="WAITING", runner_slot_queue_position=None))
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
        assert _field(row) == ""


def test_a_ranked_waiting_row_hides_its_satisfied_dependencies() -> None:
    ranked, _ = build_header_text(
        _waiter(status="WAITING", waiting_for=["dep"]), cheap=True
    )
    assert "Queue: #5 of 5" in ranked.plain
    assert "Wait:" not in ranked.plain
    earlier, _ = build_header_text(
        _waiter(status="WAITING", waiting_for=["dep"], runner_slot_queue_position=None),
        cheap=True,
    )
    assert "Queue: needs 4 units · own limit 16\n" in earlier.plain
    assert "Wait: [agents] dep" in earlier.plain


# -- charges and settings -----------------------------------------------------------

_SET: dict[str, object] = {
    "queue_weight": 4.0,
    "queue_weight_explicit": True,
    "queue_capacity": 16,
    "queue_capacity_explicit": True,
}


@pytest.mark.parametrize(
    ("agent", "text"),
    [
        (
            _charged(
                "holding", capacity_charged=4.0, **{**_SET, "queue_capacity": 100}
            ),
            "holds 4 of the machine's 32 units · own limit 100",
        ),
        (
            _charged("holding", capacity_charged=1.0),
            "holds 1 of the machine's 32 units",
        ),
        (
            _charged("holding", capacity_charged=4.0, runner_effective_limit=None),
            "holds 4 units",
        ),
        (
            _charged("holding", capacity_charged=4.0, runner_effective_limit=3.0),
            "holds 4 units · machine limit 3",
        ),
        (
            _charged("holding", capacity_charged=2.0, **_SET),
            "requested 4 units · holds 2 of the machine's 32 units · own limit 16",
        ),
        (
            _charged(
                "holding",
                capacity_charged=0.0,
                queue_weight=0.0,
                queue_weight_explicit=True,
            ),
            "holds no units (weight 0)",
        ),
        (_charged("holding"), "units unknown"),
        (
            _charged("riding_claim", capacity_claim_holder_name="lead--plan"),
            "shares units held by lead--plan",
        ),
        (
            _charged("riding_claim", capacity_claim_holder_dir="/tmp/runs/lead"),
            "shares units held by lead",
        ),
        (
            _charged(
                "not_holding", capacity_reason="pending_question", status="QUESTION"
            ),
            "holds no units while it waits for an answer",
        ),
        (
            _charged("not_holding", capacity_reason="pending_gate", status="PLAN"),
            "holds no units while its gate is open",
        ),
        (_charged("not_holding", capacity_reason="not_started"), "holds no units"),
        (
            _charged("unknown", capacity_reason="no_entry"),
            "units not known: not in the latest scan",
        ),
        (
            _charged("unknown", capacity_reason="unavailable"),
            "units not known: this machine's load could not be read",
        ),
        (
            _charged("unknown", capacity_reason="no_pid"),
            "units not known: no process recorded",
        ),
        (
            _charged(
                "unknown", capacity_reason="invalid_weight", queue_weight_invalid=True
            ),
            "units not known: its weight is not valid",
        ),
        (_charged("unknown"), "units unknown"),
        # Before the first snapshot, and for a start with no charge yet.
        (_charged(None, **_SET), "needs 4 units · own limit 16"),
        (_charged(None), ""),
        (
            _charged(
                "not_holding", capacity_reason="not_started", status="STARTING", **_SET
            ),
            "needs 4 units · own limit 16",
        ),
        # Only a Running row draws the mark that an unknown charge explains.
        (_charged("unknown", capacity_reason="no_entry", status="WAITING"), ""),
    ],
)
def test_a_live_row_says_what_it_holds(agent: Agent, text: str) -> None:
    assert _field(agent) == text


@pytest.mark.parametrize("status", ["DONE", "FAILED"])
def test_a_finished_row_shows_only_what_it_was_launched_with(status: str) -> None:
    stale = _charged("holding", capacity_charged=4.0, status=status, **_SET)
    assert _field(stale) == "needed 4 units · own limit 16"
    plain = _charged("unknown", capacity_reason="no_entry", status=status)
    assert _field(plain) == ""
    header, _ = build_header_text(plain, cheap=True)
    assert "Queue:" not in header.plain
    raised = _charged(None, status=status, **{**_SET, "queue_capacity": 2})
    assert _field(raised) == "needed 4 units · own limit 2"
    scaled = _charged(None, status=status, queue_capacity_multiplier=0.6)
    assert _field(scaled) == (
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
    assert _field(make_agent(**values)) == text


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

    waiting = make_agent(status="WAITING", runner_effective_limit=32.0, **_SET)
    assert "#87D7D7" in styles(waiting, "4")
    assert "#87AFD7" in styles(waiting, "16")
    waiting.queue_capacity = 100
    assert "#FFD700" in styles(waiting, "100")
    assert "#FFD700" in styles(_waiter(runner_admission_limit=40.0), "40")
    blocked = _waiter(runner_capacity_blockers=({"code": "invalid-request-weight"},))
    assert "#FFAF5F" in styles(blocked, "cannot start")


# -- row kinds ----------------------------------------------------------------------


def test_remote_rows_never_borrow_this_machines_load() -> None:
    local: dict[str, object] = {
        "fleet_origin_alias": "apollo",
        "runner_occupied_capacity": 23.0,
        "runner_effective_limit": 32.0,
        "capacity_state": "holding",
        "capacity_charged": 4.0,
        **_SET,
    }
    assert _field(make_agent(**local)) == "requested 4 units · own limit 16"
    done = make_agent(**{**local, "status": "DONE"})
    assert _field(done) == "needed 4 units · own limit 16"
    plain = make_agent(
        fleet_origin_alias="apollo",
        capacity_state="unknown",
        capacity_reason="no_entry",
    )
    assert _field(plain) == ""
    queued = make_agent(**{**local, "status": "QUEUED"}, slot_requested_at=_REQUESTED)
    assert _field(queued) == (
        "in line on apollo · 5m in queue\nneeds 4 units · own limit 16"
    )
    scaled = make_agent(
        fleet_origin_alias="apollo",
        queue_capacity_multiplier=0.6,
        runner_effective_limit=32.0,
    )
    assert _field(scaled) == "own limit 0.6x of apollo's machine limit"


def test_serial_turns_hide_settings_but_keep_place_reason_and_charge() -> None:
    serial = {"parent_timestamp": "20260725080000", "agent_name": "lead--code"}
    assert _field(make_agent(status="WAITING", **serial, **_SET)) == ""
    assert _field(_charged("holding", capacity_charged=4.0, **{**serial, **_SET})) == (
        "holds 4 of the machine's 32 units"
    )
    assert _field(_waiter(**serial)) == (
        "#5 of 5 · 5m in queue\n"
        "waiting for 11 units to free up (needs 4, 23 in use, own limit 16)"
    )
    parallel = make_agent(
        status="WAITING", agent_session_parallel=True, **serial, **_SET
    )
    assert _field(parallel) == "needs 4 units · own limit 16"


@pytest.mark.parametrize(
    "kind",
    [
        {"agent_session_role": "monitor", "role_suffix": "--mon"},
        {"agent_session_role": "gate", "gate_id": "g1"},
    ],
)
def test_monitor_and_gate_turns_show_only_their_charge(kind: dict[str, object]) -> None:
    turn = _charged("holding", capacity_charged=1.0, **{**kind, **_SET})
    assert _field(turn) == "holds 1 of the machine's 32 units"
    turn.capacity_charged = 0.0
    assert _field(turn) == "holds no units (weight 0)"


def test_steps_and_named_procs_have_no_field() -> None:
    step = make_agent(parent_workflow="flow", parent_timestamp="t", **_SET)
    proc = make_agent(agent_type=AgentType.NAMED_PROC, **_SET)
    assert step.is_workflow_step_child and proc.is_named_proc
    assert build_queue_section(step) is build_queue_section(proc) is None


def test_an_unnamed_agent_still_has_the_field() -> None:
    header, _ = build_header_text(_waiter(agent_name=None), cheap=True)
    assert "Name: unassigned\nQueue: #5 of 5 · " in header.plain


def test_a_session_uses_the_settings_of_the_turn_that_holds_the_units() -> None:
    starter = _charged(
        "holding",
        capacity_charged=2.0,
        agent_name="lead",
        agent_session="lead",
        agent_session_role="root",
        plan_chain_root=True,
        raw_suffix="20260725080000",
        **_SET,
    )
    turn = _charged(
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
    assert _field(starter) == "holds 2 of the machine's 32 units · own limit 8"
    # Two turns hold units, so neither one's settings explain the sum.
    other = _charged(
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
    assert _field(starter) == "holds 3 of the machine's 32 units"


# -- clans ----------------------------------------------------------------------------


def _clan(*members: Agent) -> Agent:
    container = project_clan_tree(list(members))[0]
    assert container.is_clan_container
    container.runner_effective_limit = 32.0
    return container


def _clan_field(container: Agent) -> list[str]:
    lines = build_clan_detail_text(container, now=_NOW).plain.splitlines()
    start = next((i for i, x in enumerate(lines) if x.startswith("Queue: ")), None)
    if start is None:
        return []
    rest = [line for line in lines[start + 1 :] if line.startswith("       ")]
    return [lines[start], *rest[:1]]


def _member(name: str, status: str = "RUNNING", **fields: object) -> Agent:
    member = make_base_agent(f"research.{name}", name, status=status)
    for field, value in fields.items():
        setattr(member, field, value)
    return member


def test_clan_sums_its_charge_with_or_without_a_budget() -> None:
    clan = _clan(_member("one"), _member("two"))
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
        return _member(
            name,
            "QUEUED",
            slot_requested_at=_REQUESTED,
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

    clan = _clan(_member("one", "DONE"), queued("two", 3))
    assert _clan_field(clan) == [
        "Queue: #3 of 4 · 5m in queue · priority 20 · held by agent:lead (expires in 2h)"
    ]
    assert "Status: QUEUED [Q1 D1]\n" in build_clan_detail_text(clan).plain

    both = _clan(queued("one", 1), queued("two", 3))
    assert _clan_field(both) == []


# -- layout and wording across every state --------------------------------------------


def _rendered(renderable: object, width: int) -> list[str]:
    stream = StringIO()
    Console(file=stream, width=width, color_system=None).print(renderable, end="")
    return [line.rstrip() for line in stream.getvalue().splitlines()]


@pytest.mark.parametrize("width", [56, 110])
@pytest.mark.parametrize("detached", [False, True])
@pytest.mark.parametrize("kind", ["agent", "share", "clan"])
def test_long_text_wraps_under_the_value_column(
    width: int, detached: bool, kind: str
) -> None:
    if kind != "clan":
        header, _ = build_header_text(
            _waiter()
            if kind == "agent"
            else _scaled(0.1, queue_weight=5.0, runner_admission_limit=5.0),
            cheap=True,
            detach_identity=detached,
        )
    else:
        members = [
            _member(
                str(index),
                queue_capacity=index + 1 if index < 14 else None,
                queue_capacity_explicit=index < 14,
            )
            for index in range(16)
        ]
        header = build_clan_detail_text(
            _clan(*members), now=_NOW, detach_identity=detached
        )
    assert isinstance(header, AgentHeaderRenderable)
    shown: object = header
    if detached:
        assert header.identity_header is not None
        shown = header.identity_header.expanded
    lines = _rendered(shown, width)
    start = next(i for i, line in enumerate(lines) if line.startswith("Queue: "))
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if not line.startswith("       "):
            break
        block.append(line)
    assert all(cell_len(line) <= width for line in block)
    rows = (5, 3) if kind == "share" else (3, 2)
    assert len(block) == rows[0 if width == 56 else 1]
    assert all(line[7] != " " for line in block[1:])


def test_no_state_repeats_the_label_or_brings_back_the_old_words() -> None:
    statuses = [
        "RUNNING",
        "QUEUED",
        "WAITING",
        "STARTING",
        "QUESTION",
        "DONE",
        "FAILED",
    ]
    states = [None, "holding", "riding_claim", "waiting", "not_holding", "unknown"]
    reasons = [None, "no_entry", "unavailable", "queued", "done", "pending_gate"]
    old = ("Weight:", "Capacity:", "[capacity]", "accounting", "(queued)", "None")
    for status, state, reason in product(statuses, states, reasons):
        header, _ = build_header_text(
            _charged(
                state,
                status=status,
                capacity_reason=reason,
                capacity_charged=4.0,
                slot_requested_at=_REQUESTED,
                **_SET,
            ),
            cheap=True,
        )
        assert header.plain.count("Queue:") <= 1, (status, state, reason)
        assert not any(word in header.plain for word in old), (status, state, reason)


def test_the_logical_text_is_what_the_responsive_form_draws() -> None:
    section = build_queue_section(_waiter())
    assert section is not None
    assert isinstance(section.logical_text, Text)
    assert _rendered(section, 200) == section.logical_text.plain.splitlines()


def test_one_blank_row_separates_the_fields_from_the_raw_prompt() -> None:
    header, _ = build_header_text(_waiter(), cheap=True, detach_identity=True)
    assert isinstance(header, AgentHeaderRenderable)
    assert header.identity_header is not None
    identity = header.identity_header.with_raw_prompt(Text("do the work"))
    lines = _rendered(identity.expanded_renderable(), 110)
    heading = lines.index("AGENT RAW PROMPT")
    assert lines[heading - 1] == ""
    assert lines[heading - 2].startswith("Timestamps: ")
