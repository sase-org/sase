"""A run that was not fixed says why, and older runs get what they lack."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.ace.dismissed_agents import dismissed_bundles_dir
from sase.agent import ending_error
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.axe import standing_backfill, standing_store, state
from sase.axe._config_types import StandingRunsConfig
from sase.axe.config import AxeConfig, LumberjackConfig
from sase.axe.lumberjack import Lumberjack
from sase.axe.standing_backfill import fill_in_finished_runs
from sase.axe.standing_reviewed import stored_verdict, verdict_key
from sase.bead.model import BeadContribution, BeadContributionCause, Issue
from sase.core.agent_cleanup_execution import try_delete_agent_artifacts
from tests._bead_cancel_helpers import (
    read_json,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import age, write_marker
from tests._standing_agents_helpers import (
    AgentWorld,
    agent_world,  # noqa: F401 (registers the agents fixture)
)
from tests._standing_launch_helpers import (
    ROUTINE,
    StandingWorld,
    standing_world,  # noqa: F401 (registers the standing fixture)
)
from tests._standing_run_cases import (
    CLEAN_IMPORT_ERROR,
    IMPORT_ERROR,
    RUN_CASES,
    RunCase,
    RunHistory,
)

pytest_plugins = ["tests.axe_chop_runner_fixtures"]

PROVIDER_ERROR = "Error running LLM provider command (exit code 1)\nstderr: no model"


def end(agents: AgentWorld, error: str = "", *types: str, replied: bool = False) -> str:
    """Let agent ``split`` of a new run fail, and return its turn."""
    agents.standing.task()
    agents.launch()
    agents.end("split", "failed")
    turn = agents.turns["split"]
    if not replied:
        Path(turn, "live_reply.md").unlink()
    chain = [{"type": name, "message": "…"} for name in types]
    done = {
        "outcome": "failed",
        "error": error,
        "failure_facts": {"exception_chain": chain},
    }
    write_marker(turn, "done.json", done)
    age(turn, 1)
    return turn


def cause(agents: AgentWorld) -> BeadContributionCause | None:
    [item] = agents.run().contributions
    return item.cause


def verdict(agents: AgentWorld) -> str:
    return agents.run().task_type_fields.get("verdict", "")


# --- The cause of an ending ---------------------------------------------------------


@pytest.mark.parametrize("dismissed", [False, True])
def test_a_crash_before_the_first_reply_gets_a_free_retry(
    agents: AgentWorld, dismissed: bool
) -> None:
    turn = end(agents, IMPORT_ERROR, "ImportError")
    if dismissed:
        assert try_delete_agent_artifacts(turn)
        age(turn, 1)
    agents.settle()
    assert verdict(agents) == "interrupted"
    # The core keeps only the name of the file.
    assert cause(agents) == BeadContributionCause(
        "crashed_before_reply", CLEAN_IMPORT_ERROR
    )


@pytest.mark.parametrize("dismissed", [False, True])
def test_a_provider_that_refused_to_start_is_no_crash_of_sase(
    agents: AgentWorld, dismissed: bool
) -> None:
    turn = end(
        agents,
        f"WorkflowExecutionError: Step 'main' failed: {PROVIDER_ERROR}",
        "WorkflowExecutionError",
        "LLMInvocationError",
        "CalledProcessError",
    )
    if dismissed:
        assert try_delete_agent_artifacts(turn)
        age(turn, 1)
    agents.settle()
    assert verdict(agents) == "interrupted"
    assert cause(agents) == BeadContributionCause(
        "failed_before_reply", "Error running LLM provider command (exit code 1)"
    )


@pytest.mark.parametrize(
    "reply", ["live_reply.md", "tool_calls.jsonl", "attempts/01/live_reply.md"]
)
def test_an_agent_that_replied_had_its_chance(agents: AgentWorld, reply: str) -> None:
    turn = Path(end(agents, "GateError: no such gate", "GateError"))
    (turn / "live_reply.md").write_text("")
    (turn / reply).parent.mkdir(parents=True, exist_ok=True)
    (turn / reply).write_text("I will")
    agents.settle()
    assert verdict(agents) == "missed"
    assert cause(agents) == BeadContributionCause("failed", "GateError: no such gate")


def test_two_crashes_in_a_row_on_one_item_count_as_a_miss(agents: AgentWorld) -> None:
    end(agents, IMPORT_ERROR, "ImportError")
    agents.settle()
    first = agents.run()
    agents.launch()
    agents.end("split", "failed")
    Path(agents.turns["split"], "live_reply.md").unlink()
    agents.settle()
    assert agents.run().id != first.id
    # Both are interruptions. The core counts the second one as a miss.
    assert verdict(agents) == "missed"


def test_a_stopped_agent_says_so(agents: AgentWorld) -> None:
    agents.standing.task()
    agents.launch()
    pid = read_json(agents.turns["split"], "agent_meta.json")["pid"]
    write_user_kill_intent(agents.turns["split"], pid=pid, source="test")
    agents.vanish("split")
    agents.settle()
    assert cause(agents) == BeadContributionCause("stopped")


def test_an_agent_killed_before_its_slot_never_started(agents: AgentWorld) -> None:
    agents.standing.task()
    agents.launch()
    agents.queue("split")
    agents.end("split", "killed")
    agents.settle()
    assert cause(agents) == BeadContributionCause("never_started")


def test_an_agent_that_vanished_says_so(agents: AgentWorld) -> None:
    agents.standing.task()
    agents.launch()
    agents.vanish("split")
    agents.settle()
    assert verdict(agents) == "interrupted"
    assert cause(agents) == BeadContributionCause("vanished")


def test_an_ending_without_its_cause_gets_one(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    end(agents, IMPORT_ERROR, "ImportError")
    good = (agents.standing.tmp_path / "result.json").read_text()
    agents.standing.reports(status="check_error")
    with monkeypatch.context() as patched:
        patched.setattr("sase.axe.standing_endings.cause_of", lambda *_args: None)
        agents.settle()
    assert cause(agents) is None
    agents.settle()
    assert cause(agents) is not None

    # The saved cause still tells it from a failure once the files are gone.
    Path(agents.turns["split"], "done.json").unlink()
    (agents.standing.tmp_path / "result.json").write_text(good)
    agents.settle()
    assert verdict(agents) == "interrupted"


@pytest.mark.parametrize(
    ("error", "line"),
    [
        ("", ""),
        ("\nTypeError: a\tb\nmore", "TypeError: a b"),
        ("Step 'main' failed: LLMInvocationError: Error: no bead", "no bead"),
        ("RuntimeError: " + "x" * 200, "RuntimeError: " + "x" * 145 + "…"),
    ],
)
def test_the_error_becomes_one_short_line(error: str, line: str) -> None:
    assert ending_error.error_line({"error": error}) == line


def test_the_error_keeps_no_secret() -> None:
    line = ending_error.error_line({"error": "ValueError: token=abc123 refused"})
    assert "abc123" not in line and line.endswith("refused")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (IMPORT_ERROR, False),
        (f"Step 'main' failed: {IMPORT_ERROR}", False),
        (f"Step 'main' failed: LLMInvocationError: {PROVIDER_ERROR}", True),
        ("LLMInvocationError: the stream broke off", True),
        ("LLMInvocationError: Error: [Errno 2] No such file: 'claude'", True),
        ("LLMInvocationError: Error: cannot import name 'x'", False),
    ],
)
def test_an_archived_error_tells_whose_it_is(error: str, expected: bool) -> None:
    assert ending_error.provider_failed({"error": error}) is expected


@pytest.mark.parametrize(
    ("types", "expected"),
    [
        (("WorkflowExecutionError", "ImportError"), False),
        (("LLMInvocationError", "ImportError"), False),
        (("LLMInvocationError", "CalledProcessError"), True),
        (("WorkflowExecutionError", "LLMInvocationError"), True),
        (("CalledProcessError",), False),
    ],
)
def test_the_exceptions_tell_whose_the_error_is(
    types: tuple[str, ...], expected: bool
) -> None:
    chain = [{"type": name} for name in types]
    done = {"error": "no clue", "failure_facts": {"exception_chain": chain}}
    assert ending_error.provider_failed(done) is expected


# --- The runs that exist already ----------------------------------------------------


def job(standing: StandingWorld, key: str) -> Any:
    return replace(standing.chop, standing=key)


@pytest.fixture
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Look at runs that ended just now, and on every tick."""
    monkeypatch.setattr(standing_backfill, "_MIN_AGE", timedelta(days=-1))
    monkeypatch.setattr(standing_backfill, "_PAUSE", timedelta(0))


def told(case: RunCase, bead: Issue) -> str:
    """Return what the log can make of *bead*, in the words of the cases."""
    fields = stored_verdict(bead) or bead.task_type_fields
    kinds = {item.cause.kind for item in bead.contributions if item.cause}
    done = [item for item in bead.contributions if item.outcome.value == "done"]
    if "crashed_before_reply" in kinds:
        return "crashed"
    if not done:
        return "no agent"
    gone = "no longer found" in (
        bead.return_record.summary if bead.return_record else ""
    )
    if fields["verdict"] == "fixed" or (fields["verdict"] == "interrupted" and gone):
        return "fixed"
    return "fell short"


@pytest.mark.usefixtures("no_wait")
def test_the_finished_runs_get_their_agents_causes_and_verdicts(
    standing: StandingWorld,
) -> None:
    beads = {}
    for key in ("files", "docs", "release"):
        history = RunHistory(standing, standing.task(key))
        beads |= {
            case.name: (case, history.add(case))
            for case in RUN_CASES
            if case.task == key
        }
        fill_in_finished_runs(ROUTINE, job(standing, key))

    stories = []
    for case, before in beads.values():
        bead = standing.bead(before.id)
        found = sorted(bead.contributions, key=lambda item: item.agent)
        assert [
            (
                item.outcome.value,
                item.cause and item.cause.kind,
                item.cause and item.cause.text,
            )
            for item in found
        ] == [(agent.outcome, agent.kind, agent.text) for agent in case.agents]
        # A verdict that was recorded stays as it is.
        assert before.task_type_fields.items() <= bead.task_type_fields.items()
        fields = stored_verdict(bead) or bead.task_type_fields
        assert (fields["verdict"], fields["item"]) == (case.verdict, case.item)
        assert told(case, bead) == case.story
        stories.append(case.story)
    assert {story: stories.count(story) for story in set(stories)} == {
        "fixed": 7,
        "no agent": 2,
        "fell short": 1,
        "crashed": 3,
    }
    reviewed = [standing.bead(beads[name][1].id) for name in ("1bj", "1bs")]
    verdicts = [(stored_verdict(bead) or {}).get("verdict") for bead in reviewed]
    assert verdicts == ["missed", "fixed"]


@pytest.mark.usefixtures("no_wait")
def test_each_finished_run_is_looked_at_once(
    standing: StandingWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks: list[str] = []
    real = standing_backfill.unsaved_endings

    def look(project: str, bead: Issue, **options: Any) -> list[BeadContribution]:
        looks.append(bead.id)
        return real(project, bead, **options)

    monkeypatch.setattr(standing_backfill, "unsaved_endings", look)
    history = RunHistory(standing, standing.task())
    first = history.add(RUN_CASES[1])
    fill_in_finished_runs(ROUTINE, standing.chop)
    second = history.add(RUN_CASES[0])
    with monkeypatch.context() as patched:
        # Nothing is left of the second run, so the store isn't even leased.
        patched.setattr(standing_backfill, "leased_standing_store", None)
        fill_in_finished_runs(ROUTINE, standing.chop)
        fill_in_finished_runs(ROUTINE, standing.chop)
    assert looks == [first.id, second.id]


@pytest.mark.usefixtures("no_wait")
@pytest.mark.parametrize("gone", ["bundle", "process", "status"])
def test_an_ending_that_nobody_knows_is_not_made_up(
    standing: StandingWorld, gone: str
) -> None:
    run = RunHistory(standing, standing.task()).add(RUN_CASES[1])
    [bundle] = dismissed_bundles_dir().rglob("*.json")
    if gone == "bundle":
        bundle.unlink()
    else:
        change = {"process": {"process_identity": "x"}, "status": {"status": "GATED"}}
        bundle.write_text(json.dumps(json.loads(bundle.read_text()) | change[gone]))
    fill_in_finished_runs(ROUTINE, standing.chop)
    assert standing.bead(run.id).contributions == []


def test_only_recent_runs_are_looked_at_and_not_on_every_tick(
    standing: StandingWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = RunHistory(standing, standing.task()).add(RUN_CASES[1])
    # It only just ended, so the scheduler may still save its agents itself.
    fill_in_finished_runs(ROUTINE, standing.chop)
    assert standing.bead(run.id).contributions == []

    monkeypatch.setattr(standing_backfill, "_MIN_AGE", timedelta(days=-1))
    with monkeypatch.context() as patched:
        patched.setattr(standing_backfill, "standing_project", None)
        fill_in_finished_runs(ROUTINE, standing.chop)

    monkeypatch.setattr(standing_backfill, "_PAUSE", timedelta(0))
    with monkeypatch.context() as patched:
        patched.setattr(standing_backfill, "_MAX_AGE", timedelta(days=-1))
        fill_in_finished_runs(ROUTINE, standing.chop)
    assert standing.bead(run.id).contributions == []

    fill_in_finished_runs(ROUTINE, standing.chop)
    assert len(standing.bead(run.id).contributions) == 1


@pytest.mark.usefixtures("no_wait")
def test_a_store_that_fails_is_tried_again(
    standing: StandingWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = RunHistory(standing, standing.task()).add(RUN_CASES[1])

    def fail(*_args: object, **_options: object) -> None:
        raise standing_store.StandingStoreError("offline")

    with monkeypatch.context() as patched:
        patched.setattr(standing_backfill, "leased_standing_store", fail)
        with pytest.raises(standing_store.StandingStoreError):
            fill_in_finished_runs(ROUTINE, standing.chop)
    fill_in_finished_runs(ROUTINE, standing.chop)
    assert len(standing.bead(run.id).contributions) == 1


@pytest.mark.usefixtures("no_wait")
def test_a_verdict_that_the_core_refuses_holds_nothing_up(
    standing: StandingWorld, caplog: pytest.LogCaptureFixture
) -> None:
    task = standing.task()
    history = RunHistory(standing, task)
    first, second = (history.add(case) for case in RUN_CASES[-2:])
    [path] = (state.axe_state_dir() / "standing").glob("*.verdicts.json")
    verdicts = json.loads(path.read_text())
    verdicts[verdict_key(first)]["missed_items"] = "something else"
    path.write_text(json.dumps(verdicts))
    with caplog.at_level(logging.WARNING):
        fill_in_finished_runs(ROUTINE, standing.chop)
    assert first.id in caplog.text
    assert stored_verdict(standing.bead(first.id)) is None
    assert (stored_verdict(standing.bead(second.id)) or {})["verdict"] == "fixed"


@pytest.mark.parametrize("observe", [False, True])
def test_every_tick_of_a_standing_job_fills_in_its_runs(
    standing: StandingWorld,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
    observe: bool,
) -> None:
    runs = StandingRunsConfig(observe=observe)
    chop = replace(standing.chop, runs=runs, run_every=3600)
    monkeypatch.setattr(standing_backfill, "_MIN_AGE", timedelta(days=-1))
    run = RunHistory(standing, standing.task()).add(RUN_CASES[1])
    routine = LumberjackConfig(
        name=ROUTINE, description="Checks", interval=5, chops=[chop]
    )
    lumberjack = Lumberjack(ROUTINE, routine, axe_config)
    # The job is not due yet, but its older runs don't wait for that.
    lumberjack._chop_timestamps[chop.name] = datetime.now(UTC)
    monkeypatch.setattr("sase.axe.check_cycles.find_all_patches", lambda *_a, **_k: [])
    lumberjack._run_tick()
    assert standing.checks == 0
    assert len(standing.bead(run.id).contributions) == (0 if observe else 1)
