"""An agent's urgency level on its row and in the deck header's ``Queue:`` field."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.ace.tui.models._dedup import _merge_agent_fields
from sase.ace.tui.models._loaders._compact_meta_enrichment import (
    enrich_agent_from_compact_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment import (
    enrich_agent_from_meta,
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models._multiplier_budget import member_list_budget
from sase.ace.tui.models._row_urgency import RowUrgency, attach_row_urgency
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.fleet_agents import project_fleet_agents
from sase.ace.tui.widgets._agent_list_render_agent import format_agent_option
from sase.ace.tui.widgets.prompt_panel._agent_display_hint_cache import (
    _queue_field_signature,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_clan import build_clan_detail_text
from sase.ace.tui.widgets.prompt_panel._queue_detail_signature import (
    queue_detail_signature,
)
from sase.core.agent_scan_facade import scan_agent_artifacts, scan_agent_artifacts_list
from tests._urgency_helpers import LIMIT, UrgentMachine, levels_with
from tests.ace.tui._fleet_summary_fixture import fleet_summary
from tests.ace.tui.fleet_fixture import fleet_host_response
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_queue_field_helpers import (
    charged_agent,
    clan_member,
    pin_queue_clock,  # noqa: F401 (registers the autouse fixture)
    queue_clan,
    queue_field,
    queue_waiter,
)

_WORKER_LINE = {"worker": {"queue_capacity_multiplier": 0.5, "priority": 20}}


@pytest.fixture(autouse=True)
def urgent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return UrgentMachine(monkeypatch)


def _row(agent: Agent) -> str:
    return format_agent_option(agent, 0, is_selected=False)[0].plain


def _waiting(level: int = 2, limit: int = 28, **fields: object) -> Agent:
    """Return a queued worker that waits under *level*'s limit."""
    values: dict[str, object] = {
        "queue_capacity": None,
        "agent_role": "worker",
        "runner_admission_limit": float(limit),
        "runner_capacity_shortfall": 27.0 - limit if limit < 27 else 1.0,
        "runner_occupied_capacity": limit - 3.0,
        "wait_priority": 8,
        "wait_priority_urgency": level,
        **fields,
    }
    agent = queue_waiter(**values)
    agent.set_queue_capacity(limit, explicit=True, urgency_level=level, bounded=True)
    attach_row_urgency([agent], LIMIT)
    return agent


def _holding(role: str = "worker", **fields: object) -> Agent:
    """Return a running agent with a typed U2."""
    values: dict[str, object] = {
        "agent_role": role,
        "capacity_charged": 4.0 if role == "worker" else 1.0,
        "queue_weight": 4.0 if role == "worker" else None,
        "queue_weight_explicit": role == "worker",
        "urgency_level": 2,
        "urgency_source": "typed",
        **fields,
    }
    agent = charged_agent("holding", **values)
    attach_row_urgency([agent], LIMIT)
    return agent


def test_a_queued_agent_names_its_level_in_place_of_the_limit() -> None:
    agent = _waiting()
    assert "w4 U2 (QUEUED" in _row(agent)
    assert queue_field(agent).splitlines() == [
        "#5 of 5 · 5m in queue",
        "waiting for 1 unit to free up (needs 4, 25 in use, own limit 28)",
        "own limit 28 = U2 · Active",
    ]


@pytest.mark.parametrize(
    ("clock", "label"),
    [("12:00", "Active"), ("18:00", "Inactive"), ("01:00", "Sleeping")],
)
def test_the_field_names_the_profile_of_the_moment(
    urgent: UrgentMachine, clock: str, label: str
) -> None:
    urgent.set_time(clock)
    assert queue_field(_waiting()).endswith(f" = U2 · {label}")


def test_the_default_level_shows_only_while_it_sets_the_limit() -> None:
    assert "U3" in _row(_waiting(3, 24))
    running = charged_agent("holding", capacity_charged=4.0, agent_role="worker")
    plain = _row(running)
    attach_row_urgency([running], LIMIT)
    assert _row(running) == plain
    assert running.urgency_view is None


def test_a_running_agent_shows_a_level_that_someone_typed() -> None:
    agent = _holding()
    assert " U2 " in _row(agent)
    assert queue_field(agent) == (
        "holds 4 of the machine's 32 units · own limit 28 = U2 · Active"
    )


def test_a_jobs_level_stays_off_the_row_of_a_running_agent() -> None:
    assert "U2" not in _row(_holding(urgency_source="job"))


def test_a_typed_limit_wins_and_stands_beside_the_level() -> None:
    agent = _holding(queue_capacity=10, queue_capacity_explicit=True)
    assert " U2 c10 " in _row(agent)
    assert member_list_budget(agent) == "U2 c10"
    assert queue_field(agent) == (
        "holds 4 of the machine's 32 units · own limit 10 · urgency U2"
    )


def test_a_planner_says_what_its_worker_turns_take() -> None:
    planner = _holding("planner")
    assert " U2 " in _row(planner)
    assert queue_field(planner).splitlines() == [
        "holds 1 of the machine's 32 units",
        "worker turns: U2",
    ]
    lined = _holding("planner", queue_roles=_WORKER_LINE)
    assert queue_field(lined).splitlines()[1] == (
        "worker turns: own limit 16* = 0.5x of the machine limit 32"
        " · priority 20 · urgency U2"
    )


def test_a_level_for_everyone_covers_the_planner_itself() -> None:
    planner = _holding("planner", urgency_level=0)
    assert queue_field(planner) == (
        "holds 1 of the machine's 32 units · own limit 48 = U0 · Active"
    )


def test_a_finished_agent_keeps_the_typed_level_without_a_number() -> None:
    agent = _holding(status="DONE", capacity_state=None, capacity_charged=None)
    assert agent.urgency_view is None
    assert queue_field(agent).endswith("urgency U2")


@pytest.mark.parametrize("urgency", [None, levels_with(default_level=99)])
def test_a_level_survives_a_config_that_cannot_explain_it(
    urgent: UrgentMachine, urgency: object
) -> None:
    urgent.write(urgency)
    agent = _waiting()
    assert "U2" in _row(agent)
    assert queue_field(agent).splitlines()[-1] == "own limit 28 = U2"


def test_an_agent_without_a_level_reads_no_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail() -> None:
        raise AssertionError("the configuration was read")

    monkeypatch.setattr("sase.ace.tui.models._row_urgency.display_urgency_state", _fail)
    plain = queue_waiter()
    attach_row_urgency([plain, charged_agent("holding")], LIMIT)
    assert plain.urgency_view is None
    assert "w4 c16 " in _row(plain)


def test_a_changed_level_or_profile_refreshes_the_cached_detail() -> None:
    agent = _holding()

    def signatures() -> tuple[object, object]:
        return queue_detail_signature(agent, None), _queue_field_signature(agent)

    first = signatures()
    agent.urgency_view = RowUrgency(2, "sleeping", True, 32.0)
    second = signatures()
    agent.urgency_level = 1
    third = signatures()
    for before, after in ((first, second), (second, third)):
        assert before[0] != after[0] and before[1] != after[1]


def test_a_clan_counts_levels_like_limits() -> None:
    members = [
        clan_member(
            name,
            agent_role="worker",
            urgency_level=level,
            urgency_source="typed",
            runner_effective_limit=32.0,
        )
        for name, level in (("a", 2), ("b", 2), ("c", 1))
    ]
    mixed = build_clan_detail_text(queue_clan(*members)).plain
    assert "U2 ×2" in mixed and "U1 ×1" in mixed
    uniform = queue_clan(*members[:2])
    assert "Queue: urgency U2 per member" in build_clan_detail_text(uniform).plain
    assert " U2 " in _row(uniform)


def test_a_dismissed_agent_keeps_its_level_but_not_the_lookup() -> None:
    agent = _holding()
    assert agent.urgency_view is not None
    saved = json.loads(json.dumps(agent.to_bundle_dict(), default=str))
    assert (saved["urgency_level"], saved["urgency_source"]) == (2, "typed")
    assert "urgency_view" not in saved


def test_every_loader_and_the_merge_carry_the_level(tmp_path: Path) -> None:
    directory = tmp_path / "projects/demo/artifacts/ace-run/20260725140000"
    directory.mkdir(parents=True)
    meta = {"name": "a", "urgency_level": 2, "urgency_source": "typed"}
    (directory / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (full,) = scan_agent_artifacts(tmp_path / "projects").records
    (compact,) = scan_agent_artifacts_list(tmp_path / "projects").records
    assert full.agent_meta is not None and compact.meta is not None

    rows = [make_agent() for _ in range(4)]
    enrich_agent_from_meta(rows[0], str(directory))
    enrich_agent_from_meta_wire(rows[1], full.agent_meta, None)
    enrich_agent_from_compact_meta(rows[2], compact.meta, None)
    _merge_agent_fields(rows[3], rows[0])
    assert [(row.urgency_level, row.urgency_source) for row in rows] == [
        (2, "typed")
    ] * 4


def test_another_machine_sends_its_level_and_limit() -> None:
    queued = fleet_summary(
        agent_id="queued",
        agent_name="apollo.queued",
        status="queued",
        queue_weight=4.0,
        queue_weight_explicit=True,
        queue_capacity=28,
        queue_capacity_explicit=True,
    )

    def sent(level: int, **said: bool) -> dict[str, object]:
        flags = {"typed": False, "sets_limit": False, "later_turns": False}
        return {"level": level, **flags, **said}

    queued["urgency"] = sent(2, sets_limit=True)
    running = fleet_summary(agent_id="run", agent_name="apollo.run")
    running["urgency"] = sent(1, typed=True)
    planning = fleet_summary(agent_id="plan", agent_name="apollo.plan")
    planning["urgency"] = sent(1, typed=True, later_turns=True)
    older = fleet_summary(agent_id="old", agent_name="apollo.old")
    response = fleet_host_response(
        alias="apollo", summaries=(queued, running, planning, older)
    )
    rows = {
        row.agent_name: row
        for row in project_fleet_agents(catalog_response=response).fleet_rows
    }
    # This machine's own levels must not explain another machine's.
    attach_row_urgency(rows.values(), LIMIT)

    assert "w4 U2 " in _row(rows["apollo.queued"])
    assert "own limit 28 = U2" in queue_field(rows["apollo.queued"])
    assert "Active" not in queue_field(rows["apollo.queued"])
    assert queue_field(rows["apollo.run"]).endswith("urgency U1")
    assert queue_field(rows["apollo.plan"]).endswith("worker turns: U1")
    assert "U" not in _row(rows["apollo.old"]).replace("RUNNING", "")
