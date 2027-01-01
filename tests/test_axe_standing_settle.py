"""Once a run's agents have ended, the check runs again and settles the run."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.axe import standing_settle, standing_store, state
from sase.bead.changes.origin import bead_event_origin
from sase.bead.model import Resolution, Status
from tests._bead_cancel_helpers import (
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import age, update_meta
from tests._bead_stop_pass_helpers import git
from tests._standing_agents_helpers import (
    AgentWorld,
    agent_world,  # noqa: F401 (registers the agents fixture)
    notices,
)
from tests._standing_launch_helpers import (
    LARGE,
    ROUTINE,
    proposal,
    standing_world,  # noqa: F401 (registers the standing fixture)
)

pytest_plugins = ["tests.axe_chop_runner_fixtures"]

SMALLER = {**LARGE, "evidence": "820 lines"}


def verdict(agents: AgentWorld) -> str:
    return agents.run().task_type_fields.get("verdict", "")


def job_run(agents: AgentWorld) -> state.ChopRunEntry:
    run_id = agents.run().external_ref.rsplit("/", 1)[1]
    entry = state.read_chop_run(ROUTINE, "files", run_id)
    assert entry is not None
    return entry


# --- Verdicts -------------------------------------------------------------------


def test_a_run_whose_item_is_gone_is_fixed(agents: AgentWorld) -> None:
    task = agents.standing.task()
    run = agents.launch()
    agents.settle()
    assert agents.run() == run and agents.standing.checks == 1

    agents.standing.reports(findings=[])
    agents.end("split")
    agents.settle()
    settled = agents.run()
    assert settled.task_type_fields["verdict"] == "fixed"
    assert (settled.status, settled.resolution) == (Status.CLOSED, Resolution.DONE)
    assert settled.return_record is not None
    assert settled.return_record.outcome.value == "done"
    assert settled.return_record.summary == "no longer found, was 900 lines"
    assert agents.standing.bead(task.id).dependencies == []
    assert (agents.open, notices()) == ([], [])
    assert f"{run.id} ended as fixed" in agents.log(job_run(agents).run_id)

    checks = agents.standing.checks
    agents.settle()
    assert agents.standing.checks == checks


@pytest.mark.parametrize("outcome", ["completed", "failed"])
def test_a_run_whose_item_is_still_there_is_missed(
    agents: AgentWorld, outcome: str
) -> None:
    agents.standing.task()
    agents.launch()
    agents.standing.reports(proposal("split", item="large.py"), findings=[SMALLER])
    agents.end("split", outcome)
    agents.settle()
    settled = agents.run()
    assert settled.task_type_fields["verdict"] == "missed"
    assert settled.return_record is not None
    assert settled.return_record.outcome.value == "partial"
    assert settled.return_record.summary == "900 → 820 lines"
    # The next check may try once more, because one miss sets nothing aside.
    assert agents.standing.tick().status == "launched"


def test_a_crash_gets_one_free_retry(agents: AgentWorld) -> None:
    agents.standing.task()
    seen = []
    for _ in range(2):
        agents.launch()
        agents.vanish("split")
        agents.settle()
        seen.append(verdict(agents))
        assert job_run(agents).status == "action_failed"
    assert seen == ["interrupted", "missed"]
    assert agents.run().resolution is Resolution.DONE


def test_a_killed_agent_was_interrupted(agents: AgentWorld) -> None:
    agents.standing.task()
    agents.launch()
    agents.end("split", "killed")
    agents.settle()
    assert verdict(agents) == "interrupted"
    assert agents.run().resolution is Resolution.CANCELED


def test_an_agent_that_never_ran_leaves_a_statement_that_is_true_already(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    agents.launch()
    agents.vanish("split")
    # Not even its directory is left.
    turn = Path(agents.turns["split"])
    turn.rename(agents.standing.tmp_path / "gone")
    other = {"item": "other.py", "evidence": "800 lines"}
    agents.standing.reports(findings=[other])
    agents.settle()
    assert verdict(agents) == "already_true"


def test_a_run_that_fixed_one_of_two_items_misses_only_the_other(
    agents: AgentWorld,
) -> None:
    task = agents.standing.task()
    other = {"item": "other.py", "evidence": "800 lines"}
    both = [proposal("split", item="large.py"), proposal("two", item="other.py")]
    agents.standing.reports(*both, findings=[LARGE, other])
    agents.launch()
    agents.standing.reports(both[1], findings=[other])
    agents.end("split")
    agents.end("two")
    agents.settle()
    settled = agents.run()
    assert settled.task_type_fields["missed_items"] == "other.py"
    assert settled.return_record is not None
    assert (
        settled.return_record.summary
        == "1 of 2 no longer found; other.py: still 800 lines"
    )

    # Another miss sets aside what was missed twice, not what was fixed once.
    agents.standing.reports(*both, findings=[LARGE, other])
    agents.launch()
    agents.end("split")
    agents.end("two")
    agents.settle()
    [notice] = notices()
    assert notice.notes[0] == "Set aside after two misses: other.py"
    assert task.id in notice.notes[1]
    assert f"sase standing resume {task.id}" in notice.notes[-1]
    agents.launch()
    assert agents.run().task_type_fields["item"] == "large.py"


def test_a_job_without_findings_is_judged_for_the_whole_project(
    agents: AgentWorld, tmp_path: Path
) -> None:
    watched = tmp_path / "watched"
    watched.write_text("one")
    trigger = {"provider": "fs", "paths": [str(watched)], "max_quiet": "1h"}
    agents.standing.chop = replace(agents.standing.chop, trigger=trigger)
    agents.standing.task()
    agents.standing.reports(proposal("update"), proposal("polish", wait_on="update"))
    agents.launch()
    agents.end("update")
    agents.settle()
    assert verdict(agents) == "" and agents.standing.checks == 1
    agents.end("polish")
    agents.settle()
    # The trigger does not fire any more, so the script is not even asked.
    assert (verdict(agents), agents.standing.checks) == ("fixed", 1)

    watched.write_text("two")
    agents.launch()
    watched.write_text("three")
    agents.end("update")
    agents.end("polish")
    agents.settle()
    settled = agents.run()
    assert settled.task_type_fields["verdict"] == "missed"
    assert settled.return_record is not None
    assert settled.return_record.summary == "the check still fails"


# --- What a run waits for ---------------------------------------------------------


def test_a_run_waits_until_the_checkout_has_its_commits(
    agents: AgentWorld, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    git(checkout, "init", "-q")
    for number in range(2):
        git(checkout, "commit", "-q", "--allow-empty", "-m", str(number))
    landed = git(checkout, "rev-parse", "HEAD").strip()
    git(checkout, "reset", "-q", "--hard", "HEAD~1")
    chop = agents.standing.chop
    agents.standing.chop = replace(
        chop, target={**chop.target, "workspace_dir": str(checkout)}
    )
    agents.standing.task()
    agents.launch()
    agents.end("split", "completed", landed)
    agents.settle()
    # The old checkout still shows the file as too large. That is no miss.
    assert (verdict(agents), agents.standing.checks) == ("", 1)
    assert landed[:10] in agents.log(job_run(agents).run_id)

    git(checkout, "reset", "-q", "--hard", landed)
    agents.standing.reports(findings=[])
    agents.settle()
    settled = agents.run()
    assert settled.task_type_fields["verdict"] == "fixed"
    assert settled.return_record is not None
    assert settled.return_record.evidence == (landed,)


def test_a_run_waits_for_the_later_turns_of_its_agent(agents: AgentWorld) -> None:
    agents.standing.task()
    agents.launch()
    agents.end("split")
    agents.turn("split--1", agent_session="split")
    agents.settle()
    assert job_run(agents).status == "launched"
    assert (verdict(agents), agents.standing.checks) == ("", 1)

    update_meta(agents.turns["split--1"], run_started_at="2026-12-28T13:00:00Z")
    agents.end("split--1", "failed")
    # A turn that only just ended may still hand over to another one.
    os.utime(Path(agents.turns["split--1"], "done.json"))
    agents.settle()
    assert job_run(agents).status == "launched"

    age(agents.turns["split--1"], 1)
    agents.settle()
    # The agent ended the way its last turn did.
    assert job_run(agents).status == "action_failed"
    assert verdict(agents) == "missed"


def test_an_agent_that_a_restart_brings_back_still_belongs_to_its_run(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents.standing.task()
    agents.launch()
    agents.vanish("split")
    with monkeypatch.context() as patched:
        patched.setattr(
            "sase.reboot.claims.RestartClaims.owner", lambda *_args: "restart"
        )
        agents.settle()
    assert job_run(agents).status == "launched"
    # It runs again in its place, under another process.
    update_meta(agents.turns["split"], **agents.process())
    agents.settle()
    assert (job_run(agents).status, verdict(agents)) == ("launched", "")

    agents.standing.reports(findings=[])
    agents.end("split")
    agents.settle()
    assert job_run(agents).status == "action_succeeded"
    assert verdict(agents) == "fixed"


def test_a_check_that_cannot_tell_settles_nothing_and_is_reported_once(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    run = agents.launch()
    good = (agents.standing.tmp_path / "result.json").read_text()
    agents.standing.reports(status="check_error")
    agents.end("split")
    agents.settle()
    assert (verdict(agents), len(agents.open), notices()) == ("", 1, [])
    agents.make_older(hours=6)
    for _ in range(2):
        agents.settle()
    [notice] = notices()
    assert run.id in notice.notes[0] and "Why: checked" in notice.notes[1]
    assert f"sase bead close {run.id}" in notice.notes[-1]

    (agents.standing.tmp_path / "result.json").write_text(good)
    agents.settle()
    assert verdict(agents) == "missed"


UNTRIED = "nothing has tried the fix yet"


@pytest.mark.parametrize(
    ("found", "expected"), [([], "fixed"), ([LARGE], "missed")], ids=["gone", "left"]
)
def test_an_undecided_check_waits_for_two_days_and_then_for_its_answer(
    agents: AgentWorld, found: list[dict[str, str]], expected: str
) -> None:
    agents.standing.task()
    agents.launch()
    agents.standing.reports(status="undecided", reason=UNTRIED)
    agents.end("split")
    agents.settle()
    agents.make_older(hours=7)
    agents.settle()
    assert agents.standing.tick().status == "no_op"
    assert (verdict(agents), agents.standing.names) == ("", ["split"])
    [waiting] = agents.open
    assert (waiting.last_question, notices()) == (UNTRIED, [])

    agents.make_older(hours=41)
    for _ in range(2):
        agents.settle()
    [notice] = notices()
    assert f"Why: {UNTRIED}" in notice.notes[1]

    agents.standing.reports(findings=found)
    agents.settle()
    assert (verdict(agents), agents.open) == (expected, [])


def test_an_error_after_an_undecided_check_is_reported_after_six_hours(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    agents.launch()
    agents.standing.reports(status="undecided", reason=UNTRIED)
    agents.end("split")
    agents.settle()
    agents.make_older(hours=7)
    agents.settle()
    assert notices() == []
    agents.standing.reports(status="check_error", reason="GitHub is down")
    agents.settle()
    [notice] = notices()
    assert "Why: GitHub is down" in notice.notes[1]


# --- The brakes ---------------------------------------------------------------------


def miss(agents: AgentWorld, item: str) -> None:
    finding = {"item": item, "evidence": "900 lines"}
    agents.standing.reports(proposal("split", item=item), findings=[finding])
    agents.launch()
    agents.end("split")
    agents.settle()
    assert verdict(agents) == "missed"


def test_three_misses_pause_the_task_and_say_so_once(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = agents.standing.task()
    miss(agents, "a.py")
    miss(agents, "b.py")
    assert notices() == []
    finish = standing_settle._finish

    def crash(*_args: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(standing_settle, "_finish", crash)
        with pytest.raises(KeyboardInterrupt):
            miss(agents, "c.py")
    # The store has it, and nobody was told. The next tick makes up for that.
    paused = agents.standing.bead(task.id).task_type_fields
    assert paused["paused_reason"] == "3 misses in a row"
    assert verdict(agents) == "missed" and notices() == []
    assert standing_settle._finish is finish
    for _ in range(2):
        agents.settle()
    [notice] = notices()
    assert task.id in notice.notes[0] and "is paused" in notice.notes[0]
    assert f"sase standing resume {task.id}" in notice.notes[-1]
    assert "standing task is paused" in str(agents.standing.tick().reason)


def test_a_verdict_that_cannot_be_published_still_leads_to_its_notice(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents.standing.task()
    miss(agents, "a.py")

    def offline(_beads_dir: Path) -> None:
        raise standing_store.StandingStoreError("offline")

    with monkeypatch.context() as patched:
        agents.launch()
        agents.end("split")
        patched.setattr(standing_store, "publish_store", offline)
        agents.settle()
        assert notices() == [] and agents.open[0].last_question == "offline"
    agents.settle()
    [notice] = notices()
    assert notice.notes[0] == "Set aside after two misses: a.py"
    assert agents.open == []


def test_a_pause_that_lands_while_a_run_is_open_stays_as_it_is(
    agents: AgentWorld,
) -> None:
    task = agents.standing.task()
    agents.launch()
    with bead_event_origin("human"):
        agents.standing.cancel.store.set_standing_pause(task.id, "Release week")
    agents.end("split")
    agents.settle()
    assert verdict(agents) == "missed"
    paused = agents.standing.bead(task.id).task_type_fields
    assert paused["paused_reason"] == "Release week"
    assert notices() == []


def test_a_run_stuck_in_the_queue_is_reported_once_with_what_it_waits_for(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    run = agents.launch()
    agents.queue("split", waiting_for=["other-agent"])
    agents.settle()
    assert notices() == []
    agents.make_older(hours=6)
    for _ in range(2):
        agents.settle()
    [notice] = notices()
    assert run.id in notice.notes[0]
    assert notice.notes[1] == "split waits for other-agent"
    assert f"sase bead close {run.id}" in notice.notes[-1]


def test_a_working_agent_is_never_stuck_in_the_queue(agents: AgentWorld) -> None:
    agents.standing.task()
    agents.launch()
    agents.make_older(hours=30)
    agents.settle()
    assert notices() == [] and agents.open[0].seen_started


# --- Runs that others touched ---------------------------------------------------------


def test_a_run_that_a_person_canceled_is_let_go_without_a_check(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    run = agents.launch()
    agents.standing.cancel.cancel(run.id)
    agents.end("split", "killed")
    agents.settle()
    assert (agents.open, agents.standing.checks) == ([], 1)
    assert "verdict" not in agents.run().task_type_fields
    assert "closed by a person" in agents.log(job_run(agents).run_id)


def test_an_open_run_that_this_machine_forgot_is_settled_after_all(
    agents: AgentWorld,
) -> None:
    agents.standing.task()
    run = agents.launch()
    agents.open[0].forget()
    agents.end("split")
    agents.settle()
    assert verdict(agents) == ""

    assert "a run is already open" in str(agents.standing.tick().reason)
    [adopted] = agents.open
    assert (adopted.external_ref, adopted.items) == (run.external_ref, ["large.py"])
    agents.settle()
    assert verdict(agents) == "missed"
