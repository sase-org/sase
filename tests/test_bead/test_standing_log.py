"""``sase standing log``, the list of tasks, and the agents of one run."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from rich.cells import cell_len

from sase.axe import state
from sase.axe.standing_inventory import last_check
from sase.axe.standing_log import (
    run_entry,
    source_of,
    standing_log,
    standing_overviews,
)
from sase.axe.standing_inventory import standing_entries
from sase.bead import cli as bead_cli
from sase.bead.changes.origin import bead_event_origin
from sase.bead.model import BeadWorksOn, Issue, IssueType
from tests._bead_cancel_helpers import (
    PROJECT,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._standing_agents_helpers import (
    AgentWorld,
    agent_world,  # noqa: F401 (registers the agents fixture)
)
from tests._standing_launch_helpers import (
    ROUTINE,
    standing_world,  # noqa: F401 (registers the standing fixture)
)
from tests._standing_log_helpers import (
    JOB,
    LABEL,
    LogWorld,
    log_world,  # noqa: F401 (registers the log fixture)
)
from tests.main.parser_cli_helpers import parse_sase_args
from tests.test_bead.resolution_test_helpers import isolate_bead_store_resolution

pytest_plugins = ["tests.axe_chop_runner_fixtures"]

CRASH = "SASE crashed before the agent replied"
SAID_DONE = "The agent said done, but the check still failed"
LANDED = "The fix landed, but its agent was dismissed before the check"


def runs_of(log: dict[str, Any]) -> dict[str, dict[str, Any]]:
    entries = [entry for period in log["periods"] for entry in period["entries"]]
    return {entry["run_id"]: entry for entry in entries if entry["type"] == "run"}


def request(log: LogWorld, task: Issue) -> Issue:
    from sase.core.bead_mutation_facade import start_standing_run

    with bead_event_origin("host"):
        run, _ = start_standing_run(
            log.standing.beads_dir,
            {
                "standing_id": task.id,
                "external_ref": f"job-run:{ROUTINE}/{JOB}/request-1",
                "title": "Split large.py",
                "size": "small",
                "item": "large.py",
                "evidence": "900 lines",
                "creation_reason": "The big refactoring landed",
                "ready": True,
            },
        )
    return run


# --- The 13 runs ------------------------------------------------------------------


def test_the_13_runs_have_the_right_results_and_causes(
    log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    beads = log.add_cases()
    found: dict[str, dict[str, Any]] = {}
    for key in ("files", "docs", "release"):
        assert log.command("log", log.job(key), "-f", "json") == 0
        answer = json.loads(capsys.readouterr().out)
        assert answer["cursor"] is None
        found |= runs_of(answer)

    stories = []
    for case, bead in beads.values():
        run = found[bead.id]
        assert run["state"] == case.verdict
        assert len(run["agents"]) == len(case.agents)
        cause = (run["cause"] or {}).get("text")
        if case.story == "fixed":
            # Its verdict stays, but the log says that the fix is in.
            assert cause == (LANDED if case.verdict == "interrupted" else None)
        elif case.story == "crashed":
            assert cause == CRASH
        elif case.story == "fell short":
            assert cause == SAID_DONE
        else:
            assert cause is not None
        stories.append(case.story)
        assert run["agents_finished_only"] == (case.task == "docs")
        # The name of a project is shown, never the key of its directory.
        assert PROJECT not in {item["item"] for item in run["items"]}
    assert Counter(stories) == {
        "fixed": 7,
        "no agent": 2,
        "fell short": 1,
        "crashed": 3,
    }


@pytest.mark.parametrize("width", [80, 110])
def test_the_text_fits_the_window_and_cuts_off_no_cause_or_id(
    log: LogWorld, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    beads = log.add_cases()
    texts = {}
    for key in ("files", "docs", "release"):
        assert log.command("log", log.job(key), width=width) == 0
        texts[key] = capsys.readouterr().out
    assert log.command("log", width=width) == 0
    everything = capsys.readouterr().out

    for text in (*texts.values(), everything):
        assert "\x1b" not in text
        assert max(map(cell_len, text.splitlines())) <= width
    for case, bead in beads.values():
        for text in (texts[case.task], everything):
            [line] = [
                row
                for row in text.splitlines()
                if row.endswith(bead.id) and "set aside" not in row
            ]
            assert case.verdict in line
            if case.task == "files":
                # A long path loses its start, never the file name.
                assert case.item.rpartition("/")[2] in line
    assert CRASH in texts["files"] and CRASH in texts["docs"]
    assert LANDED in texts["files"] and SAID_DONE in texts["release"]
    assert "TODAY  9 runs · 5 fixed · 1 missed · 3 interrupted" in texts["files"]
    # Only its agents are known to be done, so nothing calls such a run ok.
    assert "ok" not in texts["docs"].split() and "check still fails" in texts["docs"]
    assert "888 → 892 lines" in texts["files"] and "2nd try" in texts["files"]
    assert "reviewed" in texts["release"]
    assert "Standing log · today and yesterday · 3 tasks" in everything


def test_older_runs_come_page_by_page(
    log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    beads = log.add_cases()
    wanted = [bead.id for case, bead in beads.values() if case.task == "files"][::-1]
    task_id = beads["29r"][1].works_on.bead_id  # type: ignore[union-attr]
    seen: list[str] = []
    args: list[str] = []
    while True:
        assert log.command("log", task_id, "-n", "4", "-f", "json", *args) == 0
        answer = json.loads(capsys.readouterr().out)
        seen += runs_of(answer)
        if answer["cursor"] is None:
            break
        args = ["-b", answer["cursor"]]
    assert seen == wanted

    assert log.command("log", task_id, "-n", "4") == 0
    text = capsys.readouterr().out
    assert "… 5 more runs" in text
    assert f"Older runs: sase standing log {task_id} -b {wanted[3]}" in text
    assert log.command("log", task_id, "-b", wanted[-1]) == 0
    assert f"No run is older than {wanted[-1]}." in capsys.readouterr().out


# --- States -----------------------------------------------------------------------


def test_a_task_without_runs_and_one_that_the_check_passes(
    log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    task = log.standing.task()
    assert log.command("log", task.id) == 0
    text = capsys.readouterr().out
    assert "No runs yet." in text and "no check known on this machine" in text
    assert log.command("log") == 0
    text = capsys.readouterr().out
    assert "No run today or yesterday." in text
    assert "1 task had no run since yesterday." in text

    log.check()
    assert log.command("log", task.id) == 0
    assert "✓ true · 0 of 12 runs today · checked" in capsys.readouterr().out
    assert log.command() == 0
    text = capsys.readouterr().out
    assert "✓ true · checked" in text and "needs you" not in text


def test_a_paused_task_says_why_and_how_to_resume(
    log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    task = log.standing.task()
    with bead_event_origin("human"):
        log.standing.cancel.store.set_standing_pause(task.id, "Release freeze")
    for args in (("log", task.id), ()):
        assert log.command(*args) == 0
        text = capsys.readouterr().out
        assert "‖ paused since" in text
        assert f"Release freeze · sase standing resume {task.id}" in text
    assert log.command("log", task.id) == 0
    [event] = [
        line for line in capsys.readouterr().out.splitlines() if line.startswith("‖ ")
    ]
    assert "paused" in event and event.endswith("Release freeze")


def test_a_set_aside_item_says_until_when(
    log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    task = log.standing.task()
    for number in (1, 2):
        log.standing.past_run(task, number, "missed")
    log.check("large.py", status="skipped", reason=f"{task.id}: all are set aside")
    assert log.command() == 0
    text = capsys.readouterr().out
    assert "1 open · 1 needs you" in text
    assert "⊘ set aside until" in text and "◐◐" in text
    assert f"sase standing resume {task.id}" in text
    assert log.command("list", "-f", "json") == 0
    [row] = json.loads(capsys.readouterr().out)
    assert row["state"] == "set_aside" and row["until"]
    assert [aside["item"] for aside in row["set_aside"]] == ["large.py"]
    assert row["last_check"]["reason"] == "all are set aside"
    # Every field from before is still there.
    assert row.keys() >= {
        *("project", "key", "job", "id", "title", "state", "reason", "last_check")
    }
    assert row["last_check"].keys() >= {"at", "status", "summary", "findings_count"}


def test_a_request_waits_for_a_person(
    log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    task = log.standing.task()
    run = request(log, task)
    for args in (("log", task.id), ("log",)):
        assert log.command(*args) == 0
        text = capsys.readouterr().out
        assert "NOW" in text and "requested" in text and run.id in text
        assert "The big refactoring landed" in text
    assert log.command() == 0
    assert f"sase bead work {run.id}" in capsys.readouterr().out


def test_a_run_in_review_names_its_bead(
    log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    from sase.bead.model import BeadContribution, ContributionOutcome
    from sase.core.bead_mutation_facade import record_contribution

    task = log.standing.task()
    store = log.standing.cancel.store
    with bead_event_origin("bridge"):
        bead = store.create(
            "Repair the release",
            IssueType.TASK,
            size="small",
            task_type="bug",
            works_on=BeadWorksOn(bead_id=task.id, close="never"),
            creation_reason="A reviewed run",
        )
        store.update(bead.id, status="in_progress", assignee="helper")
    record_contribution(
        log.standing.beads_dir,
        bead.id,
        BeadContribution(agent="me.here.helper", outcome=ContributionOutcome.DONE),
    )
    for args in (("log", task.id), ()):
        assert log.command(*args) == 0
        text = capsys.readouterr().out
        assert "◈ in review" in text
        assert "Waits for your review: Repair the release" in text
        assert f"sase bead show {bead.id}" in text


def test_a_closed_task_and_a_machine_without_the_job_still_have_a_log(
    log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    beads = log.add_cases()
    task_id = beads["1bj"][1].works_on.bead_id  # type: ignore[union-attr]
    log.install()
    assert log.command("log", task_id) == 0
    text = capsys.readouterr().out
    assert "no check known on this machine" in text
    assert "2 runs today" in text and SAID_DONE in text

    log.standing.cancel.store.close([task_id], reason="retired")
    assert log.command("log", task_id) == 0
    text = capsys.readouterr().out
    assert "× closed" in text and SAID_DONE in text


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (("nope",), "No standing task or job is called nope"),
        (("-b", "store-1"), "Name a standing task with --before"),
        (("{task}", "-n", "0"), "--limit must be at least 1"),
        (("{task}", "-b", "store-99"), "store-99 is not a run on"),
        (("-P", "nowhere"), "No standing task in nowhere"),
        (("files-docs",), "has no standing task yet. Run sase standing new"),
    ],
)
def test_what_cannot_be_shown_is_an_error(
    log: LogWorld,
    capsys: pytest.CaptureFixture[str],
    args: tuple[str, ...],
    says: str,
) -> None:
    task = log.standing.task()
    log.install("file-size", "docs")
    assert log.command("log", *(arg.format(task=task.id) for arg in args)) == 1
    assert says in capsys.readouterr().err


def test_a_store_that_cannot_be_read_does_not_hide_the_others(
    log: LogWorld,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.axe import standing_inventory

    task = log.standing.task()
    log.standing.past_run(task, 1, "fixed")
    [store] = standing_inventory.enabled_project_store_snapshots()
    broken = replace(
        store,
        origin=replace(store.origin, project_key="beta", project_label="Beta"),
        unavailable_reason="the store is corrupt",
    )
    monkeypatch.setattr(
        standing_inventory, "enabled_project_store_snapshots", lambda: (broken, store)
    )
    assert log.command("log") == 0
    text = capsys.readouterr().out
    assert "! Beta: the store is corrupt" in text and "TODAY  1 run · 1 fixed" in text
    assert log.command() == 0
    assert "! unavailable  Beta" in capsys.readouterr().out


# --- The last check ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "answer", "reason"),
    [
        ({}, "true", ""),
        ({"result": None}, "true", ""),
        ({"status": "skipped", "result": None, "reason": "57 of 100"}, "not_due", "57 of 100"),
        ({"result": {"status": "undecided", "reason": "too early"}}, "unknown", "too early"),
        ({"status": "timeout", "error": "timed out\nmore"}, "error", "timed out"),
        (
            {"status": "skipped", "result": {"status": "ok", "proposed_launches": [{}]},
             "reason": "store-1: daily run limit reached"},
            "false",
            "daily run limit reached",
        ),
        # The agents failed, but the check itself worked.
        (
            {"status": "action_failed", "result": {"status": "ok", "proposed_launches": [{}]},
             "launches": [{}], "error": "agent split ended as failed"},
            "false",
            "",
        ),
        # The check worked, but the job could not start anybody.
        ({"status": "action_failed", "error": "no review plugin"}, "error", "no review plugin"),
    ],
)  # fmt: skip
def test_each_job_run_gives_one_answer(
    log: LogWorld, fields: dict[str, Any], answer: str, reason: str
) -> None:
    log.check(**fields)
    check = last_check(ROUTINE, JOB, PROJECT)
    assert check is not None
    assert (check.answer, check.reason) == (answer, reason)
    assert check.items == ((PROJECT,) if answer == "false" else ())


@pytest.mark.parametrize(
    "held",
    [
        {"status": "skipped", "reason": "store-1: a run is already open"},
        {"status": "skipped", "reason": "store-1: store-2 has no verdict yet"},
        {"status": "skipped", "result": None, "skip_reason": "inhibited"},
        {"status": "skipped", "result": None, "reason": "inhibited by active agent x"},
        {"status": "running", "result": None},
        {"source": "manual"},
        {"dry_run": True},
    ],
)
def test_a_tick_that_was_held_back_is_no_check(
    log: LogWorld, held: dict[str, Any]
) -> None:
    log.check("large.py")
    log.check("other.py", **held)
    check = last_check(ROUTINE, JOB, PROJECT)
    assert check is not None and check.items == ("large.py",)


def test_a_check_that_launched_has_the_time_of_the_check(log: LogWorld) -> None:
    log.check(
        "large.py",
        status="launched",
        started_at="2026-12-28T12:00:00Z",
        finished_at="2026-12-28T18:00:00Z",
        launches=[{}],
    )
    check = last_check(ROUTINE, JOB, PROJECT)
    assert check is not None and check.at == "2026-12-28T12:00:00Z"


def test_a_skip_by_a_guard_is_recorded_as_one(log: LogWorld) -> None:
    from datetime import UTC, datetime

    from sase.axe.chop_policy import ChopPreflight
    from sase.axe.chop_runner_policy import record_preflight_outcome

    for run_id, provider in (("1", "git.commits_since"), ("2", "agent_clans")):
        record_preflight_outcome(
            lumberjack_name=ROUTINE,
            chop_name=JOB,
            run_id=run_id,
            started_at=datetime.now(UTC),
            source="scheduled",
            started_by=None,
            preflight=ChopPreflight("skip", f"said {run_id}", {"provider": provider}),
            chop_verbose=False,
        )
    found = [state.read_chop_run(ROUTINE, JOB, run_id) for run_id in ("1", "2")]
    assert [run and run.skip_reason for run in found] == ["trigger", "inhibited"]
    check = last_check(ROUTINE, JOB, PROJECT)
    assert check is not None and (check.answer, check.reason) == ("not_due", "said 1")


# --- The open run and its agents --------------------------------------------------


def _open(log: LogWorld) -> dict[str, Any]:
    [entry] = standing_entries()
    source = source_of(entry)
    assert source is not None
    [run] = standing_log([source], "task")["now"]
    return run


def test_an_open_run_shows_who_works_on_it(
    agents: AgentWorld, log: LogWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    agents.standing.task()
    run = agents.launch()
    shown = _open(log)
    assert shown["run_id"] == run.id and shown["state"] == "running"
    [agent] = shown["agents"]
    assert agent["agent"].endswith("split") and agent["state"] == "working"

    agents.end("split")
    # Its agent is done, but no tick has judged it yet.
    assert _open(log)["state"] == "checking"
    agents.standing.reports(status="undecided", reason="too early to tell")
    agents.settle()
    shown = _open(log)
    assert shown["state"] == "checking"
    assert shown["waits_for"] == ["too early to tell"]
    assert log.command("log", "files") == 0
    text = capsys.readouterr().out
    assert "◔ checking" in text and "too early to tell" in text


@pytest.mark.parametrize(
    ("undecided", "hours", "overdue"),
    [(False, 5, False), (False, 7, True), (True, 7, False), (True, 49, True)],
)
def test_a_run_without_a_verdict_needs_you_once_sase_has_said_so(
    agents: AgentWorld, log: LogWorld, undecided: bool, hours: int, overdue: bool
) -> None:
    agents.standing.task()
    agents.launch()
    agents.end("split")
    status = "undecided" if undecided else "check_error"
    agents.standing.reports(status=status, reason="nobody knows")
    agents.settle()
    agents.make_older(hours)
    [entry] = standing_entries()
    source = source_of(entry)
    assert source is not None
    [task] = standing_log([source], "summary")["tasks"]
    assert [need["kind"] for need in task["needs_you"]] == (
        ["overdue"] if overdue else []
    )


# --- One run ----------------------------------------------------------------------


@pytest.fixture
def show(
    log: LogWorld,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Callable[..., str]:
    """Return what ``sase bead show`` prints about one bead."""
    isolate_bead_store_resolution(monkeypatch, log.standing.beads_dir.parents[1])

    def show(bead_id: str, *args: str) -> str:
        capsys.readouterr()
        bead_cli.handle_bead_show(parse_sase_args(["bead", "show", bead_id, *args]))
        return capsys.readouterr().out

    return show


def test_a_run_lists_its_agents_in_place_of_its_followers(
    log: LogWorld, show: Callable[..., str]
) -> None:
    beads = log.add_cases()
    crashed = show(beads["29x"][1].id)
    assert "AGENTS (1)   1 failed" in crashed and CRASH in crashed
    assert "FOLLOWERS" not in crashed
    shown = json.loads(show(beads["29x"][1].id, "-f", "json"))
    assert [agent["state"] for agent in shown["agents"]] == ["failed"]
    assert shown["cause"]["text"] == CRASH and "followers" not in shown

    # The agent of a reviewed run owns its bead, so it is no follower.
    reviewed = beads["1bj"][1]
    with bead_event_origin("bridge"):
        log.standing.cancel.store.update(reviewed.id, assignee="1bj.0")
    missed = show(reviewed.id)
    assert "FOLLOWERS" not in missed
    assert "AGENTS (1)   1 done" in missed
    assert f"Why: {SAID_DONE}" in missed
    # The launch failed before there was any agent.
    assert "AGENTS (0)" in show(beads["29r"][1].id)


def test_a_standing_task_leads_to_its_log(
    log: LogWorld, show: Callable[..., str]
) -> None:
    task = log.standing.task()
    log.standing.past_run(task, 1, "fixed")
    shown = show(task.id)
    assert "RUNS · 1 total" in shown and f"→ sase standing log {task.id}" in shown
    assert "AGENTS" not in shown


def test_a_run_that_folds_still_has_an_entry(log: LogWorld) -> None:
    from sase.core.bead_mutation_facade import settle_standing_run, start_standing_run

    task = log.standing.task()
    ids = []
    with bead_event_origin("host"):
        for month in range(1, 7):
            at = f"2026-{month:02}-01T12:00:00Z"
            run, _ = start_standing_run(
                log.standing.beads_dir,
                {
                    "standing_id": task.id,
                    "external_ref": f"job-run:{ROUTINE}/{JOB}/{month}",
                    "title": "Split large.py",
                    "size": "small",
                    "item": "large.py",
                    "evidence": "900 lines",
                    "now": at,
                },
            )
            settle_standing_run(
                log.standing.beads_dir,
                run.id,
                {
                    "verdict": "fixed",
                    "summary": "no longer found",
                    "verify": "Check again",
                    "no_evidence": "A test",
                    "now": at,
                },
            )
            ids.append(run.id)
    source = source_of(standing_entries()[0])
    assert source is not None
    found = [run_entry(source, run_id) for run_id in ids]
    assert [run and run["run_id"] for run in found] == ids
    assert run_entry(source, "store-99") is None
    assert LABEL == source.project_name


@pytest.mark.parametrize("count", [3, 20])
def test_a_list_gets_every_state_and_the_newest_runs_as_the_log_has_them(
    log: LogWorld, count: int
) -> None:
    beads = log.add_cases()
    sources = [source for source in map(source_of, standing_entries()) if source]

    overviews = standing_overviews(sources, count)

    assert [overview.summary for overview in overviews] == [
        standing_log([source], "task")["tasks"][0] for source in sources
    ]
    for source, overview in zip(sources, overviews, strict=True):
        runs = [bead for _, bead in beads.values() if bead.works_on]
        mine = [run.id for run in runs if run.works_on.bead_id == source.task.id]
        assert len(overview.runs) >= min(count, len(mine))
        for run_id, run in overview.runs.items():
            entry = run_entry(source, run_id)
            assert entry is not None
            for key in ("state", "items", "agents", "cause"):
                assert run[key] == entry[key]
    # Without a number, only the states are read.
    assert not any(overview.runs for overview in standing_overviews(sources))
