"""How each agent of a run ended is saved on its bead, and judges the run."""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent import ending_marker
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.axe import standing_endings, standing_settle, standing_store, state
from sase.axe._config_types import StandingRunsConfig
from sase.axe.standing_agents import QUIET_SECONDS
from sase.axe.standing_open_run import OpenRun
from sase.bead import contributions as saver
from sase.bead import operation_context
from sase.bead.changes.origin import bead_event_origin
from sase.bead.model import (
    BeadContribution,
    BeadWorksOn,
    ContributionOutcome,
    Issue,
    IssueType,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_cleanup_execution import try_delete_agent_artifacts
from sase.core.bead_mutation_facade import record_contribution
from tests._bead_cancel_helpers import (
    PROJECT,
    read_json,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import age, update_meta, write_marker
from tests._standing_agents_helpers import (
    AgentWorld,
    agent_world,  # noqa: F401 (registers the agents fixture)
)
from tests._standing_launch_helpers import (
    LARGE,
    ROUTINE,
    proposal,
    standing_world,  # noqa: F401 (registers the standing fixture)
)

pytest_plugins = ["tests.axe_chop_runner_fixtures"]

DONE = ContributionOutcome.DONE
FAILED = ContributionOutcome.FAILED
STOPPED = ContributionOutcome.STOPPED


def dismiss(agents: AgentWorld, name: str) -> Path:
    """Delete an agent's files as the TUI does, some time ago."""
    turn = agents.turns[name]
    assert try_delete_agent_artifacts(turn)
    assert not Path(turn, "done.json").exists()
    age(turn, 1)
    return Path(turn)


def saved(agents: AgentWorld) -> dict[str, BeadContribution]:
    """Return what the run's bead says, by the last part of each agent's name."""
    return {item.agent.rpartition(".")[2]: item for item in agents.run().contributions}


def outcomes(agents: AgentWorld) -> dict[str, ContributionOutcome]:
    return {name: item.outcome for name, item in saved(agents).items()}


def verdict(agents: AgentWorld) -> str:
    return agents.run().task_type_fields.get("verdict", "")


def launch_two(agents: AgentWorld) -> Issue:
    agents.standing.task()
    agents.standing.reports(
        proposal("split", item="large.py"), proposal("review"), findings=[LARGE]
    )
    return agents.launch()


# --- What is saved ------------------------------------------------------------------


def test_settling_a_run_saves_what_its_agent_did(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = AgentOwnerIdentity("tester", "box")
    monkeypatch.setattr("sase.config.get_agent_owner_identity", lambda: owner)
    agents.standing.task()
    agents.launch()
    agents.end("split")
    update_meta(agents.turns["split"], model="opus")
    rows = [
        {"method": "sdd_commit", "repo_name": "beads", "commit_sha": "b" * 40},
        {
            "method": "create_commit",
            "commit_sha": "a" * 40,
            "message": "ref: split large.py\n\nDetails",
        },
    ]
    write_marker(agents.turns["split"], "commit_results.json", rows)
    done = {"outcome": "completed", "finished_at": "2026-12-28T12:30:00Z"}
    write_marker(agents.turns["split"], "done.json", done)
    age(agents.turns["split"], 1)
    # The checkout can't be asked about a commit that only this test knows.
    agents.standing.reports(findings=[])
    monkeypatch.setattr(standing_settle, "_missing_commit", lambda *_args: "")
    agents.settle()

    assert verdict(agents) == "fixed"
    [item] = agents.run().contributions
    assert item.agent == "tester.box.split"
    assert (item.outcome, item.summary) == (DONE, "ref: split large.py")
    assert (item.model, item.tries, item.refs) == ("opus", 1, ("stitch:aaaaaaaaaaaa",))
    times = [
        datetime.fromisoformat(str(at)) for at in (item.started_at, item.finished_at)
    ]
    assert times[1] - times[0] == timedelta(minutes=30)


def test_an_agent_is_saved_while_another_one_works(agents: AgentWorld) -> None:
    launch_two(agents)
    agents.end("split")
    dismiss(agents, "split")
    agents.settle()
    assert outcomes(agents) == {"split": DONE} and verdict(agents) == ""

    # The next tick has nothing to add, so it doesn't even lease the store.
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(standing_settle, "leased_standing_store", None)
        agents.settle()

    agents.standing.reports(findings=[])
    agents.end("review")
    agents.settle()
    assert outcomes(agents) == {"split": DONE, "review": DONE}
    assert verdict(agents) == "fixed"


def test_later_turns_and_retries_belong_to_the_same_agent(agents: AgentWorld) -> None:
    run = agents.standing.task() and agents.launch()
    assert run is not None
    agents.end("split", "monitored")
    agents.turn("split--1", agent_session="split")
    agents.settle()
    assert saved(agents) == {}

    agents.end("split--1", "failed")
    update_meta(agents.turns["split--1"], run_started_at="2026-12-28T13:00:00Z")
    age(agents.turns["split--1"], 1)
    agents.turn(
        "split.r0", launch_bead_id=run.id, run_started_at="2026-12-28T14:00:00Z"
    )
    agents.settle()
    assert saved(agents) == {}

    agents.end("split.r0")
    agents.settle()
    [(name, item)] = saved(agents).items()
    assert (name, item.outcome, item.tries) == ("split", DONE, 2)
    assert str(item.started_at).startswith("2026-12-28")


def test_an_agent_that_goes_on_is_saved_again(agents: AgentWorld) -> None:
    launch_two(agents)
    agents.vanish("split")
    agents.settle()
    lost = saved(agents)["split"]
    assert (lost.outcome, lost.finished_at) == (FAILED, None)

    update_meta(agents.turns["split"], **agents.process())
    agents.end("split")
    agents.settle()
    found = saved(agents)["split"]
    assert found.outcome is DONE and found.finished_at is not None


def test_a_crash_keeps_its_free_retry_after_it_was_saved(agents: AgentWorld) -> None:
    agents.standing.task()
    agents.launch()
    good = (agents.standing.tmp_path / "result.json").read_text()
    agents.standing.reports(status="check_error")
    agents.vanish("split")
    agents.settle()
    assert outcomes(agents) == {"split": FAILED} and verdict(agents) == ""

    (agents.standing.tmp_path / "result.json").write_text(good)
    agents.settle()
    assert verdict(agents) == "interrupted"


def test_a_run_that_a_person_closed_still_gets_its_endings(agents: AgentWorld) -> None:
    agents.standing.task()
    run = agents.launch()
    agents.standing.cancel.cancel(run.id)
    agents.end("split", "killed")
    agents.settle()
    assert outcomes(agents) == {"split": STOPPED} and agents.open == []


def test_a_store_that_fails_keeps_no_verdict_back(
    agents: AgentWorld,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    launch_two(agents)
    agents.end("split")

    def fail(*_args: object) -> None:
        raise standing_store.StandingStoreError("offline")

    with monkeypatch.context() as patched:
        patched.setattr(standing_store.StandingStore, "save_endings", fail)
        agents.settle()
    assert saved(agents) == {} and "offline" in caplog.text
    agents.settle()
    assert outcomes(agents) == {"split": DONE}


def test_an_ending_that_the_core_refuses_keeps_no_verdict_back(
    agents: AgentWorld,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(*_args: object) -> None:
        raise ValueError("no such ref")

    monkeypatch.setattr("sase.core.bead_mutation_facade.record_contribution", refuse)
    agents.standing.task()
    agents.launch()
    agents.standing.reports(findings=[])
    agents.end("split")
    agents.settle()
    assert verdict(agents) == "fixed" and saved(agents) == {}
    assert "no such ref" in caplog.text


# --- Dismissed agents ---------------------------------------------------------------


def test_a_dismissed_agent_that_fixed_the_item_is_no_interruption(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    agents.launch()
    agents.standing.reports(findings=[])
    agents.end("split")
    turn = dismiss(agents, "split")
    assert read_json(str(turn), "run_ending.json")["outcome"] == "completed"
    agents.settle()
    assert verdict(agents) == "fixed"
    run_id = agents.run().external_ref.rsplit("/", 1)[1]
    entry = state.read_chop_run(ROUTINE, "files", run_id)
    assert entry is not None and entry.status == "action_succeeded"
    assert outcomes(agents) == {"split": DONE}


def test_a_dismissed_agent_that_failed_had_its_chance(agents: AgentWorld) -> None:
    agents.standing.task()
    agents.launch()
    agents.end("split", "failed")
    dismiss(agents, "split")
    agents.settle()
    assert verdict(agents) == "missed" and outcomes(agents) == {"split": FAILED}


def test_an_agent_killed_in_the_queue_is_stopped_and_ends_its_run(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    agents.launch()
    agents.queue("split", slot_requested_at="2026-12-28T12:00:00Z")
    pid = read_json(agents.turns["split"], "agent_meta.json")["pid"]
    write_user_kill_intent(agents.turns["split"], pid=pid, source="test")
    agents.vanish("split")
    # A runner that was killed at once leaves its wait behind.
    turn = dismiss(agents, "split")
    assert (turn / "waiting.json").exists()
    agents.settle()
    assert verdict(agents) == "interrupted"
    item = saved(agents)["split"]
    assert (item.outcome, item.started_at) == (STOPPED, None)
    assert item.finished_at is not None


def test_only_an_agent_with_a_launch_bead_leaves_a_marker(agents: AgentWorld) -> None:
    agents.turn("other")
    agents.end("other")
    assert not (dismiss(agents, "other") / "run_ending.json").exists()


def test_a_marker_that_fails_never_stops_the_deletion(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ending_marker, "write_json_marker_atomic", fail)
    agents.standing.task()
    agents.launch()
    agents.end("split")
    assert not (dismiss(agents, "split") / "run_ending.json").exists()


def test_a_marker_keeps_what_it_knows_until_the_agent_runs_again(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    agents.launch()
    agents.end("split")
    turn = dismiss(agents, "split")
    # The same agent can be cleaned up twice, and the second time has less to say.
    dismiss(agents, "split")
    meta = read_json(str(turn), "agent_meta.json")
    assert ending_marker.read_ending(turn, meta) == {"outcome": "completed"}
    assert ending_marker.read_ending(turn, {**meta, "pid": 1}) is None


# --- Judged from the bead -----------------------------------------------------------


@pytest.mark.parametrize("left", ["directory", "nothing"])
@pytest.mark.parametrize(
    ("outcome", "expected"),
    [(DONE, "missed"), (FAILED, "missed"), (STOPPED, "interrupted")],
)
def test_the_bead_says_how_an_agent_ended_whose_files_are_gone(
    agents: AgentWorld, left: str, outcome: ContributionOutcome, expected: str
) -> None:
    agents.standing.task()
    agents.launch()
    agents.end("split", {DONE: "completed", FAILED: "failed"}.get(outcome, "killed"))
    # A check that can't tell leaves the run open, and its ending is saved.
    good = (agents.standing.tmp_path / "result.json").read_text()
    agents.standing.reports(status="check_error")
    agents.settle()
    assert outcomes(agents) == {"split": outcome} and verdict(agents) == ""

    turn = Path(agents.turns["split"])
    if left == "directory":
        (turn / "done.json").unlink()
    else:
        shutil.rmtree(turn)
    (agents.standing.tmp_path / "result.json").write_text(good)
    agents.settle()
    assert verdict(agents) == expected
    assert outcomes(agents) == {"split": outcome}


def test_an_old_ending_does_not_speak_for_a_later_turn(agents: AgentWorld) -> None:
    run = agents.standing.task() and agents.launch()
    assert run is not None
    now = datetime.now(UTC)
    agents.end("split")
    look = standing_endings.look_at_agents(PROJECT, run.id, run.created_at)
    record_contribution(
        agents.standing.beads_dir,
        run.id,
        BeadContribution(look.agents[0].name, DONE, finished_at="2026-12-28T12:30:00Z"),
    )
    Path(agents.turns["split"], "done.json").unlink()
    update_meta(agents.turns["split"], run_started_at=now.isoformat())
    age(agents.turns["split"], 1)
    agents.settle()
    assert verdict(agents) == "interrupted"


# --- Reviewed runs ------------------------------------------------------------------


@pytest.fixture
def reviewed(agents: AgentWorld) -> Issue:
    """Return the bead of a run that a person reviews; agent ``worker`` owns it."""
    standing = agents.standing
    task = standing.task()
    standing.chop = replace(standing.chop, runs=StandingRunsConfig(review="each"))
    with bead_event_origin("bridge"):
        bead = standing.cancel.store.create(
            "Split large.py",
            IssueType.TASK,
            size="small",
            task_type="bug",
            works_on=BeadWorksOn(bead_id=task.id, close="never"),
            creation_reason="A reviewed run",
        )
    OpenRun(
        routine=ROUTINE,
        job="files",
        run_id="asked",
        started_at=bead.created_at,
        project=PROJECT,
        key="file-size",
        findings=[LARGE],
        review=True,
    ).save()
    return bead


def test_the_owner_of_a_reviewed_run_is_saved_but_not_its_followers(
    agents: AgentWorld, reviewed: Issue
) -> None:
    started = {"run_started_at": "2026-12-28T12:00:00Z", "launch_bead_id": reviewed.id}
    agents.turn("worker", bead_id=reviewed.id, **started)
    agents.turn("reader", follows=[reviewed.id], **started)
    agents.end("worker")
    agents.end("reader")
    # No check is due, and the ending does not wait for one.
    agents.settle()
    [item] = agents.standing.bead(reviewed.id).contributions
    assert (item.agent, item.outcome) == ("worker", DONE)
    assert agents.standing.checks == 0


# --- The worker ---------------------------------------------------------------------


@pytest.fixture
def worker(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], list[float]]:
    """Return a function that runs the detached worker, and how long it slept."""
    context = SimpleNamespace(beads_dir=agents.standing.beads_dir, project_key=PROJECT)
    monkeypatch.setattr(
        operation_context,
        "resolve_operation_context_for_targets",
        lambda *_args, **_kwargs: context,
    )
    monkeypatch.setattr(
        "sase.bead._sync_diagnostics.is_in_tree_beads_dir", lambda _dir: False
    )
    slept: list[float] = []
    monkeypatch.setattr(saver, "time", SimpleNamespace(sleep=slept.append))

    def run(bead_id: str) -> list[float]:
        assert saver.main([bead_id, "--run"]) == 0
        return slept

    return run


def test_the_worker_saves_an_agent_that_is_over_for_good(
    agents: AgentWorld, worker: Callable[[str], list[float]]
) -> None:
    agents.standing.task()
    run = agents.launch()
    agents.end("split", "monitored")
    agents.turn("split--1", agent_session="split")
    assert worker(run.id) == [QUIET_SECONDS + 1]
    assert saved(agents) == {}

    agents.end("split--1")
    worker(run.id)
    worker(run.id)
    assert outcomes(agents) == {"split": DONE}
    assert verdict(agents) == ""


def test_the_worker_leaves_every_other_bead_alone(
    agents: AgentWorld, worker: Callable[[str], list[float]]
) -> None:
    bead_id = agents.standing.cancel.task()
    agents.turn("split", launch_bead_id=bead_id)
    agents.end("split")
    assert worker(bead_id) == []
    assert agents.standing.bead(bead_id).contributions == []


def test_a_worker_that_never_ran_is_made_up_for(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    def popen(argv: list[str], **_kwargs: Any) -> None:
        started.append(argv[argv.index("sase.bead.contributions") + 1 :])

    run = launch_two(agents)
    with monkeypatch.context() as patched:
        patched.setattr(saver.subprocess, "Popen", popen)
        patched.setattr(saver.os, "getpid", lambda: 4242)
        saver.save_after_exit(agents.turns["split"])
    assert started == [[run.id, "--run", "--after-pid", "4242"]]

    agents.end("split")
    dismiss(agents, "split")
    agents.settle()
    assert outcomes(agents) == {"split": DONE}


def test_an_agent_that_only_just_ended_may_still_hand_over(agents: AgentWorld) -> None:
    run = agents.standing.task() and agents.launch()
    assert run is not None
    agents.end("split")
    done = Path(agents.turns["split"], "done.json")
    done.write_text(json.dumps({"outcome": "completed", "finished_at": time.time()}))
    assert standing_endings.unsaved_endings(PROJECT, run) == []
    # Dismissing it right away doesn't make it look older.
    assert try_delete_agent_artifacts(agents.turns["split"])
    assert standing_endings.unsaved_endings(PROJECT, run) == []
    age(agents.turns["split"], 1)
    [item] = standing_endings.unsaved_endings(PROJECT, run)
    assert item.outcome is DONE
