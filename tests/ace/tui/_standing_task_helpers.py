"""A paused, a running and a quiet standing task for Beads pane tests."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from sase.ace.tui.widgets.artifacts.beads_data import BeadsSnapshot
from sase.ace.tui.widgets.artifacts.beads_data_models import ProjectBead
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


def standing_snapshot(tmp_path: Path, *, ended_runs: int = 22) -> BeadsSnapshot:
    """Return the shared fixture plus three standing tasks and their runs."""
    base = snapshot(tmp_path)
    issues = [
        standing_issue("alpha-s1", "Python files stay within 700 lines"),
        standing_issue(
            "alpha-s2",
            "The daily release keeps landing",
            paused_at="2026-07-06T12:00:00Z",
            paused_reason="3 misses in a row",
        ),
        standing_issue("alpha-s3", "Docs match the code"),
        run_issue("alpha-s1", ended_runs),
        *(
            run_issue("alpha-s1", number, verdict="fixed" if number % 3 else "missed")
            for number in range(ended_runs)
        ),
    ]
    tasks = (*base.tasks, *(ProjectBead("alpha", issue) for issue in issues))
    return replace(base, tasks=tasks, standing=group_standing_runs(tasks))
