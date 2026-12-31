"""Join enabled projects' standing beads with jobs and local scheduler history."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sase.axe.config import load_axe_config
from sase.axe.standing_open_run import open_runs
from sase.axe.state import read_chop_run, read_chop_run_index
from sase.bead.cross_project import BeadStoreSnapshot, enabled_project_store_snapshots
from sase.bead.model import Issue
from sase.bead.standing import standing_activity
from sase.bead_time_presentation import bead_age_label
from sase.core.bead_read_facade import list_issue_page


@dataclass(frozen=True)
class StandingJob:
    store: BeadStoreSnapshot
    routine: str
    name: str
    instance: str
    key: str

    @property
    def label(self) -> str:
        return f"{self.routine}/{self.name}"


@dataclass(frozen=True)
class LastCheck:
    at: str
    status: str
    summary: str
    findings_count: int | None


@dataclass(frozen=True)
class _StandingRow:
    project: str
    key: str
    job: str | None
    id: str | None
    title: str | None
    state: str
    reason: str
    last_check: LastCheck | None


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


def last_check(job: StandingJob) -> LastCheck | None:
    return last_scheduled_check(job.routine, job.instance)


def last_scheduled_check(routine: str, instance: str) -> LastCheck | None:
    """Use only local scheduled records. Manual checks and dry runs are separate."""
    for run_id in read_chop_run_index(routine, instance):
        run = read_chop_run(routine, instance, run_id)
        if run is None or run.source != "scheduled" or run.dry_run:
            continue
        result = run.result if isinstance(run.result, dict) else {}
        summary = (
            run.error or run.reason or result.get("reason") or result.get("summary")
        )
        if run.status == "check_error":
            # The reason is a bare code, and the job's headline says what is wrong.
            summary = _headline(result) or summary
        findings = result.get("findings")
        if isinstance(findings, list) and findings and not run.error:
            summary = (
                ", ".join(
                    f"{item.get('item', '')} {item.get('evidence', '')}".strip()
                    for item in findings
                    if isinstance(item, dict)
                )
                or summary
            )
        return LastCheck(
            run.finished_at or run.started_at,
            run.status,
            str(summary or ""),
            len(findings) if isinstance(findings, list) else None,
        )
    return None


def _headline(result: Mapping[str, Any]) -> str:
    """Return the first headline of a job's report, or an empty string."""
    report = result.get("report")
    blocks = report.get("blocks") if isinstance(report, dict) else None
    for block in blocks if isinstance(blocks, list) else ():
        if isinstance(block, dict) and block.get("kind") == "headline":
            return str(block.get("text") or "")
    return ""


def checked_state(state: str, check: LastCheck | None) -> str:
    """Say what the last check found about a task that nothing works on."""
    if state != "open" or check is None:
        return state
    if check.status in {
        "failure",
        "timeout",
        "missing_script",
        "check_error",
        "action_failed",
    }:
        return "error"
    if check.findings_count == 0 and check.status in {"success", "no_op"}:
        return "true"
    return state


def waiting_reason(run: Issue | None, routine: str, instance: str) -> str:
    """Say what *run* waits for if none of its agents has started, else nothing.

    *run* is the active run of a task that the job *instance* keeps true. When
    this machine can't tell, the run counts as started.
    """
    if run is None:
        return ""
    from sase.axe.standing_agents import look_at_agents, queued_launches

    try:
        opened = next(
            (
                opened
                for opened in open_runs(routine, instance)
                if opened.external_ref == run.external_ref
            ),
            None,
        )
        # Once the agents have ended, the run waits for its check instead.
        if opened is None or opened.review or opened.seen_started or opened.ended_at:
            return ""
        agents = look_at_agents(opened.project, opened.run_id, opened.started_at)
        if agents.gap or agents.started:
            return ""
        waits = agents.waits or queued_launches(opened.project, run.id)
    except (KeyError, OSError, RuntimeError, ValueError):
        return ""
    age = bead_age_label(opened.started_at)
    waited = f"for {age}" if age and age != "now" else ""
    return " · ".join(filter(None, (run.id, waited, *waits)))


def _project_rows(
    store: BeadStoreSnapshot, jobs: list[StandingJob]
) -> list[_StandingRow]:
    project = store.origin.project_label
    path = store.origin.beads_dir
    tasks: dict[str, Issue] = {}
    unavailable = store.unavailable_reason
    if path is not None and not unavailable:
        try:
            _, beads = list_issue_page(path, task_types=["standing"])
            tasks = {
                bead.external_ref.removeprefix("standing:"): bead for bead in beads
            }
        except (ValueError, OSError, RuntimeError) as exc:
            unavailable = str(exc)
    rows = []
    local_keys = {job.key for job in jobs}
    entries: list[tuple[str, StandingJob | None]] = [(job.key, job) for job in jobs]
    entries.extend((key, None) for key in tasks.keys() - local_keys)
    for key, job in entries:
        task = tasks.get(key)
        reason = ""
        active: Issue | None = None
        if unavailable or path is None:
            state, reason = "unavailable", unavailable or "No local bead store"
        elif task is None:
            state = "missing"
        else:
            try:
                activity = standing_activity(path, task)
                state = activity.state
                if state == "paused":
                    reason = task.task_type_fields.get("paused_reason", "")
                elif state == "running" and activity.active is not None:
                    active = activity.active
                    reason = active.id
            except (ValueError, OSError, RuntimeError) as exc:
                state, reason = "unavailable", str(exc)
        check = last_check(job) if job else None
        state = checked_state(state, check)
        if job and (waits := waiting_reason(active, job.routine, job.instance)):
            state, reason = "waiting", waits
        rows.append(
            _StandingRow(
                project,
                key,
                job.label if job else None,
                task.id if task else None,
                task.title if task else None,
                state,
                reason,
                check,
            )
        )
    if unavailable and not rows and path is not None:
        rows.append(
            _StandingRow(
                project, "", None, None, None, "unavailable", unavailable, None
            )
        )
    return rows


def standing_rows() -> list[_StandingRow]:
    stores = enabled_project_store_snapshots()
    jobs = configured_jobs(stores)
    rows = [
        row
        for store in stores
        for row in _project_rows(store, [job for job in jobs if job.store == store])
    ]
    priority = {
        "paused": 0,
        "error": 1,
        "unavailable": 2,
        "missing": 3,
        "waiting": 4,
        "running": 5,
        "open": 6,
        "true": 7,
        "closed": 8,
    }
    return sorted(rows, key=lambda row: (priority[row.state], row.project, row.key))
