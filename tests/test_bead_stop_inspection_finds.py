"""Looking for the agents behind a canceled bead.

Split from ``tests.test_bead_stop_inspection``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from sase.agent.bead_stop import (
    BeadAgentsReport,
    inspect_bead_agents,
    preview_bead_agents,
)
from sase.agent.launch_bead import LAUNCH_BEAD_CLOSE_EVENT_FIELD
from sase.bead.model import Status
from sase.core.agent_scan_facade import default_agent_artifact_index_path
from sase.core.paths import sase_projects_dir
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    age,
    finish,
    index_turns,
    live_process,  # noqa: F401 (registers the process fixture)
    update_meta,
    write_marker,
)
from tests._bead_stop_inspection_helpers import look, only

__all__ = [
    "keys",
    "test_a_bead_the_store_does_not_have_yet",
    "test_a_broken_marker_prevents_an_all_clear",
    "test_a_clan_that_works_for_two_beads_is_not_covered",
    "test_a_lost_index_cannot_vouch_for_an_older_clan",
    "test_a_new_turn_without_metadata_may_be_the_beads",
    "test_a_preview_does_nothing_with_the_setting_off",
    "test_a_preview_says_whom_a_cancel_would_stop",
    "test_a_reopened_bead_covers_nobody_and_a_new_cancel_has_its_own_event",
    "test_a_reused_name_does_not_make_a_turn_the_beads",
    "test_a_settled_member_speaks_for_its_own_clan_generation",
    "test_a_turn_from_before_launch_beads_is_found_by_its_assigned_bead",
    "test_a_turn_that_may_have_been_missed_prevents_an_all_clear",
    "test_abandoned_turns_of_other_beads_do_not_get_in_the_way",
    "test_an_epic_canceled_above_does_not_widen_the_question",
    "test_an_index_that_missed_a_turn_does_not_hide_it",
    "test_an_unreadable_bead_store_names_nobody_and_clears_nothing",
    "test_it_finds_the_beads_agents_and_everyone_below",
    "test_the_same_bead_id_in_another_project_is_another_bead",
    "test_the_setting_turned_off_looks_at_nothing",
    "test_the_store_the_caller_wrote_is_read_when_the_usual_one_lags",
    "test_unreadable_claims_prevent_an_all_clear",
    "test_who_is_left_alone_and_why",
]


def keys(report: BeadAgentsReport) -> set[str]:
    return {agent.key for agent in report.agents}


# --- Which turns it finds --------------------------------------------------------


@pytest.mark.parametrize("listing_seconds", [-1.0, 60.0])
def test_it_finds_the_beads_agents_and_everyone_below(
    world: CancelWorld,
    process: LiveProcess,
    monkeypatch: pytest.MonkeyPatch,
    listing_seconds: float,
) -> None:
    monkeypatch.setattr("sase.agent.bead_stop.scope._LISTING_SECONDS", listing_seconds)
    task, other = world.task(), world.task()
    epic, phase, _ = world.epic(task)
    swarm = [
        world.turn(task, hidden=hidden, **process(), **RUNNING)
        for hidden in (False, True, False)
    ]
    below = [world.turn(bead, **process(), **RUNNING) for bead in (epic, phase)]
    world.turn(other, **process(), **RUNNING)
    world.turn(**process(), **RUNNING)
    event = world.cancel(task)
    _late_epic, late_phase, _ = world.epic(task)
    late = world.turn(late_phase, **process(), **RUNNING)

    report = look(task)

    assert keys(report) == {*swarm, *below, late}
    assert report.still_running == report.agents
    assert report.remaining and not report.gaps
    first = report.agents[0]
    assert (first.key, first.name, first.project) == (swarm[0], "agent-0", PROJECT)
    assert (first.launch_bead_id, first.canceled_bead_id) == (task, task)
    assert (first.close_event_id, first.state) == (event, "working")
    [last] = [agent for agent in report.agents if agent.key == late]
    assert (last.launch_bead_id, last.canceled_bead_id) == (late_phase, task)


def test_a_turn_from_before_launch_beads_is_found_by_its_assigned_bead(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    turn = world.turn(bead_id=task, **process(), **RUNNING)
    index_turns()
    world.cancel(task)

    agent = only(look(task))

    assert (agent.key, agent.launch_bead_id) == (turn, task)


def test_a_settled_member_speaks_for_its_own_clan_generation(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    clan = {"agent_clan": "research", "agent_clan_generation": "g1"}
    witness = finish(world.turn(bead_id=task, **clan))
    member = world.turn(**clan, **process(), **RUNNING)
    world.turn(
        agent_clan="research", agent_clan_generation="g2", **process(), **RUNNING
    )
    age(witness, days=90)
    index_turns()
    world.cancel(task)

    report = look(task)

    assert [agent.key for agent in report.still_running] == [member]
    assert not report.gaps


def test_a_clan_that_works_for_two_beads_is_not_covered(
    world: CancelWorld, process: LiveProcess
) -> None:
    task, other = world.task(), world.task()
    clan = {"agent_clan": "mixed", "agent_clan_generation": "g1"}
    for bead_id in (task, other):
        age(finish(world.turn(bead_id=bead_id, **clan)), days=90)
    world.turn(**clan, **process(), **RUNNING)
    index_turns()
    world.cancel(task)

    assert not look(task).still_running


def test_the_same_bead_id_in_another_project_is_another_bead(
    world: CancelWorld, process: LiveProcess, tmp_path: Path
) -> None:
    task = world.task()
    copy = tmp_path / "copy"
    shutil.copytree(Path(world.store.beads_dir).parent, copy)
    beads_dirs = {
        PROJECT: Path(world.store.beads_dir),
        "other": copy / Path(world.store.beads_dir).name,
    }
    world.monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project", beads_dirs.get
    )
    here = world.turn(task, **process(), **RUNNING)
    there = (
        sase_projects_dir()
        / "other"
        / Path(here).relative_to(sase_projects_dir() / PROJECT)
    )
    shutil.copytree(here, there)
    world.cancel(task)

    assert keys(look(task)) == {here}
    elsewhere = inspect_bead_agents("other", [task])
    assert not elsewhere.agents and not elsewhere.remaining


def test_a_reused_name_does_not_make_a_turn_the_beads(
    world: CancelWorld, process: LiveProcess
) -> None:
    task, other = world.task(), world.task()
    old = finish(world.turn(task, name="worker"))
    world.turn(other, name="worker", **process(), **RUNNING)
    world.cancel(task)

    report = look(task)

    assert (only(report).key, only(report).outcome) == (old, "ended")
    assert not report.remaining


def test_an_epic_canceled_above_does_not_widen_the_question(
    world: CancelWorld, process: LiveProcess
) -> None:
    epic, first, second = world.epic()
    asked = world.turn(first, **process(), **RUNNING)
    world.turn(second, **process(), **RUNNING)
    world.cancel(epic)

    assert keys(look(first)) == {asked}


# --- When the index cannot be trusted ----------------------------------------------


@pytest.mark.parametrize("index", ["none", "empty", "stale", "broken"])
def test_an_index_that_missed_a_turn_does_not_hide_it(
    world: CancelWorld, process: LiveProcess, index: str
) -> None:
    task = world.task()
    if index == "empty":
        sase_projects_dir().mkdir(parents=True, exist_ok=True)
        index_turns()
    turn = world.turn(**process(), **RUNNING)
    if index == "stale":
        index_turns()
    elif index == "broken":
        default_agent_artifact_index_path().write_text("no database", encoding="utf-8")
    update_meta(turn, bead_id=task)
    world.cancel(task)

    report = look(task)

    assert only(report).key == turn
    assert report.remaining and not report.gaps


def test_a_turn_that_may_have_been_missed_prevents_an_all_clear(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    for _ in range(2):
        finish(world.turn(task))
    world.cancel(task)
    assert not look(task).remaining
    monkeypatch.setattr("sase.agent.bead_stop.discovery._MAX_TURN_READS", 1)

    report = look(task)

    assert report.gaps == ("only the newest 1 turns were read",)
    assert report.remaining and not report.still_running


def test_abandoned_turns_of_other_beads_do_not_get_in_the_way(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, other = world.task(), world.task()
    mine = world.turn(bead_id=task)
    for _ in range(3):
        # They never recorded their end, and name another bead or none.
        world.turn(bead_id=other)
        world.turn(agent_clan="other", agent_clan_generation="g1")
        world.turn()
    index_turns()
    world.cancel(task)
    monkeypatch.setattr("sase.agent.bead_stop.discovery._MAX_TURN_READS", 1)

    report = look(task)

    assert [agent.key for agent in report.agents] == [mine]
    assert not report.gaps


def test_a_preview_says_whom_a_cancel_would_stop(
    world: CancelWorld, process: LiveProcess
) -> None:
    epic, first, second = world.epic()
    unrelated = world.task()
    working = world.turn(first, **process(), **RUNNING)
    ending = world.turn(
        second, **process(), **{**RUNNING, "lifecycle_phase": "finalizing"}
    )
    world.turn(unrelated, **process(), **RUNNING)
    assert not look(epic).agents

    preview = preview_bead_agents(PROJECT, [epic])

    assert [agent.key for agent in preview.still_running] == [working]
    assert [agent.key for agent in preview.left_to_finish] == [ending]
    # Nothing was canceled by asking.
    assert not look(epic).agents
    assert world.store.show(epic).status is not Status.CLOSED
    world.cancel(epic)
    assert look(epic).agents and {
        (agent.key, agent.outcome) for agent in look(epic).agents
    } == {(agent.key, agent.outcome) for agent in preview.agents}


def test_a_preview_does_nothing_with_the_setting_off(world: CancelWorld) -> None:
    world.stops_agents(False)
    assert preview_bead_agents(PROJECT, [world.task()]).disabled


def test_a_lost_index_cannot_vouch_for_an_older_clan(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    world.turn(
        agent_clan="research", agent_clan_generation="g1", **process(), **RUNNING
    )
    world.cancel(task)

    report = look(task)

    assert report.remaining and not report.agents
    assert "older clan" in report.gaps[0]


def test_a_new_turn_without_metadata_may_be_the_beads(world: CancelWorld) -> None:
    task = world.task()
    booting = Path(world.turn())
    (booting / "agent_meta.json").unlink()
    world.cancel(task)

    assert look(task).gaps == ("a new turn has not said yet which bead it works for",)
    hour_ago = booting.stat().st_mtime - 3600
    os.utime(booting, (hour_ago, hour_ago))
    assert not look(task).remaining


# --- When something cannot be read ---------------------------------------------------


def test_an_unreadable_bead_store_names_nobody_and_clears_nothing(
    world: CancelWorld, process: LiveProcess, tmp_path: Path
) -> None:
    task = world.task()
    world.turn(task, **process(), **RUNNING)
    world.cancel(task)
    world.lose_store(tmp_path)

    report = look(task)

    assert report.remaining and report.gaps and not report.agents


def test_a_bead_the_store_does_not_have_yet(world: CancelWorld) -> None:
    report = look("store-nope")
    assert report.gaps == ("store-nope is not in the bead store",)
    assert report.remaining


def test_the_store_the_caller_wrote_is_read_when_the_usual_one_lags(
    world: CancelWorld, process: LiveProcess, tmp_path: Path
) -> None:
    task = world.task()
    lagging = tmp_path / "lagging"
    shutil.copytree(Path(world.store.beads_dir).parent, lagging)
    world._route(lagging / Path(world.store.beads_dir).name)
    turn = world.turn(task, **process(), **RUNNING)
    world.cancel(task)

    assert not look(task).agents
    assert keys(look(task, beads_dir=Path(world.store.beads_dir))) == {turn}


@pytest.mark.parametrize("name", ["agent_meta.json", "done.json", "waiting.json"])
def test_a_broken_marker_prevents_an_all_clear(world: CancelWorld, name: str) -> None:
    task = world.task()
    turn = world.turn(task)
    index_turns()
    (Path(turn) / name).write_text("{", encoding="utf-8")
    world.cancel(task)

    report = look(task)

    assert not report.agents and report.remaining
    assert name in report.gaps[0]


def test_unreadable_claims_prevent_an_all_clear(world: CancelWorld) -> None:
    task = world.task()
    finish(world.turn(task))
    world.cancel(task)
    (sase_projects_dir() / PROJECT / f"{PROJECT}.sase").mkdir()

    report = look(task)

    assert report.gaps and report.remaining


# --- When there is nothing to stop ---------------------------------------------------


def test_the_setting_turned_off_looks_at_nothing(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    world.turn(task)
    world.cancel(task)
    world.stops_agents(False)
    monkeypatch.setattr(
        "sase.agent.bead_stop.inspection.find_targets", lambda *_a, **_k: pytest.fail()
    )

    report = look(task)

    assert report.disabled and not report.agents
    assert report.remaining


def test_a_reopened_bead_covers_nobody_and_a_new_cancel_has_its_own_event(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    world.turn(task, **process(), **RUNNING)
    first = world.cancel(task)
    world.store.open(task)

    assert look(task) == BeadAgentsReport(PROJECT, (task,))
    second = world.cancel(task)
    assert only(look(task)).close_event_id == second != first


def test_who_is_left_alone_and_why(world: CancelWorld, process: LiveProcess) -> None:
    kept, agents, relaunched, hijacked = (world.task() for _ in range(4))
    for bead_id in (kept, agents):
        world.turn(bead_id, **process(), **RUNNING)
    world.cancel(kept, keep_agents=True)
    world.cancel(agents, origin="agent")
    known = {LAUNCH_BEAD_CLOSE_EVENT_FIELD: world.cancel(relaunched)}
    world.turn(relaunched, **known, **process(), **RUNNING)
    taken = world.turn(hijacked, **process(), **RUNNING)
    write_marker(taken, ".sase_user_kill_pending", {"mode": "hijack"})
    world.cancel(hijacked)

    report = look(kept, agents, relaunched, hijacked)

    assert [agent.reason for agent in report.left_alone] == [
        "the bead was canceled with its agents kept",
        "no person canceled the bead",
        "it was launched after the cancel",
        "a person took it over",
    ]
    assert report.left_alone == report.agents
    assert not report.remaining
