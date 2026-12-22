"""The per-assignment ledger of commit-expectation turns and publications.

The ledger lives under the project's state directory. It registers every turn
that reached settlement, so a later turn finds earlier turns even when no
metadata link reaches them, and it holds the once-per-channel publication
claims.
"""

from __future__ import annotations

import fcntl
import json
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    coerce_commit_expectation,
)
from sase.finalizers._commit_expectation_record import (
    SETTLEMENT_SCHEMA_VERSION,
    CommitExpectationRecord,
    now_iso,
    read_commit_expectation_record,
    str_or_none,
    str_tuple,
)
from sase.finalizers.commit_expectation_facts import (
    project_name_for_artifacts_dir,
    read_agent_meta,
)

_LOGGER = logging.getLogger(__name__)

COMMIT_EXPECTATION_LEDGER_DIRNAME = "commit_expectation"
LEDGER_PUBLISHED_FIELD = "published"
LEDGER_LOCK_TIMEOUT_SECONDS = 10.0
_SAFE_ASSIGNMENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def ledger_path_for(project: str | None, assignment_id: str) -> Path | None:
    if not project or not _SAFE_ASSIGNMENT_ID.match(assignment_id):
        return None
    from sase.core.paths import sase_projects_dir

    directory = sase_projects_dir() / project / COMMIT_EXPECTATION_LEDGER_DIRNAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{assignment_id}.json"


def _ledger_path_if_exists(project: str | None, assignment_id: str) -> Path | None:
    """Return the ledger path for a read without creating its directory."""
    if not project or not _SAFE_ASSIGNMENT_ID.match(assignment_id):
        return None
    from sase.core.paths import sase_projects_dir

    path = (
        sase_projects_dir()
        / project
        / COMMIT_EXPECTATION_LEDGER_DIRNAME
        / f"{assignment_id}.json"
    )
    return path if path.is_file() else None


def read_ledger(path: Path, assignment_id: str) -> dict[str, Any]:
    empty: dict[str, Any] = {
        "schema_version": SETTLEMENT_SCHEMA_VERSION,
        "assignment_id": assignment_id,
        "turns": [],
        "settlements": [],
        LEDGER_PUBLISHED_FIELD: {},
    }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return empty
    if not isinstance(payload, dict) or payload.get("assignment_id") != assignment_id:
        return empty
    empty["turns"] = list(str_tuple(payload.get("turns")))
    settlements = payload.get("settlements")
    if isinstance(settlements, list):
        empty["settlements"] = [
            dict(item) for item in settlements if isinstance(item, Mapping)
        ]
    published = payload.get(LEDGER_PUBLISHED_FIELD)
    if isinstance(published, Mapping):
        empty[LEDGER_PUBLISHED_FIELD] = {
            str(channel): dict(entry)
            for channel, entry in published.items()
            if isinstance(entry, Mapping)
        }
    return empty


def recorded_assignment_turn_dirs(
    artifacts_dir: str | Path,
    assignment_id: str,
) -> tuple[str, ...]:
    """Return the turns the assignment ledger registered so far; never raises.

    Read-only: unlike settlement it creates no ledger directory and takes no
    lock, so the live ``sase final context`` advisory can call it cheaply.
    """
    try:
        project = project_name_for_artifacts_dir(artifacts_dir)
        if not project or not _SAFE_ASSIGNMENT_ID.match(assignment_id):
            return ()
        from sase.core.paths import sase_projects_dir

        path = (
            sase_projects_dir()
            / project
            / COMMIT_EXPECTATION_LEDGER_DIRNAME
            / f"{assignment_id}.json"
        )
        return tuple(read_ledger(path, assignment_id)["turns"])
    except Exception:  # noqa: BLE001 - the ledger only widens the turn walk.
        _LOGGER.debug("could not read commit expectation ledger", exc_info=True)
        return ()


def latest_commit_expectation_record(
    artifacts_dir: str | Path,
) -> tuple[Path, CommitExpectationRecord] | None:
    """Return the newest settlement of the assignment stamped on *artifacts_dir*.

    A session root or an early turn usually holds only a ``pending`` record
    (or none) because a later member settled the assignment. The
    assignment ledger names every settled turn in order, so the last one
    that still holds a matching record wins; otherwise the turn's own
    record is returned. ``None`` when nothing was ever settled.
    """
    root = Path(artifacts_dir)
    own = read_commit_expectation_record(root)
    assignment_id = own.assignment_id if own is not None else None
    project = own.project if own is not None else None
    if assignment_id is None:
        stamp = coerce_commit_expectation(
            read_agent_meta(root).get(COMMIT_EXPECTATION_FIELD)
        )
        if stamp is not None:
            assignment_id = str(stamp["assignment_id"])
            project = project_name_for_artifacts_dir(root)
    if assignment_id is not None:
        ledger_path = _ledger_path_if_exists(project, assignment_id)
        if ledger_path is not None:
            ledger = read_ledger(ledger_path, assignment_id)
            for entry in reversed(ledger["settlements"]):
                candidate_dir = str_or_none(entry.get("artifacts_dir"))
                if candidate_dir is None:
                    continue
                candidate = read_commit_expectation_record(candidate_dir)
                if candidate is not None and candidate.assignment_id == assignment_id:
                    return Path(candidate_dir), candidate
    if own is None:
        return None
    return root, own


def claim_commit_expectation_publication(
    record: CommitExpectationRecord,
    channel: str,
    *,
    artifacts_dir: str | Path,
) -> bool:
    """Reserve *channel*'s one publication for the record's assignment.

    Returns ``True`` exactly once per ``(assignment, channel)``: the claim
    is written to the assignment ledger under its lock before anything is
    delivered, so receipt replays, retries, monitor resumes, and marker
    copies never publish twice. Without a ledger (no project or an unsafe
    assignment id) nothing can be deduplicated, so nothing is claimed.
    """
    if not record.assignment_id:
        return False
    ledger_path = ledger_path_for(record.project, record.assignment_id)
    if ledger_path is None:
        return False
    from sase.finalizers.artifacts import write_json_atomic
    from sase.memory.locks import locked_file

    with locked_file(
        ledger_path.with_suffix(".lock"),
        fcntl.LOCK_EX,
        timeout=LEDGER_LOCK_TIMEOUT_SECONDS,
    ):
        ledger = read_ledger(ledger_path, record.assignment_id)
        published = ledger[LEDGER_PUBLISHED_FIELD]
        if channel in published:
            return False
        published[channel] = {
            "artifacts_dir": str(artifacts_dir),
            "status": record.status.status,
            "claimed_at": now_iso(),
        }
        write_json_atomic(ledger_path, ledger)
    return True


def record_commit_expectation_publication(
    record: CommitExpectationRecord,
    channel: str,
    *,
    error: str | None = None,
) -> None:
    """Stamp a claimed publication's delivery outcome; never raises."""
    try:
        if not record.assignment_id:
            return
        ledger_path = ledger_path_for(record.project, record.assignment_id)
        if ledger_path is None:
            return
        from sase.finalizers.artifacts import write_json_atomic
        from sase.memory.locks import locked_file

        with locked_file(
            ledger_path.with_suffix(".lock"),
            fcntl.LOCK_EX,
            timeout=LEDGER_LOCK_TIMEOUT_SECONDS,
        ):
            ledger = read_ledger(ledger_path, record.assignment_id)
            entry = ledger[LEDGER_PUBLISHED_FIELD].get(channel)
            if entry is None:
                return
            entry["delivered"] = error is None
            entry["finished_at"] = now_iso()
            if error is not None:
                entry["error"] = error
            write_json_atomic(ledger_path, ledger)
    except Exception:  # noqa: BLE001 - bookkeeping only.
        _LOGGER.debug("could not record %s publication outcome", channel, exc_info=True)
