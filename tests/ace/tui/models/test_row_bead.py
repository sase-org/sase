"""Which bead a note reaches from each kind of Agents-tab row."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sase.ace.tui.models._agent_loader_normalization import normalize_loaded_agents
from sase.ace.tui.models._agent_tree_clan import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_bead import _BEAD_DISPLAY_CACHE, _bead_display_cache_key
from sase.ace.tui.models.row_bead import NoRowBead, RowBead, bead_for_row

_PROJECT = "gh_owner__alpha"


@pytest.fixture(autouse=True)
def _no_confirmed_beads() -> Iterator[None]:
    _BEAD_DISPLAY_CACHE.clear()
    yield
    _BEAD_DISPLAY_CACHE.clear()


def _row(name: str, suffix: int, **fields: object) -> Agent:
    return Agent(
        **{
            "agent_type": AgentType.RUNNING,
            "cl_name": _PROJECT,
            "project_file": f"/projects/{_PROJECT}/{_PROJECT}.sase",
            "status": "DONE",
            "start_time": None,
            "agent_name": name,
            "raw_suffix": f"202612231200{suffix:02}",
            **fields,
        }  # type: ignore[arg-type]
    )


def _member(clan: str, name: str, suffix: int, **fields: object) -> Agent:
    return _row(
        f"{clan}.{name}", suffix, agent_clan=clan, agent_clan_generation="g", **fields
    )


def _session(
    name: str, *, bead_on: str = "", **clan: object
) -> tuple[Agent, Agent, Agent]:
    """Return the container, a later agent turn, and the monitor it started."""
    beads = {turn: {"bead_id": "alpha-1"} if turn == bead_on else {} for turn in "0m"}
    root = _row(
        name,
        0,
        agent_type=AgentType.WORKFLOW,
        agent_session=name,
        agent_session_role="root",
        plan_chain_root=True,
        role_suffix="--plan",
        **clan,
    )
    turn = _row(
        f"{name}--0",
        1,
        agent_session=name,
        agent_session_role="code",
        role_suffix="--0",
        parent_timestamp=root.raw_suffix,
        **beads["0"],
    )
    monitor = _row(
        f"{name}--mon",
        2,
        agent_session=name,
        agent_session_role="monitor",
        role_suffix="--mon",
        monitor_id="m1",
        monitor_state="running",
        parent_timestamp=turn.raw_suffix,
        **beads["m"],
    )
    return root, turn, monitor


def _loaded(*rows: Agent) -> list[Agent]:
    """Link the rows the way the loader does."""
    steps = [row for row in rows if row.parent_workflow]
    agents = [row for row in rows if not row.parent_workflow]
    return project_clan_tree(
        normalize_loaded_agents(agents, steps, is_process_running=lambda _pid: True)
    )


def _clan(rows: list[Agent]) -> Agent:
    return next(row for row in rows if row.is_clan_container)


def _bead(row: Agent | None, rows: list[Agent]) -> str:
    """Return the bead's ID, or the reason there is none."""
    found = bead_for_row(row, rows)
    if isinstance(found, NoRowBead):
        assert _PROJECT not in found.reason
        return found.reason
    assert found.project == _PROJECT
    return found.bead_id


def _confirm(row: Agent, display: str | None) -> None:
    key = _bead_display_cache_key(row)
    assert key is not None
    _BEAD_DISPLAY_CACHE.set(key, display)


def test_an_agent_uses_its_own_bead_and_its_phase_first() -> None:
    task = _row("worker", 0, bead_id="alpha-1")
    phase = _row("phase", 1, bead_id="alpha-1", phase_bead_id="alpha-1.2")
    rows = _loaded(task, phase)

    assert _bead(task, rows) == "alpha-1"
    assert _bead(phase, rows) == "alpha-1.2"


@pytest.mark.parametrize("selected", [0, 1, 2], ids=["session", "turn", "monitor"])
@pytest.mark.parametrize("bead_on", ["0", "m"])
def test_every_turn_of_a_session_shares_the_bead_one_turn_records(
    selected: int, bead_on: str
) -> None:
    turns = _session("worker", bead_on=bead_on)
    rows = _loaded(*turns)

    assert _bead(turns[selected], rows) == "alpha-1"


def test_a_workflow_step_uses_its_parent_row() -> None:
    workflow = _row("flow", 0, agent_type=AgentType.WORKFLOW, bead_id="alpha-1")
    step = _row(
        "",
        1,
        agent_type=AgentType.WORKFLOW,
        parent_workflow="flow",
        parent_timestamp=workflow.raw_suffix,
        step_type="python",
        step_name="collect",
    )
    rows = _loaded(workflow, step)

    assert _bead(step, rows) == "alpha-1"
    workflow.bead_id = None
    assert _bead(step, rows) == "This row follows no bead."


def test_a_planner_does_not_follow_the_epic_it_launched() -> None:
    planner = _row("planner", 0, epic_bead_id="alpha-9", bead_id="alpha-1")
    alone = _row("drafter", 1, epic_bead_id="alpha-9")
    rows = _loaded(planner, alone)

    assert _bead(planner, rows) == "alpha-1"
    assert _bead(alone, rows) == "drafter follows no bead."


def test_a_research_swarm_shares_the_bead_its_planner_records() -> None:
    clan = "research.alpha-1"
    planner = _member(clan, "plan", 0, bead_id="alpha-1", epic_bead_id="alpha-1.1")
    reader = _member(clan, "cdx", 1)
    rows = _loaded(planner, reader)

    assert _bead(_clan(rows), rows) == "alpha-1"
    assert _bead(planner, rows) == "alpha-1"
    assert _bead(reader, rows) == (
        "research.alpha-1.cdx follows no bead. "
        "Select its clan to add a note to alpha-1."
    )


def test_a_turn_in_a_clan_names_the_clan_too() -> None:
    clan = "research"
    turns = _session(f"{clan}.cdx", agent_clan=clan, agent_clan_generation="g")
    rows = _loaded(*turns, _member(clan, "plan", 5, bead_id="alpha-1"))

    assert _bead(turns[2], rows).endswith(
        "--mon follows no bead. Select its clan to add a note to alpha-1."
    )


def test_an_epic_clan_with_one_loaded_phase_uses_the_epic() -> None:
    phase = _member(
        "alpha-1", "2", 0, phase_bead_id="alpha-1.2", epic_bead_id="alpha-1"
    )
    rows = _loaded(phase)
    assert _bead(_clan(rows), rows) == "alpha-1"
    assert _bead(phase, rows) == "alpha-1.2"

    land = _member("alpha-1", "land", 1, bead_id="alpha-1")
    rows = _loaded(phase, land)
    assert _bead(_clan(rows), rows) == "alpha-1"


def test_a_clan_without_one_bead_says_why() -> None:
    rows = _loaded(
        _member("crew", "a", 0, bead_id="alpha-1"),
        _member("crew", "b", 1, bead_id="alpha-2"),
    )
    assert _bead(_clan(rows), rows) == (
        "The agents of crew follow different beads. Select one agent."
    )

    rows = _loaded(_member("crew", "a", 0))
    assert _bead(_clan(rows), rows) == "crew follows no bead."


def test_an_old_row_uses_the_bead_in_its_name_once_that_bead_is_known() -> None:
    old, land = _row("alpha-1.2", 0), _row("alpha-1.land", 1)
    rows = _loaded(old, land)
    assert _bead(old, rows) == "alpha-1.2 follows no bead."

    _confirm(old, None)
    assert _bead(old, rows) == "alpha-1.2 follows no bead."

    _confirm(old, "alpha-1.2 - Title")
    _confirm(land, "alpha-1 - Title")
    assert _bead(old, rows) == "alpha-1.2"
    assert _bead(land, rows) == "alpha-1"


def test_a_remote_row_names_its_machine_and_the_command_to_run_there() -> None:
    known = _row("alpha-1.2", 0, bead_id="alpha-1.2", fleet_origin_alias="apollo")
    unknown = _row("worker", 1, fleet_origin_alias="apollo")
    rows = _loaded(known, unknown)

    assert _bead(known, rows) == (
        "alpha-1.2 is on apollo. "
        'To add a note, run `sase bead note alpha-1.2 "<note>"` there.'
    )
    assert '`sase bead note <bead> "<note>"`' in _bead(unknown, rows)


def test_a_clan_uses_only_its_agents_on_this_machine() -> None:
    def away(name: str, suffix: int, machine: str) -> Agent:
        return _member(
            "crew", name, suffix, bead_id="alpha-1", fleet_origin_alias=machine
        )

    rows = _loaded(away("a", 0, "apollo"), _member("crew", "b", 1, bead_id="alpha-2"))
    assert _bead(_clan(rows), rows) == "alpha-2"

    rows = _loaded(away("a", 0, "apollo"))
    assert _bead(_clan(rows), rows).startswith("crew is on apollo.")
    rows = _loaded(away("a", 0, "apollo"), away("b", 1, "mac"))
    assert _bead(_clan(rows), rows).startswith("crew is on other machines.")


def test_nothing_selected_asks_for_an_agent() -> None:
    assert _bead(None, []) == "Select an agent first."
    assert bead_for_row(_row("worker", 0, bead_id="alpha-1"), []) == RowBead(
        _PROJECT, "alpha-1"
    )
