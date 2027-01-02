"""Join enabled projects' standing beads with jobs and local scheduler history."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from sase.axe.config import ChopConfig, load_axe_config
from sase.axe.standing_check import findings_of
from sase.axe.state import ChopRunEntry, read_chop_run, read_chop_run_index
from sase.bead.cross_project import (
    AmbiguousBeadProjectError,
    BeadStoreSnapshot,
    enabled_project_store_snapshots,
    origin_for_project_ref,
)
from sase.bead.model import Issue
from sase.bead_time_presentation import bead_age_label
from sase.core.bead_read_facade import list_issue_page


type CheckAnswer = Literal["true", "false", "not_due", "unknown", "error"]

#: Job run statuses that say the check itself didn't work.
_BROKEN = frozenset({"failure", "timeout", "missing_script", "check_error"})
#: What the reason of a tick says that found the last run unfinished.
_HELD_BACK = (
    "a run is already open",
    "the last run is still in review",
    "has no verdict yet",
    "another start for this standing task is under way",
)


@dataclass(frozen=True)
class StandingJobHere:
    """What names a job in this machine's records, and its limit."""

    routine: str
    instance: str
    per_day: int


@dataclass(frozen=True)
class StandingJob:
    store: BeadStoreSnapshot
    routine: str
    name: str
    instance: str
    key: str
    per_day: int

    @property
    def label(self) -> str:
        return f"{self.routine}/{self.name}"

    @property
    def here(self) -> StandingJobHere:
        return StandingJobHere(self.routine, self.instance, self.per_day)

    def last_check(self) -> LastCheck | None:
        return last_check(self.routine, self.instance, self.store.origin.project_key)


@dataclass(frozen=True)
class LastCheck:
    """The newest scheduled check that gave an answer."""

    at: str
    status: str
    summary: str
    findings_count: int | None
    answer: CheckAnswer
    items: tuple[str, ...] = ()
    """Everything that is false now."""

    reason: str = ""
    """One line: why the check can't tell or wasn't due, or why no run started."""


def configured_jobs(stores: tuple[BeadStoreSnapshot, ...]) -> list[StandingJob]:
    """Keep the base job name for people and the expanded name for local records."""
    by_ref = {ref.casefold(): store for store in stores for ref in store.project_refs}
    jobs = []
    for routine in load_axe_config().lumberjacks.values():
        for job in routine.chops:
            if not job.enabled or not job.standing:
                continue
            store = by_ref.get(str(job.target.get("project", "")).casefold())
            if store is not None:
                jobs.append(
                    StandingJob(
                        store,
                        routine.name,
                        job.base_name or job.name,
                        job.name,
                        job.standing,
                        job.runs.per_day,
                    )
                )
    return jobs


def matching_jobs(
    jobs: list[StandingJob], name: str | None, project: str | None
) -> list[StandingJob]:
    """Keep the jobs that a person means by a job name and a project."""
    return [
        job
        for job in jobs
        if (not name or name in {job.label, job.name, job.instance})
        and (
            not project
            or project.casefold() in {ref.casefold() for ref in job.store.project_refs}
        )
    ]


def check_label(check: LastCheck | None) -> str:
    if check is None:
        return "No scheduled check recorded on this machine"
    age = bead_age_label(check.at)
    when = f"{age} ago" if age and age != "now" else age or check.at
    return " · ".join(filter(None, (check.status, check.summary, when)))


def last_check(routine: str, instance: str, project: str) -> LastCheck | None:
    """Return the newest scheduled check that gave an answer about *project*.

    Manual checks and dry runs don't count, and neither does a tick that
    something held back, such as an open run.
    """
    for run_id in read_chop_run_index(routine, instance):
        run = read_chop_run(routine, instance, run_id)
        if run is None or run.source != "scheduled" or run.dry_run:
            continue
        if (check := _check_of(run, project)) is not None:
            return check
    return None


def _check_of(run: ChopRunEntry, project: str) -> LastCheck | None:
    """Return what one scheduled job run said, or ``None`` if it didn't look."""
    result = run.result if isinstance(run.result, dict) else None
    said = run.reason or (result or {}).get("reason")
    items: list[str] = []
    answer: CheckAnswer
    if run.status == "running":
        return None
    if run.status in _BROKEN or (run.status == "action_failed" and not run.launches):
        answer = "error"
        # The reason of a failed check is a bare code, and its headline isn't.
        said = (_headline(result or {}) if run.status == "check_error" else "") or (
            run.error or said
        )
    elif result is None:
        if run.status == "skipped":
            if run.skip_reason == "inhibited" or (
                # Older records don't tell a guard from a trigger.
                run.skip_reason is None and (said or "").startswith("inhibited by ")
            ):
                return None
            answer = "not_due"
        else:
            # A script that reports nothing has nothing to complain about.
            answer = "true"
    elif result.get("status") == "undecided":
        answer = "unknown"
    else:
        if run.status == "skipped" and any(text in (said or "") for text in _HELD_BACK):
            return None
        proposed = len(result.get("proposed_launches") or ()) or len(run.proposals)
        found = findings_of(result, project=project, proposed=proposed)
        items = [str(finding.get("item", "")) for finding in found]
        answer = "false" if items else "true"
        if items and run.status == "skipped":
            # It names the standing task first, which every reader knows.
            said = re.sub(r"^\S+: ", "", said or "")
    reason = " ".join(str(said or "").splitlines()[:1])
    return LastCheck(
        # The end of a job run with agents is when the last of them ended.
        at=run.started_at if run.launches else run.finished_at or run.started_at,
        status=run.status,
        summary=_summary(run, result or {}) or reason,
        findings_count=_findings_count(result),
        answer=answer,
        items=tuple(items),
        reason=reason,
    )


def _findings_count(result: Mapping[str, Any] | None) -> int | None:
    findings = (result or {}).get("findings")
    return len(findings) if isinstance(findings, list) else None


def _summary(run: ChopRunEntry, result: Mapping[str, Any]) -> str:
    """Return what the check said in one line, with the evidence it found."""
    if run.status == "check_error" and (headline := _headline(result)):
        return headline
    findings = result.get("findings")
    if isinstance(findings, list) and not run.error:
        found = ", ".join(
            f"{item.get('item', '')} {item.get('evidence', '')}".strip()
            for item in findings
            if isinstance(item, dict)
        )
        if found:
            return found
    return str(
        run.error or run.reason or result.get("reason") or result.get("summary") or ""
    )


def _headline(result: Mapping[str, Any]) -> str:
    """Return the first headline of a job's report, or an empty string."""
    report = result.get("report")
    blocks = report.get("blocks") if isinstance(report, dict) else None
    for block in blocks if isinstance(blocks, list) else ():
        if isinstance(block, dict) and block.get("kind") == "headline":
            return str(block.get("text") or "")
    return ""


@dataclass(frozen=True)
class StandingEntry:
    """A standing task, the job that keeps it true, or both."""

    store: BeadStoreSnapshot
    key: str
    job: StandingJob | None = None
    task: Issue | None = None
    unavailable: str = ""
    """Why the project's bead store can't be read."""


def standing_entries() -> list[StandingEntry]:
    """Join the standing tasks of every enabled project with the jobs here."""
    stores = enabled_project_store_snapshots()
    jobs = configured_jobs(stores)
    return [
        entry
        for store in stores
        for entry in _project_entries(
            store, [job for job in jobs if job.store == store]
        )
    ]


def _project_entries(
    store: BeadStoreSnapshot, jobs: list[StandingJob]
) -> list[StandingEntry]:
    path = store.origin.beads_dir
    unavailable = store.unavailable_reason or ""
    tasks: dict[str, Issue] = {}
    if path is not None and not unavailable:
        try:
            _, beads = list_issue_page(path, task_types=["standing"])
            tasks = {
                bead.external_ref.removeprefix("standing:"): bead for bead in beads
            }
        except (ValueError, OSError, RuntimeError) as exc:
            unavailable = str(exc)
    if path is None and jobs:
        unavailable = unavailable or "No local bead store"
    keys: list[tuple[str, StandingJob | None]] = [(job.key, job) for job in jobs]
    keys.extend((key, None) for key in tasks.keys() - {job.key for job in jobs})
    if unavailable and not keys and path is not None:
        keys = [("", None)]
    return [
        StandingEntry(store, key, job, tasks.get(key), unavailable) for key, job in keys
    ]


def job_of(project: str, key: str) -> StandingJobHere | None:
    """Return the job on this machine that keeps *key* of *project* true.

    Unlike :func:`standing_entries`, this reads no bead store.
    """
    for routine in load_axe_config().lumberjacks.values():
        for job in routine.chops:
            if job.enabled and job.standing == key and _targets(job, project):
                return StandingJobHere(routine.name, job.name, job.runs.per_day)
    return None


def _targets(job: ChopConfig, project: str) -> bool:
    target = str(job.target.get("project", ""))
    if not target or target == project:
        return bool(target)
    try:
        origin = origin_for_project_ref(target)
    except AmbiguousBeadProjectError:
        return False
    return origin is not None and origin.project_key == project


__all__ = [
    "LastCheck",
    "StandingEntry",
    "StandingJob",
    "StandingJobHere",
    "check_label",
    "configured_jobs",
    "job_of",
    "last_check",
    "matching_jobs",
    "standing_entries",
]
