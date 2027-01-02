"""Which bead a note reaches, and a card shows, from each kind of Agents-tab row."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import permutations

import pytest

from sase.ace.tui.models._agent_loader_normalization import normalize_loaded_agents
from sase.ace.tui.models._agent_tree_clan import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_bead import _BEAD_DISPLAY_CACHE, _bead_display_cache_key
from sase.ace.tui.models.row_bead import (
    BeadToView,
    NoRowBead,
    RowBead,
    bead_for_row,
    bead_to_view,
)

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


def _every_order(*rows: Agent) -> Iterator[list[Agent]]:
    """Load the rows in every input order: the answer must never depend on it."""
    for order in permutations(rows):
        yield _loaded(*order)


def _stranger(suffix: int, **fields: object) -> Agent:
    """Return another project's agent, started in the same second as ours."""
    return _row(
        "stranger",
        suffix,
        **{
            "project_file": "/projects/beta/beta.sase",
            "agent_session": "stranger",
            **fields,
        },
    )


def _clan(rows: list[Agent]) -> Agent:
    return next(row for row in rows if row.is_clan_container)


def _bead(row: Agent | None, rows: list[Agent]) -> str:
    """Return the bead a note reaches, or the reason there is none.

    Every test here also proves that the card then shows that same bead.
    """
    found = bead_for_row(row, rows)
    shown = bead_to_view(row, rows)
    if isinstance(found, RowBead):
        assert isinstance(shown, BeadToView) and shown.bead == found
        assert shown.why.endswith(" works on this bead")
    elif isinstance(shown, NoRowBead):
        assert " note" not in shown.reason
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


@pytest.mark.parametrize("selected", [0, 1, 2], ids=["session", "turn", "monitor"])
@pytest.mark.parametrize("bead_on", ["0", "m"])
@pytest.mark.parametrize("second", [0, 1], ids=["as_session", "as_turn"])
def test_an_agent_of_another_project_never_lends_its_bead(
    selected: int, bead_on: str, second: int
) -> None:
    turns = _session("worker", bead_on=bead_on)
    other = _stranger(second, bead_id="beta-42")

    for rows in _every_order(*turns, other):
        assert _bead(turns[selected], rows) == "alpha-1"
        assert bead_for_row(other, rows) == RowBead("beta", "beta-42")


@pytest.mark.parametrize("bead_on", ["0", "m"])
def test_an_agent_without_a_bead_takes_none_from_a_foreign_child(bead_on: str) -> None:
    turns = _session("worker", bead_on=bead_on)
    other = _stranger(1)
    adopted = False

    for rows in _every_order(*turns, other):
        adopted |= any(child is turns[2] for child in other.runtime_children)
        assert _bead(other, rows) == "stranger follows no bead."
    # The loader does link them in some orders, so the links prove nothing.
    assert adopted


def test_an_agent_of_another_session_in_the_same_project_lends_no_bead() -> None:
    turns = _session("worker", bead_on="0")
    other = _row("neighbor", 1, agent_session="neighbor", bead_id="alpha-9")

    for rows in _every_order(*turns, other):
        assert _bead(turns[2], rows) == "alpha-1"
        assert _bead(other, rows) == "alpha-9"

    idle = _session("worker")
    for rows in _every_order(*idle, other):
        assert _bead(idle[2], rows) == "worker--mon follows no bead."


def test_a_clan_takes_no_bead_from_a_foreign_child_of_its_member() -> None:
    turns = _session("worker", bead_on="m")
    reader = _member("crew", "a", 1, project_file="/projects/beta/beta.sase")
    planner = _member("crew", "b", 5, bead_id="alpha-2")

    for rows in _every_order(*turns, reader):
        assert _bead(_clan(rows), rows) == "crew follows no bead."
    for rows in _every_order(*turns, reader, planner):
        assert _bead(_clan(rows), rows) == "alpha-2"
        assert _bead(turns[0], rows) == "alpha-1"


def test_a_clan_finds_the_bead_of_a_turn_that_a_stranger_adopted() -> None:
    clan = "crew"
    turns = _session(
        f"{clan}.a", bead_on="m", agent_clan=clan, agent_clan_generation="g"
    )

    for rows in _every_order(*turns, _stranger(1, bead_id="beta-42")):
        assert _bead(_clan(rows), rows) == "alpha-1"


def test_a_turn_without_its_parent_uses_only_a_bead_of_its_own() -> None:
    lost = "worker--mon belongs to an agent that is not loaded, so its bead is unknown."
    _root, _turn, monitor = _session("worker")
    foreign = _stranger(1, bead_id="beta-42")
    neighbor = _row("neighbor", 1, agent_session="neighbor", bead_id="alpha-9")

    assert _bead(monitor, [monitor]) == lost
    for rows in _every_order(monitor, foreign, neighbor):
        assert _bead(monitor, [monitor, *rows]) == lost

    monitor.bead_id = "alpha-1"
    assert _bead(monitor, [monitor, foreign]) == "alpha-1"


def test_a_turn_with_two_possible_parents_is_refused() -> None:
    _root, turn, monitor = _session("worker", bead_on="0")
    twin = _row(
        "worker--0", 1, cl_name="twin", agent_session="worker", bead_id="alpha-9"
    )

    for rows in permutations([turn, twin, monitor]):
        assert _bead(monitor, list(rows)) == (
            "worker--mon could belong to more than one agent. Select the agent itself."
        )
        assert _bead(twin, list(rows)) == "alpha-9"


def test_turns_that_record_different_beads_are_not_chosen_between() -> None:
    root, turn, monitor = _session("worker", bead_on="0")
    later = _row(
        "worker--1",
        3,
        agent_session="worker",
        agent_session_role="code",
        role_suffix="--1",
        parent_timestamp=root.raw_suffix,
        bead_id="alpha-2",
    )

    for rows in _every_order(root, turn, monitor, later):
        assert _bead(root, rows) == (
            "The turns of worker follow different beads. Select one turn."
        )
        # A monitor works for the turn that started it.
        assert _bead(monitor, rows) == "alpha-1"
        assert _bead(later, rows) == "alpha-2"


def test_two_sessions_that_reuse_a_name_stay_apart() -> None:
    old = _session("worker", bead_on="0")
    new = _row(
        "worker", 9, agent_session="worker", agent_session_role="root", bead_id=None
    )

    for order in permutations([*old, new]):
        assert _bead(new, list(order)) == "worker follows no bead."
        assert _bead(old[2], list(order)) == "alpha-1"


def _step(workflow: str, suffix: int, **fields: object) -> Agent:
    """Return a workflow step; like the loader's, it shares its workflow's suffix."""
    return _row(
        "",
        suffix,
        **{
            "agent_type": AgentType.WORKFLOW,
            "cl_name": "collect",
            "workflow": workflow,
            "parent_workflow": workflow,
            "parent_timestamp": f"202612231200{suffix:02}",
            "step_type": "python",
            "step_name": "collect",
            **fields,
        },
    )


def test_a_workflow_step_uses_its_own_workflow() -> None:
    kind = AgentType.WORKFLOW
    flow = _row("ours", 0, agent_type=kind, workflow="flow", bead_id="alpha-1")
    step = _step("flow", 0)
    others = [
        _stranger(0, agent_type=kind, workflow="flow", bead_id="beta-42"),
        _row("neighbor", 0, workflow="other", bead_id="alpha-9"),
    ]

    for order in permutations([flow, step, *others]):
        assert _bead(step, list(order)) == "alpha-1"
    for order in permutations([step, *others]):
        assert _bead(step, list(order)) == (
            "This row belongs to an agent that is not loaded, so its bead is unknown."
        )


@pytest.mark.parametrize("bead_on", ["container", "planner"])
def test_a_container_and_its_first_turn_can_share_a_suffix(bead_on: str) -> None:
    root, _turn, monitor = _session("worker")
    planner = _step(
        "flow",
        0,
        step_type="agent",
        agent_name="worker--plan",
        agent_session="worker",
        agent_session_role="plan",
        role_suffix="--plan",
    )
    root.workflow = "flow"
    monitor.parent_timestamp = root.raw_suffix
    (root if bead_on == "container" else planner).bead_id = "alpha-1"

    for rows in _every_order(root, planner, monitor, _stranger(0, bead_id="beta-42")):
        assert [_bead(row, rows) for row in (root, planner, monitor)] == ["alpha-1"] * 3


def test_a_link_counts_only_with_the_same_proof_as_a_listed_row() -> None:
    root, _turn, monitor = _session("worker")
    root.workflow = "flow"
    monitor.parent_timestamp = root.raw_suffix
    foreign = {"project_file": "/projects/beta/beta.sase", "bead_id": "beta-42"}
    root.runtime_children = [_step("flow", 0, **foreign)]
    assert _bead(monitor, [root, monitor]) == "worker--mon follows no bead."

    root.runtime_children.append(_step("flow", 0, bead_id="alpha-1"))
    assert _bead(monitor, [root, monitor]) == "alpha-1"


def test_agents_that_ran_side_by_side_do_not_share_a_bead() -> None:
    root = _row("crew", 0, agent_session="crew", agent_session_role="root")
    member = _row(
        "crew--a",
        1,
        agent_session="crew",
        agent_session_parallel=True,
        parent_timestamp=root.raw_suffix,
        bead_id="alpha-1",
    )

    assert _bead(root, [root, member]) == "crew follows no bead."
    assert _bead(member, [root, member]) == "alpha-1"


def test_rows_that_name_each_other_as_parent_still_answer() -> None:
    first = _row("worker--0", 0, agent_session="worker")
    second = _row("worker--1", 1, agent_session="worker", bead_id="alpha-1")
    first.parent_timestamp, second.parent_timestamp = (
        second.raw_suffix,
        first.raw_suffix,
    )

    assert _bead(first, [first, second]) == "alpha-1"
    second.bead_id = None
    assert _bead(first, [first, second]) == "worker--0 follows no bead."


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


def _view(row: Agent | None, rows: list[Agent]) -> tuple[str, str] | str:
    """Return the ID of the bead to show and why, or the reason there is none."""
    found = bead_to_view(row, rows)
    if isinstance(found, NoRowBead):
        assert _PROJECT not in found.reason and " note" not in found.reason
        return found.reason
    assert found.bead.project == _PROJECT
    return found.bead.bead_id, found.why


def test_a_swarm_member_shows_the_bead_of_its_clan() -> None:
    clan = "research"
    planner = _member(clan, "plan", 5, bead_id="alpha-1")
    turns = _session(f"{clan}.cdx", agent_clan=clan, agent_clan_generation="g")
    rows = _loaded(planner, *turns)

    for turn in turns:
        assert isinstance(bead_for_row(turn, rows), NoRowBead)
        assert _view(turn, rows) == (
            "alpha-1",
            f"{turn.agent_name} is in clan research, which works on this bead",
        )
    assert _view(_clan(rows), rows) == ("alpha-1", "research works on this bead")


def test_the_bead_an_agent_was_launched_for_comes_before_its_clans() -> None:
    clan = "research"
    planner = _member(clan, "plan", 5, bead_id="alpha-1")
    root, turn, monitor = _session(
        f"{clan}.cdx", agent_clan=clan, agent_clan_generation="g"
    )
    root.launch_bead_id, turn.launch_bead_id = "alpha-7", "alpha-8"
    rows = _loaded(planner, root, turn, monitor)

    assert _view(root, rows) == (
        "alpha-7",
        "research.cdx was launched for this bead",
    )
    # The turn that started the monitor is closer to it than the session is.
    assert _view(monitor, rows) == (
        "alpha-8",
        "research.cdx--mon was launched for this bead",
    )
    turn.launch_bead_id = None
    assert _view(monitor, rows)[0] == "alpha-7"


def test_a_row_without_its_parent_still_shows_what_it_records_itself() -> None:
    _root, _turn, monitor = _session("crew.a")
    lost = "crew.a--mon belongs to an agent that is not loaded, so its bead is unknown."
    planner = _member("crew", "plan", 5, bead_id="alpha-1")
    assert _view(monitor, _loaded(monitor, planner)) == lost

    monitor.agent_clan, monitor.agent_clan_generation = "crew", "g"
    rows = _loaded(monitor, planner)
    assert _view(monitor, rows)[0] == "alpha-1"

    monitor.launch_bead_id = "alpha-7"
    assert _view(monitor, rows)[0] == "alpha-7"


def test_an_unclear_bead_is_never_replaced_by_a_guess() -> None:
    root, turn, monitor = _session(
        "crew.a", bead_on="0", agent_clan="crew", agent_clan_generation="g"
    )
    monitor.bead_id = "alpha-2"
    root.launch_bead_id = "alpha-7"
    rows = _loaded(root, turn, monitor, _member("crew", "b", 5, bead_id="alpha-3"))

    assert _view(root, rows) == (
        "The turns of crew.a follow different beads. Select one turn."
    )
    clan = _clan(rows)
    clan.launch_bead_id = "alpha-7"
    assert _view(clan, rows) == (
        "The agents of crew follow different beads. Select one agent."
    )
    reader = _member("crew", "c", 6)
    rows = _loaded(root, turn, monitor, reader)
    assert _view(reader, rows) == "crew.c follows no bead."


def test_an_epic_that_a_planner_launched_is_not_its_bead() -> None:
    planner = _row("drafter", 0, epic_bead_id="alpha-9")
    assert _view(planner, _loaded(planner)) == "drafter follows no bead."


def test_a_remote_row_names_the_command_that_shows_its_bead_there() -> None:
    known = _row("alpha-1.2", 0, bead_id="alpha-1.2", fleet_origin_alias="apollo")
    unknown = _row("worker", 1, launch_bead_id="alpha-7", fleet_origin_alias="apollo")
    rows = _loaded(known, unknown)

    assert _view(known, rows) == (
        "alpha-1.2 is on apollo. Run `sase bead show alpha-1.2` there."
    )
    assert _view(unknown, rows) == (
        "worker is on apollo. Run `sase bead show <bead>` there."
    )


def test_a_launch_bead_of_another_project_never_mixes_in() -> None:
    turns = _session("worker")
    other = _stranger(1, launch_bead_id="beta-42")

    for rows in _every_order(*turns, other):
        assert _view(turns[2], rows) == "worker--mon follows no bead."
        shown = bead_to_view(other, rows)
        assert isinstance(shown, BeadToView)
        assert shown.bead == RowBead("beta", "beta-42")
