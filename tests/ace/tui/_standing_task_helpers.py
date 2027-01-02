"""A paused, a set-aside, a running and a true standing task for Beads pane tests."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from sase.ace.tui.widgets.artifacts.beads_data import BeadsSnapshot
from sase.ace.tui.widgets.artifacts.beads_data_models import (
    ProjectBead,
    StandingAgent,
    StandingFacts,
)
from sase.ace.tui.widgets.artifacts.beads_standing import group_standing_runs
from sase.bead.model import (
    BeadReturn,
    BeadWorksOn,
    Issue,
    IssueType,
    PhaseSize,
    Resolution,
    ReturnOutcome,
    Status,
)
from tests.ace.tui._artifacts_beads_helpers import snapshot


def standing_issue(bead_id: str, title: str, **fields: str) -> Issue:
    return Issue(
        bead_id,
        title,
        issue_type=IssueType.TASK,
        task_type="standing",
        task_type_fields=fields,
        size=PhaseSize.SMALL,
        external_ref=f"standing:{bead_id}",
        created_at="2026-07-01T09:00:00Z",
        updated_at="2026-07-01T09:00:00Z",
    )


def run_issue(standing_id: str, number: int, *, verdict: str = "") -> Issue:
    """Return run *number*, one per hour. One without a *verdict* is active."""
    created = f"2026-07-{6 + number // 24:02d}T{number % 24:02d}"
    run = Issue(
        f"{standing_id}r{number}",
        f"Split file_{number}.py",
        issue_type=IssueType.TASK,
        task_type="run",
        task_type_fields={"item": f"file_{number}.py", "evidence": "737 lines"},
        works_on=BeadWorksOn(standing_id, "never"),
        created_at=f"{created}:00:00Z",
    )
    if not verdict:
        return run
    ended = f"{created}:30:00Z"
    fixed = verdict == "fixed"
    return replace(
        run,
        status=Status.CLOSED,
        resolution=Resolution.DONE,
        closed_at=ended,
        task_type_fields={**run.task_type_fields, "verdict": verdict},
        return_record=BeadReturn(
            ReturnOutcome.DONE if fixed else ReturnOutcome.PARTIAL,
            "715 → 402 lines" if fixed else "still 739 lines",
            "Count the lines",
            "axe",
            ended,
            no_evidence="A fixture",
        ),
    )


def _agent(name: str, state: str, **fields: Any) -> dict[str, Any]:
    return {
        "agent": name,
        "state": state,
        "model": "opus",
        "started_at": None,
        "finished_at": None,
        "seconds": 1500,
        "tries": 1,
        "summary": None,
        "refs": [],
        "more_refs": 0,
        "cause": None,
        **fields,
    }


_CRASH = {
    "kind": "crashed_before_reply",
    "text": "SASE crashed before the agent replied",
    "detail": None,
}


def _logged(run: Issue) -> dict[str, Any]:
    """Return what the log says about *run*, with one agent named after it."""
    number = run.id.rpartition("r")[2]
    verdict = run.task_type_fields.get("verdict")
    if verdict is None:
        agent = _agent(f"split-{number}", "working")
    elif verdict == "fixed":
        agent = _agent(
            f"split-{number}",
            "done",
            seconds=6660,
            summary=f"split file_{number}.py by topic",
            refs=["stitch:alpha@19a725486e"],
        )
    else:
        agent = _agent(f"split-{number}", "failed", seconds=35, cause=_CRASH)
    missed = verdict == "missed"
    return {
        "run_id": run.id,
        "title": run.title,
        "state": verdict or "running",
        "items": [
            {
                "item": f"src/file_{number}.py",
                "before": "737 lines",
                "after": "739 lines" if missed else None,
                "gone": None if verdict is None else not missed,
            }
        ],
        "agents_finished_only": False,
        "agents": [agent],
        "cause": agent["cause"],
        "waits_for": [],
    }


def standing_facts(
    runs: Iterable[Issue] = (), *, state: str = "open", **summary: Any
) -> StandingFacts:
    """Return what the log says about a task in *state* with *runs*, newest first."""
    logged = {run.id: _logged(run) for run in tuple(runs)[:20]}
    results = [
        {"run_id": run_id, "state": run["state"]} for run_id, run in logged.items()
    ]
    return StandingFacts(
        {
            "state": state,
            "reason": None,
            "since": None,
            "until": None,
            "run_id": None,
            "checked": None,
            "results": results[:10][::-1],
            "needs_you": [],
            **summary,
        },
        logged,
        {
            run_id: tuple(
                StandingAgent(agent["agent"], agent) for agent in run["agents"]
            )
            for run_id, run in logged.items()
        },
    )


def standing_snapshot(tmp_path: Path, *, ended_runs: int = 22) -> BeadsSnapshot:
    """Return the shared fixture plus four standing tasks and their runs."""
    base = snapshot(tmp_path)
    runs = [
        run_issue("alpha-s1", ended_runs),
        *(
            run_issue("alpha-s1", number, verdict="fixed" if number % 3 else "missed")
            for number in reversed(range(ended_runs))
        ),
    ]
    missed = [run_issue("alpha-s4", number, verdict="missed") for number in (1, 0)]
    issues = [
        standing_issue("alpha-s1", "Python files stay within 700 lines"),
        standing_issue(
            "alpha-s2",
            "The daily release keeps landing",
            paused_at="2026-07-06T12:00:00Z",
            paused_reason="3 misses in a row",
        ),
        standing_issue("alpha-s3", "Docs match the code"),
        standing_issue("alpha-s4", "Every page has a description"),
        *runs,
        *missed,
    ]
    pause = "3 misses in a row"
    crash = "SASE crashed in both tries"
    facts = {
        ("alpha", "alpha-s1"): standing_facts(
            runs, state="running", since=runs[0].created_at, run_id=runs[0].id
        ),
        ("alpha", "alpha-s2"): standing_facts(
            state="paused",
            reason=pause,
            since="2026-07-06T12:00:00Z",
            needs_you=[{"kind": "paused", "reason": pause, "command": "resume"}],
        ),
        ("alpha", "alpha-s3"): standing_facts(
            state="true",
            checked={"at": "2026-07-06T13:46:00Z", "answer": "true", "items": []},
        ),
        ("alpha", "alpha-s4"): standing_facts(
            missed,
            state="set_aside",
            reason=crash,
            until="2026-07-13T12:00:00Z",
            needs_you=[{"kind": "set_aside", "reason": crash, "command": "resume"}],
        ),
    }
    tasks = (*base.tasks, *(ProjectBead("alpha", issue) for issue in issues))
    return replace(
        base,
        tasks=tasks,
        standing=group_standing_runs(tasks, facts, {"alpha": "Alpha"}),
    )
