"""What the ``process_exit`` job trigger sees: dead owners and settling work.

A process can die without touching a file, so an ``fs`` trigger cannot notice it.
This check runs inside the routine process instead. It looks at everything that
the ``stale_running_cleanup`` job acts on, but decides nothing itself:

* The token names the dead owners of workspace claims, active proc rows and
  hijack latches, plus the active hijack records. Some of them stay for days on
  purpose, and an unchanged token starts no job.
* ``settling`` asks for the job on every tick. It covers work that the job
  finishes only after a grace period, and it always ends by itself or through
  the job.

It has to stay cheap: it starts no processes, does not read the agent index, and
parses a file again only after it changed.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

#: How long the job looks at a dead owner on every tick. This outlasts the grace
#: periods after which the job releases a claim or settles a row.
_SETTLING_SECONDS = 120.0

#: A stop that its orchestrator abandoned is settled after two minutes. Records
#: that the job leaves alone must not start it forever.
_STOP_SETTLING_SECONDS = 2 * _SETTLING_SECONDS

_CHECKPOINT_KEY = "process_exit"
_OWNERS_PREFIX = "dead="

#: ``path -> (file identity, parsed content)``.
_PARSED: dict[str, tuple[tuple[int, ...], Any]] = {}
_PARSED_CAP = 2048

#: ``owner key -> epoch second at which it was first seen dead``.
_dead_since: dict[str, int] = {}


def process_exit_snapshot(checkpoint: Mapping[str, Any], now: float) -> dict[str, Any]:
    """Return the trigger's observation, or its error if an input is unreadable.

    *checkpoint* is the job's checkpoint document. It carries the times at which
    owners were first seen dead across a restart of the routine.
    """
    try:
        return _observe(checkpoint, now)
    except Exception as exc:  # noqa: BLE001 - the job runs when this check cannot.
        return {"error": f"{type(exc).__name__}: {exc}"}


def _observe(checkpoint: Mapping[str, Any], now: float) -> dict[str, Any]:
    from sase.agent.cut_off import has_any_cut_off_note
    from sase.agent.hijack._recover_reconcile_pending import has_pending_repairs
    from sase.agent.hijack.ledger import require_active_records

    global _dead_since

    hijacks = require_active_records()
    owners = {
        hashlib.blake2b(owner.encode("utf-8"), digest_size=8).hexdigest()
        for source in (_dead_claims(), _dead_procs(), _dead_latch_owners(hijacks))
        for owner in source
    }
    known = _recorded_dead_since(checkpoint) | _dead_since
    # A time in the future comes from a clock that was set back.
    _dead_since = {owner: min(known.get(owner, int(now)), int(now)) for owner in owners}
    settling = (
        any(now - since < _SETTLING_SECONDS for since in _dead_since.values())
        or any(_hijack_is_settling(record, now) for record in hijacks)
        or has_any_cut_off_note()
        or has_pending_repairs()
    )
    dead = ",".join(f"{owner}@{since}" for owner, since in sorted(_dead_since.items()))
    # Not the whole record: a sweep that keeps one can note its reason in it.
    held = ",".join(
        sorted(
            f"{record['hijack_id']}:{record.get('state')}:{record.get('revision')}"
            for record in hijacks
        )
    )
    return {"token": f"{_OWNERS_PREFIX}{dead};hijacks={held}", "settling": settling}


def _recorded_dead_since(checkpoint: Mapping[str, Any]) -> dict[str, int]:
    """Read the first-seen times back from the token of the last fire."""
    entries = checkpoint.get("entries")
    entry = entries.get(_CHECKPOINT_KEY) if isinstance(entries, Mapping) else None
    cursor = str(entry.get("cursor") or "") if isinstance(entry, Mapping) else ""
    owners, _, _ = cursor.partition(";")
    recorded: dict[str, int] = {}
    for part in owners.removeprefix(_OWNERS_PREFIX).split(","):
        owner, _, since = part.partition("@")
        if since.isdecimal():
            recorded[owner] = int(since)
    return recorded


def _dead_claims() -> Iterator[str]:
    """Yield the claims of dead processes in every project, also disabled ones."""
    from sase.ace.hooks.processes import is_process_running
    from sase.ace.scheduler.stale_running_sweep import get_all_project_files
    from sase.core.agent_launch_claims import list_workspace_claims_from_content

    def parse(path: Path) -> list[Any]:
        return list_workspace_claims_from_content(path.read_text(encoding="utf-8"))

    for project_file in get_all_project_files():
        for claim in _parsed_file(Path(project_file), parse) or ():
            if not is_process_running(claim.pid):
                yield f"claim|{project_file}|{claim.to_line()}"


def _dead_procs() -> Iterator[str]:
    """Yield the active proc rows that the job would settle now."""
    from sase.procs.models import ACTIVE_PROC_STATUSES
    from sase.procs.paths import proc_store_path
    from sase.procs.runner import proc_needs_reconciliation
    from sase.procs.store import read_procs

    def parse(path: Path) -> list[Any]:
        return read_procs(path=path, status=ACTIVE_PROC_STATUSES)

    for proc in _parsed_file(proc_store_path(), parse) or ():
        if proc_needs_reconciliation(proc):
            yield f"proc|{proc.proc_id}|{proc.pid}|{proc.supervisor_id}"


def _dead_latch_owners(hijacks: list[dict[str, Any]]) -> Iterator[str]:
    """Yield the hijack latches whose owner is gone, which need not hold a claim."""
    from sase.procs.identity import supervisor_is_alive

    for record in hijacks:
        pid, identity = record.get("owner_pid"), record.get("owner_identity")
        if (
            record.get("state") in ("latched", "stopping")
            and isinstance(pid, int)
            and pid > 1
            and not supervisor_is_alive(pid, identity)
        ):
            yield f"latch|{record['hijack_id']}|{pid}|{identity}"


def _hijack_is_settling(record: Mapping[str, Any], now: float) -> bool:
    state = record.get("state")
    if state == "resolving":
        return True
    if state not in ("requested", "stopping") or record.get("latched_at") is not None:
        return False
    try:
        updated_at = datetime.fromisoformat(str(record.get("updated_at"))).timestamp()
    except ValueError:
        return False
    return now - updated_at < _STOP_SETTLING_SECONDS


def _parsed_file(path: Path, parse: Callable[[Path], Any]) -> Any:
    """Return the parsed *path*, or ``None`` if there is no such file.

    Every writer replaces these files or changes their size, so an unchanged
    file identity means unchanged content.
    """
    try:
        info = os.stat(path)
        identity = (info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino)
        cached = _PARSED.get(str(path))
        if cached is not None and cached[0] == identity:
            return cached[1]
        content = parse(path)
    except FileNotFoundError:
        return None
    if len(_PARSED) >= _PARSED_CAP:
        _PARSED.clear()
    _PARSED[str(path)] = (identity, content)
    return content


__all__ = ["process_exit_snapshot"]
