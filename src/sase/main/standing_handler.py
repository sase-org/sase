"""Human controls for standing tasks and the cross-project scheduler view."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import sys

from rich.console import Console
from rich.text import Text

from sase.axe.standing_inventory import (
    LastCheck,
    StandingJob,
    configured_jobs,
    last_check,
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
from sase.bead_time_presentation import bead_age_label

_STYLES = {
    "paused": ("‖", "bold yellow"),
    "running": ("●", "green"),
    "open": ("○", "cyan"),
    "true": ("✓", "green"),
    "closed": ("×", "dim"),
    "missing": ("?", "yellow"),
    "error": ("!", "bold red"),
    "unavailable": ("!", "red"),
}


def _check_label(check: LastCheck | None) -> str:
    if check is None:
        return "No scheduled check recorded on this machine"
    age = bead_age_label(check.at)
    when = f"{age} ago" if age and age != "now" else age or check.at
    return " · ".join(filter(None, (check.status, check.summary, when)))


def _list(args: argparse.Namespace) -> None:
    rows = standing_rows()
    if args.format == "json":
        print(json.dumps([asdict(row) for row in rows], indent=2))
        return
    console = Console()
    count = len({row.id for row in rows if row.id and row.state != "closed"})
    console.print(f"Standing tasks · {count} open", style="bold")
    for row in rows:
        glyph, style = _STYLES[row.state]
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
                    f"      {row.job} · {row.key} · {_check_label(row.last_check)}",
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
    jobs = [
        job
        for job in configured_jobs(enabled_project_store_snapshots())
        if (not args.job or args.job in {job.label, job.name, job.instance})
        and (
            not args.project
            or args.project.casefold()
            in {ref.casefold() for ref in job.store.project_refs}
        )
    ]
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
    print(f"Last check: {_check_label(last_check(job))}")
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


def handle_standing_command(args: argparse.Namespace) -> int:
    try:
        if args.standing_subcommand == "list":
            _list(args)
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
