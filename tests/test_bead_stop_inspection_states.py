"""Where each turn of a canceled bead stands, and what looking leaves alone.

Split from ``tests.test_bead_stop_inspection``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import inspect_bead_agents
from sase.agent.bead_stop.report import ElsewhereAgent, LandedCommit
from sase.agent.launch_bead import LAUNCH_BEAD_CLOSE_EVENT_FIELD
from sase.bead.project import BeadProject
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
    claim,
    finish,
    gate_turn,
    index_turns,
    live_process,  # noqa: F401 (registers the process fixture)
    monitor_turn,
    update_meta,
    write_marker,
)
from tests._bead_stop_inspection_helpers import look, only

__all__ = [
    "test_a_commit_made_after_a_deliberate_relaunch_is_not_the_cancels",
    "test_a_commit_that_landed_first_is_reported_once",
    "test_a_finishing_turn_may_finish",
    "test_a_gate_is_not_the_process_that_decides_it",
    "test_a_gate_stops_until_somebody_answers_it",
    "test_a_live_turn_has_to_stop",
    "test_a_monitor_stops_but_an_epic_launch_finishes",
    "test_a_wait_without_a_process_still_has_to_be_withdrawn",
    "test_a_workspace_kept_on_purpose_is_not_unfinished_work",
    "test_agents_of_another_machine_are_only_listed",
    "test_an_ended_turn_with_something_left_to_clean_up",
    "test_how_a_turn_that_is_over_ended",
    "test_looking_changes_nothing",
    "test_only_the_last_turn_of_a_shared_process_occupies_it",
    "test_the_report_is_plain_data",
]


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
        # A swarm member's saved diff, which nobody has applied.
        {"method": "create_proposal", "cwd": "/w", "result": "/diffs/fix.diff"},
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
