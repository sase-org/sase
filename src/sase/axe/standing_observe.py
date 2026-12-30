"""What a standing task would have done, for a job that only observes.

With ``runs.observe`` a job launches as if there were no standing task. This
writes one line per scheduled tick with the decision that the task would have
made, and one per ended launch with the verdict that it would have given. The
lines are also the run history for the next decision. Only launches that the
task would have allowed count in it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sase.core.atomic_json import write_text_atomic

from . import state
from .chop_runner_types import ChopRunOutcome
from .config import ChopConfig
from .standing_agents import RunEnd
from .standing_check import findings_of, proposed_items
from .standing_open_run import OpenRun
from .standing_store import (
    HISTORY_DAYS,
    standing_project,
    start_decision,
    verdict_decision,
)

#: Two weeks of a job that runs every ten minutes, twice over.
_MAX_LINES = 4_000

#: How a job run that tried to launch agents ends its tick.
_LAUNCHING = frozenset({"launched", "action_failed"})


@dataclass(frozen=True)
class _ObservedDifference:
    """One point where the standing task would have done something else."""

    at: str
    run_id: str
    today: str
    standing: str
    reason: str


def observe_tick(
    lumberjack_name: str, chop: ChopConfig, outcome: ChopRunOutcome
) -> None:
    """Record what the standing task would have done instead of *outcome*."""
    assert chop.standing is not None
    now = datetime.now(UTC).isoformat()
    record: dict[str, Any] = {
        "kind": "tick",
        "at": now,
        "run_id": outcome.run_id or "",
        "launched": outcome.status in _LAUNCHING,
        "would_start": False,
        "reason": str(outcome.reason or outcome.error or outcome.status),
    }
    if outcome.status not in _LAUNCHING or outcome.run_id is None:
        # The task has a say only once the job wants to launch something.
        _append(lumberjack_name, chop.name, record)
        return
    project = standing_project(chop.target)
    result = outcome.result or {}
    items = _accepted_items(outcome)
    findings = findings_of(result, project=project, proposed=len(items))
    decision = start_decision(
        _history(read_observed(lumberjack_name, chop.name)),
        policy=chop.runs,
        findings=findings,
        proposed_items=proposed_items(result, items),
    )
    record.update(
        would_start=decision["may_start"],
        reason=decision["reason"],
        items=decision["items"],
        skipped=[
            item for item in items if item is not None and item not in decision["items"]
        ],
        set_aside=decision["set_aside"],
        started_today=decision["started_today"],
    )
    _append(lumberjack_name, chop.name, record)
    chosen = decision["items"] or [item for item in items if item is not None]
    worked_on = [item for item in findings if item["item"] in chosen]
    if not worked_on and chosen:
        worked_on = [{"item": item, "evidence": ""} for item in dict.fromkeys(chosen)]
    run = OpenRun(
        routine=lumberjack_name,
        job=chop.name,
        run_id=outcome.run_id,
        started_at=now,
        project=project,
        key=chop.standing,
        findings=worked_on or findings,
        observe=True,
    )
    entry = state.read_chop_run(lumberjack_name, chop.name, outcome.run_id)
    if entry is not None and entry.status == "launched":
        run.save()
    else:
        # The task's own run would have ended the same way, with no agent.
        observe_end(run, "interrupted", findings, today=outcome.status)


def observe_end(
    run: OpenRun, end: RunEnd, findings: list[dict[str, Any]], *, today: str
) -> None:
    """Record the verdict on an ended launch. *today* is how its job run ended."""
    earlier = [
        record
        for record in read_observed(run.routine, run.job)
        if record["run_id"] != run.run_id
    ]
    decision = verdict_decision(
        _history(earlier), items=run.items, end=end, findings=findings
    )
    _append(
        run.routine,
        run.job,
        {
            "kind": "end",
            "at": datetime.now(UTC).isoformat(),
            "run_id": run.run_id,
            "today": today,
            "items": run.items,
            "verdict": decision["verdict"],
            "missed_items": decision["missed_items"],
            "newly_set_aside": decision["newly_set_aside"],
            "pause": decision["pause"],
            "reason": decision["reason"],
        },
    )


def read_observed(lumberjack_name: str, chop_name: str) -> list[dict[str, Any]]:
    """Return the job's records, oldest first. A torn line is left out."""
    try:
        lines = _path(lumberjack_name, chop_name).read_text("utf-8").splitlines()
    except FileNotFoundError:
        return []
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and {"kind", "at", "run_id"} <= record.keys():
            records.append(record)
    return records


def observed_differences(
    lumberjack_name: str, chop_name: str
) -> list[_ObservedDifference]:
    """Return where the standing task would not have done what the job did."""
    differences = []
    for record in read_observed(lumberjack_name, chop_name):
        today = standing = ""
        if record["kind"] == "tick" and record["launched"]:
            if not record["would_start"]:
                today, standing = "launched", "starts nothing"
            elif record.get("skipped"):
                today = "launched"
                standing = f"leaves out {', '.join(record['skipped'])}"
        elif record["kind"] == "end":
            succeeded = record["today"] == "action_succeeded"
            if succeeded != (record["verdict"] in ("fixed", "already_true")):
                today, standing = record["today"], str(record["verdict"])
        if standing:
            differences.append(
                _ObservedDifference(
                    record["at"], record["run_id"], today, standing, record["reason"]
                )
            )
    return differences


def _accepted_items(outcome: ChopRunOutcome) -> list[str | None]:
    """Return the item of each proposal that the job really launched for."""
    proposed = (outcome.result or {}).get("proposed_launches") or []
    accepted = {
        preview["index"]
        for preview in outcome.proposals
        if preview.get("skip_reason") is None
    }
    return [
        proposal.get("item")
        for index, proposal in enumerate(proposed)
        if index in accepted
    ]


def _history(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the runs that the task would have started, for the core."""
    since = (datetime.now(UTC) - timedelta(days=HISTORY_DAYS)).isoformat()
    ends = {record["run_id"]: record for record in records if record["kind"] == "end"}
    history = []
    for record in records:
        if (
            record["kind"] != "tick"
            or not (record["launched"] and record["would_start"])
            or record["at"] < since
        ):
            continue
        end: Mapping[str, Any] | None = ends.get(record["run_id"])
        if end is None:
            history.append({"state": "open", "started_at": record["at"]})
            continue
        missed = end["missed_items"]
        history.append(
            {
                "state": "settled",
                "started_at": record["at"],
                "ended_at": end["at"],
                "verdict": end["verdict"],
                "items": end["items"],
                **({"missed_items": missed} if missed else {}),
            }
        )
    return history


def _path(lumberjack_name: str, chop_name: str) -> Path:
    job_dir = state.chop_runs_dir(lumberjack_name, chop_name).parent
    return job_dir / "standing_observe.jsonl"


def _append(lumberjack_name: str, chop_name: str, record: dict[str, Any]) -> None:
    """Add one line, and drop the oldest ones once there are far too many."""
    path = _path(lumberjack_name, chop_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record) + "\n")
    lines = path.read_text("utf-8").splitlines(keepends=True)
    if len(lines) > _MAX_LINES + _MAX_LINES // 4:
        write_text_atomic(path, "".join(lines[-_MAX_LINES:]))


__all__ = [
    "observe_end",
    "observe_tick",
    "observed_differences",
    "read_observed",
]
