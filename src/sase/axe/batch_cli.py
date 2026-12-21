"""CLI backend for ``sase axe batch list`` and ``sase axe batch cancel``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


def _pending_pairs(
    routine_filter: str | None, job_filter: str | None
) -> list[tuple[str, str]]:
    """Return routine/job pairs that may own pending batches."""
    from sase.axe.state import jack_state_dir

    if routine_filter and job_filter:
        return [(routine_filter, job_filter)]
    base = jack_state_dir()
    pairs: list[tuple[str, str]] = []
    try:
        if routine_filter:
            routines = [routine_filter]
        else:
            routines = sorted(entry.name for entry in base.iterdir() if entry.is_dir())
    except OSError:
        return [(routine_filter or "", job_filter or "")] if routine_filter else []
    for routine in routines:
        if not routine:
            continue
        chops_dir = base / routine / "chops"
        try:
            if job_filter:
                jobs = [job_filter]
            else:
                jobs = sorted(
                    entry.name for entry in chops_dir.iterdir() if entry.is_dir()
                )
        except OSError:
            if job_filter:
                pairs.append((routine, job_filter))
            continue
        for job in jobs:
            pairs.append((routine, job))
    return pairs


def _collect_pending_batches(
    routine_filter: str | None = None,
    job_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Collect pending batches without changing any filesystem state."""
    from sase.axe import chop_batch_store

    collected: list[dict[str, Any]] = []
    for routine, job in _pending_pairs(routine_filter, job_filter):
        if not routine or not job:
            continue
        try:
            manifests = chop_batch_store.list_pending_chop_batches(
                routine, job, repair_index=False, retire_terminal=False
            )
        except Exception:
            continue
        for manifest in manifests:
            batch_id = str(manifest.get("batch_id") or "")
            if not batch_id:
                continue
            collected.append(
                {
                    "routine": routine,
                    "job": job,
                    "batch_id": batch_id,
                    "manifest": manifest,
                }
            )
    collected.sort(key=lambda item: (item["routine"], item["job"], item["batch_id"]))
    return collected


def _read_started_pid(bundle_dir: Path) -> int | None:
    """Return the coordinator PID recorded in ``started.json``, if any."""
    from sase.agent.launch_admission_store import admission_dir
    from sase.agent.launch_admission_store import read_json
    from sase.agent.launch_admission_store import STARTED_FILENAME

    try:
        started = read_json(admission_dir(bundle_dir) / STARTED_FILENAME)
    except Exception:
        return None
    if not isinstance(started, dict):
        return None
    pid = started.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    return pid


def _typed_coordinator_info(manifest: dict[str, Any]) -> dict[str, Any]:
    """Describe the typed coordinator linked to one batch manifest."""
    bundle_ref = manifest.get("typed_bundle")
    bundle_id = ""
    if isinstance(bundle_ref, dict):
        bundle_id = str(bundle_ref.get("bundle_id") or "")
    if not bundle_id:
        return {"bundle_id": "", "pid": None, "alive": False, "stale": False}
    try:
        from sase.agent.direct_typed_launch import typed_launch_bundle_dir
    except Exception:
        return {"bundle_id": bundle_id, "pid": None, "alive": False, "stale": False}
    try:
        bundle_dir = typed_launch_bundle_dir(bundle_id)
    except Exception:
        return {"bundle_id": bundle_id, "pid": None, "alive": False, "stale": False}
    pid: int | None = None
    alive = False
    stale = False
    try:
        from sase.agent.launch_admission_store import live_coordinator_pid

        pid = live_coordinator_pid(bundle_dir)
        alive = pid is not None
    except Exception:
        pid = None
        alive = False
    if pid is None:
        pid = _read_started_pid(bundle_dir)
    try:
        from sase.agent.launch_admission import coordinator_code_stale

        stale = bool(coordinator_code_stale(bundle_dir))
    except Exception:
        stale = False
    return {"bundle_id": bundle_id, "pid": pid, "alive": alive, "stale": stale}


def _batch_row(entry: dict[str, Any]) -> dict[str, Any]:
    """Build one JSON-serializable row for a collected batch entry."""
    from sase.axe._chop_batch_recovery_shared import (
        batch_clans,
        summarize_manifest,
    )

    manifest = entry["manifest"]
    counts = summarize_manifest(manifest)
    info = _typed_coordinator_info(manifest)
    clans = sorted(batch_clans(manifest))
    return {
        "routine": entry["routine"],
        "job": entry["job"],
        "batch_id": entry["batch_id"],
        "clan": ", ".join(clans),
        "status": str(manifest.get("status") or "open"),
        "launched": counts["launched"],
        "remaining": counts["remaining"],
        "typed_bundle_id": info["bundle_id"],
        "coordinator_pid": info["pid"],
        "coordinator_alive": info["alive"],
        "coordinator_stale": info["stale"],
    }


def handle_axe_batch_list(args: argparse.Namespace) -> None:
    """List pending chop batches and their typed coordinators."""
    routine = getattr(args, "routine", None) or None
    job = getattr(args, "job", None) or None
    entries = _collect_pending_batches(routine, job)
    rows = [_batch_row(entry) for entry in entries]
    if bool(getattr(args, "json", False)):
        payload = {
            "schema_version": 1,
            "command": "list",
            "batches": rows,
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        sys.exit(0)
    if not rows:
        print("No pending chop batches.")
        sys.exit(0)
    from rich.console import Console
    from rich.table import Table

    table = Table(title="Pending chop batches")
    table.add_column("Routine")
    table.add_column("Job")
    table.add_column("Batch")
    table.add_column("Clan")
    table.add_column("Status")
    table.add_column("Launched", justify="right")
    table.add_column("Remaining", justify="right")
    table.add_column("Coordinator")
    for row in rows:
        info = _typed_coordinator_info(
            next(
                entry["manifest"]
                for entry in entries
                if entry["batch_id"] == row["batch_id"]
                and entry["routine"] == row["routine"]
                and entry["job"] == row["job"]
            )
        )
        pid = row["coordinator_pid"]
        if pid is None:
            coordinator = "—"
        elif row["coordinator_alive"]:
            coordinator = f"pid {pid} alive"
        else:
            coordinator = f"pid {pid} exited"
        if row["coordinator_stale"]:
            coordinator += " (stale)"
        _ = info
        table.add_row(
            row["routine"],
            row["job"],
            row["batch_id"],
            row["clan"] or "—",
            row["status"],
            str(row["launched"]),
            str(row["remaining"]),
            coordinator,
        )
    console = Console()
    console.print(table)
    sys.exit(0)


def _resolve_cancel_targets(
    args: argparse.Namespace,
) -> tuple[str | None, str, str, str | None]:
    """Validate cancel selectors; return (clan, routine, job, batch_id)."""
    clan = getattr(args, "clan", None) or None
    routine = getattr(args, "routine", None) or None
    job = getattr(args, "job", None) or None
    batch_id = getattr(args, "batch_id", None) or None
    reason = getattr(args, "reason", None) or ""
    if not reason:
        print("Error: --reason TEXT is required", file=sys.stderr)
        sys.exit(2)
    if clan is not None:
        if routine is not None or job is not None or batch_id is not None:
            print(
                "Error: --clan cannot be combined with ROUTINE/JOB/BATCH_ID",
                file=sys.stderr,
            )
            sys.exit(2)
        return clan, "", "", None
    if routine is None or job is None:
        print(
            "Error: pass --clan CLAN or ROUTINE JOB [BATCH_ID]",
            file=sys.stderr,
        )
        sys.exit(2)
    if batch_id is None and (routine is None or job is None):
        print(
            "Error: pass --clan CLAN or ROUTINE JOB [BATCH_ID]",
            file=sys.stderr,
        )
        sys.exit(2)
    return None, routine, job, batch_id


def handle_axe_batch_cancel(args: argparse.Namespace) -> None:
    """Cancel pending chop batches, persisting intent before signalling."""
    from sase.axe import chop_batch_store
    from sase.axe._chop_batch_recovery_shared import batch_clans
    from sase.axe.chop_batch_recovery import cancel_chop_batches_for_clan

    reason = str(getattr(args, "reason", None) or "")
    clan, routine, job, batch_id = _resolve_cancel_targets(args)

    targets: list[dict[str, Any]] = []
    if clan is not None:
        entries = _collect_pending_batches()
        for entry in entries:
            manifest = entry["manifest"]
            if clan in batch_clans(manifest):
                bundle_dir = _bundle_dir_for(manifest)
                targets.append(
                    {
                        "routine": entry["routine"],
                        "job": entry["job"],
                        "batch_id": entry["batch_id"],
                        "clans": sorted(batch_clans(manifest)),
                        "bundle_dir": bundle_dir,
                        "pre_cancel_pid": _pre_cancel_pid(bundle_dir),
                    }
                )
        if not targets:
            print(f"Error: no pending batch found for clan {clan!r}", file=sys.stderr)
            sys.exit(1)
        cancelled: list[dict[str, Any]] = []
        try:
            cancelled = cancel_chop_batches_for_clan(
                clan, reason=reason or f"explicit batch cancel of {clan}"
            )
        except Exception as exc:
            print(f"Error: cancellation failed: {exc}", file=sys.stderr)
            sys.exit(1)
        _report_cancelled(cancelled, targets, reason)
        return

    assert routine and job
    entries = _collect_pending_batches(routine, job)
    if batch_id is not None:
        entries = [entry for entry in entries if entry["batch_id"] == batch_id]
        if not entries:
            print(
                f"Error: no pending batch {batch_id!r} "
                f"for routine {routine!r} job {job!r}",
                file=sys.stderr,
            )
            sys.exit(1)
    else:
        if not entries:
            print(
                f"Error: no pending batches for routine {routine!r} job {job!r}",
                file=sys.stderr,
            )
            sys.exit(1)
        if len(entries) > 1:
            print(
                f"Error: routine {routine!r} job {job!r} matches "
                f"{len(entries)} pending batches; pass BATCH_ID or --clan:",
                file=sys.stderr,
            )
            for entry in entries:
                print(f"  {entry['batch_id']}", file=sys.stderr)
            sys.exit(2)
    entry = entries[0]
    manifest = entry["manifest"]
    clans = sorted(batch_clans(manifest))
    if not clans:
        print(
            f"Error: batch {entry['batch_id']!r} has no clan identity; "
            "cancel it with --clan once its clan is known",
            file=sys.stderr,
        )
        sys.exit(1)
    bundle_dir = _bundle_dir_for(manifest)
    targets = [
        {
            "routine": routine,
            "job": job,
            "batch_id": entry["batch_id"],
            "clans": clans,
            "bundle_dir": bundle_dir,
            "pre_cancel_pid": _pre_cancel_pid(bundle_dir),
        }
    ]
    cancelled = []
    seen: set[tuple[str, str, str]] = set()
    try:
        for target_clan in clans:
            for item in cancel_chop_batches_for_clan(
                target_clan,
                reason=reason or f"explicit batch cancel of {target_clan}",
                routine=routine,
                job=job,
            ):
                key = (
                    str(item.get("routine") or ""),
                    str(item.get("job") or ""),
                    str(item.get("batch_id") or ""),
                )
                if key not in seen:
                    seen.add(key)
                    cancelled.append(item)
    except Exception as exc:
        print(f"Error: cancellation failed: {exc}", file=sys.stderr)
        sys.exit(1)
    if not cancelled:
        # The batch may have settled between listing and cancelling.
        try:
            refreshed = chop_batch_store.load_chop_batch(
                routine, job, entry["batch_id"]
            )
            status = str(refreshed.get("status") or "")
        except Exception:
            status = "unknown"
        print(
            f"Error: batch {entry['batch_id']!r} did not cancel (status: {status})",
            file=sys.stderr,
        )
        sys.exit(1)
    _report_cancelled(cancelled, targets, reason)


def _pre_cancel_pid(bundle_dir: Path | None) -> int | None:
    """Return the live coordinator PID before cancellation, if any."""
    if bundle_dir is None:
        return None
    try:
        from sase.agent.launch_admission_store import live_coordinator_pid

        return live_coordinator_pid(bundle_dir)
    except Exception:
        return None


def _bundle_dir_for(manifest: dict[str, Any]) -> Path | None:
    """Return the typed bundle directory linked to a manifest, if any."""
    bundle_ref = manifest.get("typed_bundle")
    bundle_id = ""
    if isinstance(bundle_ref, dict):
        bundle_id = str(bundle_ref.get("bundle_id") or "")
    if not bundle_id:
        return None
    try:
        from sase.agent.direct_typed_launch import typed_launch_bundle_dir

        return typed_launch_bundle_dir(bundle_id)
    except Exception:
        return None


def _report_cancelled(
    cancelled: list[dict[str, Any]],
    targets: list[dict[str, Any]],
    reason: str,
) -> None:
    """Print what was cancelled and whether each coordinator exited."""
    from sase.agent.launch_admission import stop_launch_admission
    from sase.agent.launch_admission_store import live_coordinator_pid

    bundle_by_batch = {
        (
            str(item.get("routine") or ""),
            str(item.get("job") or ""),
            str(item.get("batch_id") or ""),
        ): item
        for item in targets
    }
    for item in cancelled:
        routine = str(item.get("routine") or "")
        job = str(item.get("job") or "")
        batch_id = str(item.get("batch_id") or "")
        print(f"Cancelled batch {routine}/{job}/{batch_id} ({reason})")
        target = bundle_by_batch.get((routine, job, batch_id), {})
        bundle_dir = target.get("bundle_dir")
        if bundle_dir is None:
            print("  coordinator: none linked")
            continue
        pre = target.get("pre_cancel_pid")
        if not isinstance(pre, int) or isinstance(pre, bool) or pre <= 0:
            pre = None
        try:
            live = live_coordinator_pid(bundle_dir)
        except Exception:
            live = None
        if live is not None and live == os.getpid():
            live = None
        if pre is not None and pre != os.getpid():
            if live is None:
                print(f"  coordinator pid {pre} exited")
                continue
            try:
                stop_launch_admission(bundle_dir)
            except Exception as exc:
                print(f"  coordinator pid {pre} still running: {exc}")
                continue
            try:
                still_live = live_coordinator_pid(bundle_dir)
            except Exception:
                still_live = None
            if still_live is not None and still_live == os.getpid():
                still_live = None
            if still_live is None:
                print(f"  coordinator pid {pre} exited")
            else:
                print(f"  coordinator pid {still_live} still running")
            continue
        if live is None:
            print("  coordinator: no live coordinator (exited)")
            continue
        try:
            stop_launch_admission(bundle_dir)
        except Exception as exc:
            print(f"  coordinator pid {live} still running: {exc}")
            continue
        try:
            still_live = live_coordinator_pid(bundle_dir)
        except Exception:
            still_live = None
        if still_live is not None and still_live == os.getpid():
            still_live = None
        if still_live is None:
            print(f"  coordinator pid {live} exited")
        else:
            print(f"  coordinator pid {still_live} still running")
    sys.exit(0)


__all__ = [
    "handle_axe_batch_cancel",
    "handle_axe_batch_list",
]
