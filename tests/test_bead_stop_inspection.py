"""Looking for the agents behind a canceled bead, and saying what is left."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import (
    BeadAgent,
    BeadAgentsReport,
    inspect_bead_agents,
    preview_bead_agents,
)
from sase.agent.bead_stop.report import ElsewhereAgent, LandedCommit
from sase.agent.launch_bead import LAUNCH_BEAD_CLOSE_EVENT_FIELD
from sase.bead.model import Status
from sase.bead.project import BeadProject
from sase.core.agent_scan_facade import default_agent_artifact_index_path
from sase.core.paths import sase_projects_dir
from sase.procs import read_procs
from sase.turns.workspace_retention_pending import write_pending_retention_identity
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    age,
    claim,
    finish,
    gate_turn,
    index_turns,
    live_process,  # noqa: F401 (registers the process fixture)
    monitor_turn,
    update_meta,
    write_marker,
)


def look(*bead_ids: str, **options: Any) -> BeadAgentsReport:
    return inspect_bead_agents(PROJECT, bead_ids, **options)


def only(report: BeadAgentsReport) -> BeadAgent:
    [agent] = report.agents
    return agent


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


# --- Where each turn stands ------------------------------------------------------------


@pytest.mark.parametrize(
    "meta, waiting, state",
    [
        (RUNNING, None, "working"),
        ({"lifecycle_phase": "booting"}, None, "starting"),
        ({"lifecycle_phase": "waiting"}, {"waiting_for": ["x"]}, "waiting"),
        ({}, {"slot_requested_at": "2026-12-23T12:00:00Z"}, "queued"),
    ],
)
def test_a_live_turn_has_to_stop(
    world: CancelWorld,
    process: LiveProcess,
    meta: dict[str, Any],
    waiting: dict[str, Any] | None,
    state: str,
) -> None:
    task = world.task()
    turn = world.turn(task, **process(), **meta)
    if waiting is not None:
        write_marker(turn, "waiting.json", waiting)
    world.cancel(task)

    agent = only(look(task))

    assert (agent.state, agent.outcome, agent.remaining) == (state, "running", True)


def test_a_wait_without_a_process_still_has_to_be_withdrawn(world: CancelWorld) -> None:
    task = world.task()
    write_marker(world.turn(task), "waiting.json", {"waiting_for": ["x"]})
    world.cancel(task)
    assert only(look(task)).outcome == "running"


@pytest.mark.parametrize(
    "phase",
    [
        {"lifecycle_phase": "provider_done"},
        {"finalizer_status": {"phase": "executing"}},
    ],
)
def test_a_finishing_turn_may_finish(
    world: CancelWorld, process: LiveProcess, phase: dict[str, Any]
) -> None:
    task = world.task()
    world.turn(task, **process(), **{**RUNNING, **phase})
    world.cancel(task)

    report = look(task)

    assert report.left_to_finish == report.agents
    assert only(report).state == "finishing" and report.remaining


def test_a_gate_stops_until_somebody_answers_it(
    world: CancelWorld, tmp_path: Path
) -> None:
    task = world.task()
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    gate = gate_turn(world, task, "pending", gate_bundle_path=str(bundle))
    world.cancel(task)
    assert (only(look(task)).state, only(look(task)).outcome) == ("gate", "running")

    (bundle / "decision_receipt.json").write_text("{}", encoding="utf-8")
    report = look(task)
    assert only(report).outcome == "finishing" and report.remaining

    update_meta(gate, gate_state="answered")
    assert not look(task).remaining


def test_a_gate_is_not_the_process_that_decides_it(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    decider = process()
    creator = world.turn(task, **decider, **RUNNING)
    gate_turn(world, task, "answered", **decider)
    world.cancel(task)

    running, gate = look(task).agents

    assert (running.key, running.outcome) == (creator, "running")
    assert (gate.outcome, gate.survivor_pids, gate.remaining) == ("ended", (), False)


def test_a_monitor_stops_but_an_epic_launch_finishes(
    world: CancelWorld, process: LiveProcess
) -> None:
    checks, launches = world.task(), world.task()
    monitor_turn(world, checks, "running", **process())
    monitor_turn(
        world,
        launches,
        "running",
        monitor_execution_argv=["sase", "bead", "work", "plan.md"],
        **process(),
    )
    world.cancel(checks)
    world.cancel(launches)

    check, launch = look(checks, launches).agents

    assert (check.state, check.outcome) == ("monitor", "running")
    assert (launch.state, launch.outcome) == ("epic_launch", "finishing")


def test_only_the_last_turn_of_a_shared_process_occupies_it(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    runner = process()
    first = world.turn(task, **runner, **{**RUNNING, "lifecycle_phase": "handoff"})
    last = world.turn(task, **runner, **RUNNING)
    claim(first, 3, runner["pid"])
    world.cancel(task)

    before, after = look(task).agents

    assert (before.key, before.outcome, before.remaining) == (first, "ended", False)
    assert before.reason == "a later turn carries it on"
    assert (after.key, after.outcome) == (last, "running")


def test_how_a_turn_that_is_over_ended(world: CancelWorld) -> None:
    task = world.task()
    crashed = world.turn(task, pid=2**22 + 1, **RUNNING)
    done = finish(world.turn(task))
    refused = finish(
        world.turn(task),
        "stopped",
        stop_reason=f"bead {task} was canceled, so nothing new starts for it",
    )
    world.cancel(task)

    report = look(task)

    assert [(agent.key, agent.outcome, agent.reason) for agent in report.agents] == [
        (crashed, "ended", "its process is gone"),
        (done, "ended", None),
        (refused, "stopped", f"bead {task} was canceled, so nothing new starts for it"),
    ]
    assert not report.remaining


def test_a_workspace_kept_on_purpose_is_not_unfinished_work(
    world: CancelWorld,
) -> None:
    """A settlement that looked at it again and died leaves a pending fact."""
    task = world.task()
    turn = finish(world.turn(task))
    claim(turn, 2, 12, pinned=True)
    owner = {
        "workspace_num": 2,
        "workflow": "ace(run)",
        "cl_name": PROJECT,
        "artifacts_timestamp": Path(turn).name,
        "pid": 12,
    }
    write_marker(
        turn,
        "diagnostics/workspace_retention.json",
        {"kind": "terminal_workspace_retention", "disposition": "retain", **owner},
    )
    write_pending_retention_identity(turn, reason="monitor_settlement", **owner)
    world.cancel(task)
    report = inspect_bead_agents(PROJECT, [task])
    [agent] = report.agents
    assert (agent.state, agent.retained_workspace) == ("ended", 2)
    assert not report.remaining


def test_an_ended_turn_with_something_left_to_clean_up(
    world: CancelWorld, process: LiveProcess
) -> None:
    holds, interrupted, kept, survives = (world.task() for _ in range(4))
    turns = {bead: finish(world.turn(bead)) for bead in (holds, interrupted, kept)}
    claim(turns[holds], 1, 11)
    claim(turns[interrupted], 2, 12, pinned=True)
    claim(turns[kept], 3, 13, pinned=True)
    write_pending_retention_identity(
        turns[interrupted],
        workspace_num=2,
        workflow="ace(run)",
        cl_name=PROJECT,
        artifacts_timestamp=Path(turns[interrupted]).name,
        pid=12,
        reason="stop",
    )
    survivor = process()
    finish(world.turn(survives, **survivor), "killed")
    for bead_id in (holds, interrupted, kept, survives):
        world.cancel(bead_id)

    assert [
        (agent.state, agent.reason, agent.remaining)
        for agent in look(holds, interrupted, kept, survives).agents
    ] == [
        ("cleanup", "it still holds workspace 1", True),
        ("cleanup", "saving its work was interrupted", True),
        ("ended", None, False),
        ("cleanup", "its process has not exited yet", True),
    ]
    assert only(look(kept)).retained_workspace == 3
    assert only(look(survives)).survivor_pids == (survivor["pid"],)


def test_agents_of_another_machine_are_only_listed(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    world.store.update(task, assignee="zeus.worker")
    world.cancel(task)
    monkeypatch.setattr(
        "sase.core.agent_identity_facade.foreign_agent_owner_root",
        lambda name, _identity=None: "zeus" if name.startswith("zeus.") else None,
    )

    report = look(task)

    assert report.elsewhere == (ElsewhereAgent("zeus.worker", "zeus", task),)
    assert not report.agents and not report.remaining


# --- Commits that landed --------------------------------------------------------------


def test_a_commit_that_landed_first_is_reported_once(world: CancelWorld) -> None:
    task = world.task()
    landed = {"method": "create_commit", "cwd": "/w", "commit_sha": "aaa"}
    rows = [
        landed,
        {**landed, "commit_sha": "bbb", "repo_name": "research"},
        {**landed, "commit_sha": "ccc", "pushed": False},
        {**landed, "commit_sha": "ddd", "superseded_by": "aaa", "settled": True},
        {**landed, "commit_sha": "eee", "repo_name": "beads"},
        {**landed, "commit_sha": "fff", "method": "sdd_commit"},
    ]
    root, member = finish(world.turn(task)), finish(world.turn(task))
    write_marker(root, "commit_results.json", [landed])
    write_marker(member, "commit_results.json", rows)
    world.cancel(task)

    report = look(task)

    assert report.commits == (
        LandedCommit(PROJECT, "aaa"),
        LandedCommit("research", "bbb"),
    )
    assert report.agents[1].commits == report.commits
    assert not report.remaining

    (Path(member) / "commit_results.json").write_text("[", encoding="utf-8")
    assert look(task).remaining


def test_a_commit_made_after_a_deliberate_relaunch_is_not_the_cancels(
    world: CancelWorld,
) -> None:
    task = world.task()
    known = {LAUNCH_BEAD_CLOSE_EVENT_FIELD: world.cancel(task)}
    turn = finish(world.turn(task, **known))
    write_marker(
        turn, "commit_results.json", [{"method": "create_commit", "commit_sha": "aaa"}]
    )
    assert not look(task).commits


# --- It only looks -----------------------------------------------------------------------


def test_looking_changes_nothing(world: CancelWorld, process: LiveProcess) -> None:
    task = world.task()
    working = process()
    turn = world.turn(task, **working, **RUNNING)
    claim(turn, 1, working["pid"])
    write_marker(world.turn(task, **process()), "waiting.json", {"waiting_for": ["x"]})
    gate_turn(world, task, "pending")
    monitor_turn(world, task, "running", **process())
    index_turns()
    world.cancel(task)
    read_procs()  # The first look at the procs sets their store up.
    before = _files(world.store)
    signals = []
    real_kill = os.kill

    # Signal 0 only asks whether a process exists.
    def record(pid: int, sig: int) -> None:
        signals.append(sig) if sig else real_kill(pid, sig)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr("os.kill", record)
        patched.setattr("os.killpg", record)
        report = look(task)

    assert len(report.still_running) == 4
    assert _files(world.store) == before
    assert not signals


def _files(store: BeadProject) -> dict[str, bytes]:
    """Return every file that a stop could write, without SQLite's own."""
    roots = (sase_projects_dir().parent, Path(store.beads_dir))
    return {
        str(path): path.read_bytes()
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".sqlite" not in path.name
    }


def test_the_report_is_plain_data(world: CancelWorld) -> None:
    from dataclasses import asdict

    task = world.task()
    finish(world.turn(task))
    world.cancel(task)
    assert json.loads(json.dumps(asdict(look(task))))["bead_ids"] == [task]
