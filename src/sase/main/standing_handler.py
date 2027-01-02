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
    StandingEntry,
    StandingJob,
    check_label,
    configured_jobs,
    matching_jobs,
    standing_entries,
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
    from sase.axe.standing_rows import standing_rows
    from sase.bead.standing_log_text import standing_list_lines

    rows = standing_rows()
    if args.format == "json":
        print(json.dumps([asdict(row) for row in rows], indent=2))
        return
    console = Console()
    _print_lines(console, standing_list_lines(rows, width=console.width))


def _log(args: argparse.Namespace) -> None:
    from sase.axe.standing_log import source_of, standing_log
    from sase.bead.standing_log_text import standing_log_lines

    if args.before and not args.id:
        raise ValueError("Name a standing task with --before: sase standing log ID -b")
    if args.limit < 1:
        raise ValueError("--limit must be at least 1.")
    entries = standing_entries()
    if args.project:
        entries = [entry for entry in entries if _is_of(entry, args.project)]
        if not entries:
            raise ValueError(f"No standing task in {args.project}.")
    if args.id:
        source = source_of(_find_entry(entries, args.id))
        sources = [source] if source else []
    else:
        # Two jobs can share a task, which then still has one log.
        found = (source for entry in entries if (source := source_of(entry)))
        sources = list({(item.project, item.task.id): item for item in found}.values())
    log = standing_log(
        sources,
        "task" if args.id else "all",
        limit=args.limit,
        before=args.before,
    )
    log["unavailable"] += [
        {
            "task_id": entry.task.id if entry.task else "",
            "project": entry.store.origin.project_label,
            "error": entry.unavailable,
        }
        for entry in entries
        if entry.unavailable and not args.id
    ]
    if args.format == "json":
        print(json.dumps(log, indent=2))
        return
    console = Console()
    _print_lines(
        console, standing_log_lines(log, width=console.width, before=args.before)
    )


def _is_of(entry: StandingEntry, project: str) -> bool:
    return project.casefold() in {ref.casefold() for ref in entry.store.project_refs}


def _find_entry(entries: list[StandingEntry], name: str) -> StandingEntry:
    """Return the entry that a bead ID or a job's name stands for.

    Unlike a check or a start, a log needs no job on this machine.
    """
    by_id = [entry for entry in entries if entry.task and entry.task.id == name]
    if by_id:
        return by_id[0]
    named = [
        entry
        for entry in entries
        if entry.job and name in {entry.job.label, entry.job.name, entry.job.instance}
    ]
    if len(named) > 1:
        choices = ", ".join(
            f"{entry.job.label} -P {entry.store.origin.project_label}"
            for entry in named
            if entry.job
        )
        raise ValueError(f"{name} stands for several jobs. Choose one: {choices}")
    if not named:
        raise ValueError(
            f"No standing task or job is called {name}. See sase standing."
        )
    [entry] = named
    project = entry.store.origin.project_label
    if entry.unavailable:
        raise ValueError(
            f"The bead store of {project} can't be read: {entry.unavailable}"
        )
    if entry.task is None:
        raise ValueError(
            f"{name} has no standing task yet. Run sase standing new {name} -P {project}"
        )
    return entry


def _print_lines(console: Console, lines: list[Text]) -> None:
    for line in lines:
        # Each line fits already, and a pipe must not break it again.
        console.print(line, soft_wrap=True)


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
    print(f"Last check: {check_label(job.last_check())}")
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
        elif args.standing_subcommand == "log":
            _log(args)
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
