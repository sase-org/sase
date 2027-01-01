"""Human controls for standing tasks and the cross-project scheduler view."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from collections import Counter
import json
import sys
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.text import Text

from sase.axe.standing_inventory import (
    StandingJob,
    check_label,
    configured_jobs,
    last_check,
    matching_jobs,
    standing_rows,
)
from sase.bead.changes.interrupt import person_is_acting
from sase.bead.cli_common import (
    bead_store_mutation,
    get_read_view,
    resolve_bead_operation_context,
)
from sase.bead.cross_project import enabled_project_store_snapshots
from sase.bead.model import IssueType, Status
from sase.bead.mutation_commit import require_mutation_commit_message
from sase.bead.operation_context import resolve_operation_context_for_project
from sase.bead.relocation import resolve_created_bead_id
from sase.bead.standing import STANDING_STATE_STYLES
from sase.core.time import parse_local

if TYPE_CHECKING:
    from sase.axe.standing_start import StandingTarget


def _list(args: argparse.Namespace) -> None:
    rows = standing_rows()
    if args.format == "json":
        print(json.dumps([asdict(row) for row in rows], indent=2))
        return
    console = Console()
    count = len({row.id for row in rows if row.id and row.state != "closed"})
    console.print(f"Standing tasks · {count} open", style="bold")
    for row in rows:
        glyph, style = STANDING_STATE_STYLES[row.state]
        line = Text(f"  {glyph} {row.state:<11}", style=style)
        line.append(row.project, style="bold")
        line.append(f" · {row.title or row.job or 'Bead store'}", style="default")
        if row.id:
            line.append(f"  {row.id}", style="bold blue")
        if row.reason:
            line.append(f"  {row.reason}")
        console.print(line)
        if row.job:
            console.print(
                Text(
                    f"      {row.job} · {row.key} · {check_label(row.last_check)}",
                    style="dim",
                )
            )
        elif row.id:
            console.print(
                Text(
                    f"      {row.key} · No job configured on this machine", style="dim"
                )
            )
        if row.state == "paused":
            console.print(f"      sase standing resume {row.id}")
        if row.state == "missing":
            console.print(
                Text(
                    f"      No standing task. Run sase standing new {row.job} -P {row.project}"
                )
            )


def _choose_job(args: argparse.Namespace) -> StandingJob:
    jobs = matching_jobs(
        configured_jobs(enabled_project_store_snapshots()), args.job, args.project
    )
    if not jobs:
        raise ValueError(
            "No matching enabled project job. Configure a standing key and a project target first."
        )
    if len(jobs) == 1:
        return jobs[0]
    for index, job in enumerate(jobs, 1):
        print(f"{index}. {job.store.origin.project_label} · {job.label} · {job.key}")
    if args.yes:
        raise ValueError("Select one job and project with routine/job and -P PROJECT.")
    answer = input("Job number: ").strip()
    if not answer.isdecimal() or not 1 <= int(answer) <= len(jobs):
        raise ValueError("Choose a listed job number.")
    return jobs[int(answer) - 1]


def _new(args: argparse.Namespace) -> None:
    job = _choose_job(args)
    origin = job.store.origin
    context = resolve_operation_context_for_project(origin.project_key, for_write=True)
    external_ref = f"standing:{job.key}"
    with get_read_view(bead_context=context) as view:
        _, tasks = view.list_issue_page(task_types=["standing"])
        prior = next(
            (task for task in tasks if task.external_ref == external_ref), None
        )
    print(f"{origin.project_label} · {job.label} · {job.key}")
    print(f"Last check: {check_label(last_check(job))}")
    if prior:
        if prior.status is not Status.CLOSED:
            raise ValueError(
                f"{prior.id} already exists. See sase bead show {prior.id}."
            )
        prompt = f"Reopen {prior.id} · {prior.title}?"
        title = prior.title
    else:
        if args.yes and not args.title:
            raise ValueError("Supply -t TITLE with --yes for a new task.")
        title = (args.title or input("Statement to keep true: ")).strip()
        if not title:
            raise ValueError("A standing task needs a statement.")
        prompt = f"Create standing task · {title}?"
    if not args.yes and input(f"{prompt} [y/N] ").strip().lower() not in {"y", "yes"}:
        print("No changes made.")
        return

    with bead_store_mutation(bead_context=context) as mutation:
        if prior:
            current = mutation.project.show(prior.id)
            if (
                current.task_type != "standing"
                or current.external_ref != external_ref
                or current.status is not Status.CLOSED
                or current.title != prior.title
            ):
                raise ValueError(
                    "The standing task changed. Review it again before reopening."
                )
            task, _ = mutation.project.open(prior.id)
        else:
            task = mutation.project.create(
                title,
                IssueType.TASK,
                task_type="standing",
                size="small",
                external_ref=external_ref,
                creation_reason=f"Keep this statement true with {job.label}.",
            )
        mutation.commit(
            require_mutation_commit_message("open" if prior else "create", [task.id])
        )
    published_id = resolve_created_bead_id(
        task.id, getattr(mutation.publication_outcome, "bead_relocations", ())
    )
    print(f"{'Reopened' if prior else 'Created'} {published_id} · {task.title}")


def _change_pause(args: argparse.Namespace) -> None:
    context = resolve_bead_operation_context([args.id], for_write=True)
    with bead_store_mutation(bead_context=context) as mutation:
        task = mutation.project.set_standing_pause(
            context.resolved_ids[0], getattr(args, "reason", None)
        )
        mutation.commit(require_mutation_commit_message("update", [task.id]))
    print(
        f"{'Paused' if args.standing_subcommand == 'pause' else 'Resumed'} {task.id} · {task.title}"
    )


def _check(args: argparse.Namespace) -> int:
    from sase.axe.standing_start import check_now, find_target

    target = find_target(args.id, args.project)
    title = target.task.title if target.task else target.job.label
    console = Console()
    console.print(
        Text(f"{target.job.store.origin.project_label} · {title}", style="bold")
    )
    if args.observed:
        _print_observed(console, target.job)
        return 0
    checked = check_now(target)
    if checked.findings is None:
        state = "open" if checked.undecided else "error"
        glyph, style = STANDING_STATE_STYLES[state]
        console.print(Text(f"  {glyph} cannot tell: {checked.reason}", style=style))
        return 1
    if not checked.findings:
        glyph, style = STANDING_STATE_STYLES["true"]
        console.print(Text(f"  {glyph} true  {checked.reason}", style=style))
        return 0
    _print_findings(console, checked.findings)
    return 0


def _print_findings(console: Console, findings: list[dict[str, Any]]) -> None:
    console.print(Text(f"  ✗ {len(findings)} false now", style="bold yellow"))
    for finding in findings:
        console.print(Text(f"    {finding['item']}  {finding['evidence']}"))


def _print_observed(console: Console, job: StandingJob) -> None:
    """Print every launch and its end, and only count the ticks without one."""
    from sase.axe.standing_observe import observed_differences, read_observed

    records = read_observed(job.routine, job.instance)
    if not records:
        console.print("  No records. A job writes them while runs.observe is true.")
        return
    quiet = Counter(
        str(record.get("reason") or "no reason given")
        for record in records
        if record["kind"] == "tick" and not record.get("launched")
    )
    console.print(f"  {len(records)} records since {_when(records[0]['at'])}")
    for record in records:
        if record["kind"] == "end":
            told = f"{record['today']}, verdict {record['verdict']}"
        elif record.get("launched"):
            would = "would start" if record["would_start"] else "would start nothing"
            told = f"launched, {would}"
        else:
            continue
        items = ", ".join(record.get("items") or [])
        line = "  ".join(filter(None, (_when(record["at"]), told, items)))
        console.print(Text(f"    {line} · {record['reason']}"))
    for reason, count in quiet.most_common():
        console.print(Text(f"    {count} ticks launched nothing: {reason}", "dim"))

    differences = observed_differences(job.routine, job.instance)
    console.print(Text(f"  Differences · {len(differences)}", style="bold"))
    for difference in differences:
        console.print(
            Text(
                f"    {_when(difference.at)}  today {difference.today}, "
                f"standing task {difference.standing} · {difference.reason} "
                f"({difference.run_id})"
            )
        )


def _when(moment: str) -> str:
    parsed = parse_local(moment)
    return moment if parsed is None else f"{parsed:%Y-%m-%d %H:%M}"


def _start(args: argparse.Namespace) -> int:
    from sase.axe.chop_runner_types import RunStart
    from sase.axe.standing_start import find_target, start_now

    why = args.why.strip()
    if not why:
        raise ValueError("Say why the run should start now with -w.")
    target = find_target(args.id, args.project)
    task = target.the_task()
    if not person_is_acting():
        return _request(target, why)
    result = start_now(target, RunStart(why))
    if result.state == "already_true":
        print(f"✓ {task.title} · true now, so nothing started")
        if result.message:
            print(f"  {result.message}")
        return 0
    if result.state == "in_review":
        print(f"Asked for a run on {task.id} that you review: {result.message}")
        return 0
    if result.state != "launched":
        raise ValueError(f"No run started on {task.id}: {result.message}")
    agents = ", ".join(result.agents) or "agents are queued"
    print(f"Started {result.run_id} on {task.id} · {agents}")
    if result.message:
        print(f"  Not every agent started: {result.message}")
    return 0


def _request(target: StandingTarget, why: str) -> int:
    from sase.axe.standing_start import prepare_request
    from sase.bead.attribution import acting_agent_name

    task = target.the_task()
    request = prepare_request(target, why=why, created_by=acting_agent_name())
    if isinstance(request, str):
        print(f"✓ {task.title} · true now, so nothing was requested")
        print(f"  {request}")
        return 0
    context = resolve_operation_context_for_project(
        target.job.store.origin.project_key, for_write=True
    )
    with bead_store_mutation(bead_context=context) as mutation:
        run = mutation.project.request_standing_run(request)
        mutation.commit(require_mutation_commit_message("create", [run.id]))
    run_id = resolve_created_bead_id(
        run.id, getattr(mutation.publication_outcome, "bead_relocations", ())
    )
    print(f"Requested {run_id} on {task.id} · {run.title}")
    print("  A person decides whether it starts. Don't wait for it.")
    return 0


def handle_standing_command(args: argparse.Namespace) -> int:
    try:
        if args.standing_subcommand == "list":
            _list(args)
        elif args.standing_subcommand == "check":
            return _check(args)
        elif args.standing_subcommand == "start":
            return _start(args)
        elif not person_is_acting():
            raise ValueError(
                f"Only a person can run sase standing {args.standing_subcommand}. Ask through /sase_gate."
            )
        elif args.standing_subcommand == "new":
            _new(args)
        elif args.standing_subcommand in {"pause", "resume"}:
            _change_pause(args)
        else:
            raise ValueError(f"Unknown standing command: {args.standing_subcommand}")
    except EOFError:
        print("Canceled. No changes made.", file=sys.stderr)
        return 1
    except (ValueError, KeyError, RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
