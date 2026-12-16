"""``sase bead approved-launch`` command handlers.

Status and dry-run only read. Grant, revoke, pause, resume, and resolve are
human verbs: the adapter refuses them inside an agent run, and this layer
surfaces that refusal as exit 2.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Any

from sase.chops.sdk import ChopLogger
from sase.bead.approved_launch import (
    ApprovedLaunchRefusal,
    dry_run,
    grant,
    pause,
    resolve,
    resume,
    revoke,
    status,
)


def _inventory_log() -> ChopLogger:
    """Return a chop logger that surfaces warnings and swallows infos."""
    return ChopLogger(stdout=io.StringIO(), stderr=sys.stderr)


def handle_bead_approved_launch(args: argparse.Namespace) -> None:
    """Dispatch ``sase bead approved-launch <subcommand>``."""
    sub = getattr(args, "approved_launch_subcommand", None)
    if sub == "status":
        _status(args)
    elif sub == "dry-run":
        _dry_run(args)
    elif sub == "grant":
        _grant(args)
    elif sub == "revoke":
        _revoke(args)
    elif sub == "pause":
        _pause(args)
    elif sub == "resume":
        _resume(args)
    elif sub == "resolve":
        _resolve(args)
    else:
        print(
            "Usage: sase bead approved-launch "
            "{status,dry-run,grant,revoke,pause,resume,resolve}",
            file=sys.stderr,
        )
        sys.exit(2)


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))


def _as_json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False))


def _refusal_exit(exc: Exception) -> None:
    print(f"Error: {exc}", file=sys.stderr)
    sys.exit(2)


def _failure_exit(exc: Exception) -> None:
    print(f"Error: {exc}", file=sys.stderr)
    sys.exit(1)


def _status(args: argparse.Namespace) -> None:
    try:
        snapshot = status()
    except Exception as exc:  # noqa: BLE001 - report availability, exit 1.
        _failure_exit(exc)
    if _as_json(args):
        _print_json(snapshot)
        return
    paused = bool(snapshot.get("paused", False))
    print(f"Admission: {'paused' if paused else 'running'}")
    _print_grants(snapshot.get("grants", []))
    _print_reports(snapshot.get("source_reports", []))
    _print_reservations(snapshot.get("reservations", []))
    _print_daily_counts(snapshot.get("daily_counts", []))


def _print_grants(grants: Any) -> None:
    rows = [row for row in grants if isinstance(row, dict)]
    if not rows:
        print("Grants: none")
        return
    print(f"Grants: {len(rows)}")
    for row in rows:
        print(
            f"  {row.get('state', '?')} {row.get('project', '?')} "
            f"{row.get('bead_id', '?')} req={row.get('request_id', '?')} "
            f"gen={row.get('generation', '?')} via={row.get('via', '?')} "
            f"by={row.get('by', '?')}"
        )


def _print_reports(reports: Any) -> None:
    rows = [row for row in reports if isinstance(row, dict)]
    if not rows:
        print("Sources: none")
        return
    print(f"Sources: {len(rows)}")
    for row in rows:
        print(
            f"  {row.get('via', '?')} intake={row.get('intake', '?')} "
            f"unreviewed={row.get('unreviewed', '?')}"
        )


def _print_reservations(reservations: Any) -> None:
    rows = [row for row in reservations if isinstance(row, dict)]
    if not rows:
        print("Reservations: none")
        return
    print(f"Reservations: {len(rows)}")
    for row in rows:
        proc = row.get("proc_id") or "-"
        print(
            f"  {row.get('state', '?')} {row.get('project', '?')} "
            f"{row.get('bead_id', '?')} req={row.get('request_id', '?')} "
            f"proc={proc}"
        )


def _print_daily_counts(counts: Any) -> None:
    rows = [row for row in counts if isinstance(row, dict)]
    if not rows:
        print("Admitted today: 0")
        return
    total = 0
    for row in rows:
        try:
            total += int(row.get("count", 0))
        except (TypeError, ValueError):
            continue
    print(f"Admitted today: {total}")


def _dry_run(args: argparse.Namespace) -> None:
    from sase.scripts._bead_gate_projects import (
        coerce_project_inventory,
        enabled_project_stores,
    )
    from sase.scripts._bead_task_triage_admission import collect_dry_run_input

    try:
        inventory = coerce_project_inventory(
            enabled_project_stores(_inventory_log(), chop="approved-launch")
        )
    except Exception as exc:  # noqa: BLE001 - report availability, exit 1.
        _failure_exit(exc)
    try:
        evaluation_input = collect_dry_run_input(
            list(inventory.stores), log=_inventory_log()
        )
        decisions = dry_run(
            project_beads=evaluation_input["project_beads"],
            launch_proofs=evaluation_input["launch_proofs"],
            snapshot={
                "grants": evaluation_input["grants"],
                "source_reports": evaluation_input["source_reports"],
                "reservations": evaluation_input["reservations"],
                "paused": evaluation_input["paused"],
                "daily_counts": [],
            },
        )
    except Exception as exc:  # noqa: BLE001 - report availability, exit 1.
        _failure_exit(exc)
    if _as_json(args):
        _print_json(decisions)
        return
    if not decisions:
        print("No grants to evaluate.")
        return
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        print(
            f"{decision.get('verdict', '?')} {decision.get('project', '?')} "
            f"{decision.get('bead_id', '?')} "
            f"req={decision.get('request_id', '?')} "
            f"— {decision.get('reason_text', '')}"
        )


def _current_project_name() -> str:
    from sase.main.init_memory.config import project_memory_name

    return project_memory_name(Path.cwd())


def _route_bead_project(bead_id: str) -> str | None:
    """Return the owning project for *bead_id*, if it routes to one."""
    from sase.bead.cli_common_routing import resolve_bead_operation_context

    try:
        context = resolve_bead_operation_context(
            [bead_id], for_write=False, exit_on_error=False
        )
    except RuntimeError:
        return None
    return context.project_key


def _grant_project(args: argparse.Namespace) -> str:
    """Return the journal project for a grant: flag, routed ID, or cwd."""
    if args.project:
        return str(args.project)
    routed = _route_bead_project(args.bead_id)
    return routed or _current_project_name()


def _revoke_target(args: argparse.Namespace) -> tuple[str, str]:
    """Return ``(project, request_id)`` for a revoke, resolving ambiguity."""
    request_id = str(args.request_id)
    if args.project:
        return str(args.project), request_id
    grants = [
        row
        for row in status().get("grants", [])
        if isinstance(row, dict) and row.get("request_id") == request_id
    ]
    projects = sorted({str(row.get("project")) for row in grants})
    if len(projects) == 1:
        return projects[0], request_id
    if not projects:
        raise LookupError(
            f"no approved-launch grant names request {request_id}: nothing was changed"
        )
    raise LookupError(
        f"request {request_id} is granted in {len(projects)} projects; "
        "pass --project to choose one"
    )


def _grant(args: argparse.Namespace) -> None:
    try:
        row = grant(
            _grant_project(args),
            args.bead_id,
            request_id=args.request_id,
            generation=int(args.generation),
            via=args.via,
            by=args.by,
        )
    except ApprovedLaunchRefusal as exc:
        _refusal_exit(exc)
    except Exception as exc:  # noqa: BLE001 - report availability, exit 1.
        _failure_exit(exc)
    if _as_json(args):
        _print_json(row)
        return
    print(
        f"Granted {row.get('bead_id')} req={row.get('request_id')} "
        f"gen={row.get('generation')} via={row.get('via')}: "
        "the next TaskTriage tick admits it under core caps."
    )


def _revoke(args: argparse.Namespace) -> None:
    try:
        project, request_id = _revoke_target(args)
        row = revoke(project, request_id)
    except ApprovedLaunchRefusal as exc:
        _refusal_exit(exc)
    except Exception as exc:  # noqa: BLE001 - report availability, exit 1.
        _failure_exit(exc)
    if _as_json(args):
        _print_json(row)
        return
    print(
        f"Revoked req={row.get('request_id')} for "
        f"{row.get('project')} {row.get('bead_id')}."
    )


def _pause(args: argparse.Namespace) -> None:
    try:
        pause(args.reason)
    except ApprovedLaunchRefusal as exc:
        _refusal_exit(exc)
    except Exception as exc:  # noqa: BLE001 - report availability, exit 1.
        _failure_exit(exc)
    if _as_json(args):
        _print_json({"paused": True, "reason": args.reason})
        return
    print("Admission paused: granted beads hold until a human resumes.")


def _resume(args: argparse.Namespace) -> None:
    try:
        resume()
    except ApprovedLaunchRefusal as exc:
        _refusal_exit(exc)
    except Exception as exc:  # noqa: BLE001 - report availability, exit 1.
        _failure_exit(exc)
    if _as_json(args):
        _print_json({"paused": False})
        return
    print("Admission resumed.")


def _resolve(args: argparse.Namespace) -> None:
    try:
        row = resolve(args.bead_id, launched=bool(getattr(args, "launched", False)))
    except ApprovedLaunchRefusal as exc:
        _refusal_exit(exc)
    except Exception as exc:  # noqa: BLE001 - report availability, exit 1.
        _failure_exit(exc)
    if _as_json(args):
        _print_json(row)
        return
    if bool(getattr(args, "launched", False)):
        print(f"Marked {row.get('bead_id')} req={row.get('request_id')} launched.")
    else:
        print(
            f"Released {row.get('bead_id')} req={row.get('request_id')}: "
            "the next pass re-evaluates the grant."
        )
