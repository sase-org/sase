"""The settlement engine every turn-specific commit-expectation path calls.

Gathers the assignment's facts, asks the sase-core projection for a verdict
once, persists the record and the ledger entry, and publishes a final outcome.
"""

from __future__ import annotations

import fcntl
import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    coerce_commit_expectation,
)
from sase.finalizers._commit_expectation_ledger import (
    LEDGER_LOCK_TIMEOUT_SECONDS,
    ledger_path_for,
    read_ledger,
)
from sase.finalizers._commit_expectation_record import (
    COMMIT_EXPECTATION_STATUS_FILENAME,
    SETTLEMENT_FIELD,
    SETTLEMENT_SCHEMA_VERSION,
    now_iso,
    read_commit_expectation_record,
    str_or_none,
)
from sase.finalizers.commit_expectation_core import (
    CommitExpectationStatus,
    project_session_commit_status,
)
from sase.finalizers.commit_expectation_facts import (
    BeadReader,
    gather_assignment_facts,
    project_name_for_artifacts_dir,
    read_agent_meta,
)

_LOGGER = logging.getLogger(__name__)

COMMIT_EXPECTATION_ERROR_FILENAME = "commit_expectation_error.json"
_PENDING_STATUS = "pending"


def settle_commit_expectation(
    artifacts_dir: str | Path,
    *,
    terminal: str,
    terminal_cause: str | None = None,
    extra_turn_dirs: Iterable[str | Path] = (),
    bead_reader: BeadReader | None = None,
) -> CommitExpectationStatus | None:
    """Settle the assignment stamped on *artifacts_dir*; never raises.

    Returns the persisted status, the already-persisted one on a replay, or
    ``None`` when the turn is unstamped or settlement failed (the failure is
    recorded beside the turn's artifacts).
    """
    try:
        root = Path(artifacts_dir)
        meta = read_agent_meta(root)
        stamp = coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD))
        if stamp is None:
            return None
        existing = read_commit_expectation_record(root)
        if (
            existing is not None
            and existing.assignment_id == stamp["assignment_id"]
            and existing.status.status != _PENDING_STATUS
        ):
            return existing.status
        status = _settle_stamped(
            root,
            meta,
            stamp,
            terminal=terminal,
            terminal_cause=terminal_cause,
            extra_turn_dirs=tuple(str(item) for item in extra_turn_dirs),
            bead_reader=bead_reader,
        )
        if status.status != _PENDING_STATUS:
            _publish_settled_outcome(root)
        return status
    except Exception as exc:  # noqa: BLE001 - warn-only: never block a commit.
        _LOGGER.warning(
            "commit expectation settlement failed for %s", artifacts_dir, exc_info=True
        )
        record_settlement_error(artifacts_dir, exc)
        return None


def _publish_settled_outcome(root: Path) -> None:
    """Send the settled record's notification and bead note; never raises."""
    try:
        from sase.finalizers.commit_expectation_publish import (
            publish_commit_expectation_outcome,
        )

        publish_commit_expectation_outcome(root)
    except Exception:  # noqa: BLE001 - publication is advisory.
        _LOGGER.warning(
            "commit expectation publication failed for %s", root, exc_info=True
        )


def _settle_stamped(
    root: Path,
    meta: Mapping[str, Any],
    stamp: Mapping[str, Any],
    *,
    terminal: str,
    terminal_cause: str | None,
    extra_turn_dirs: tuple[str, ...],
    bead_reader: BeadReader | None,
) -> CommitExpectationStatus:
    assignment_id = str(stamp["assignment_id"])
    project = project_name_for_artifacts_dir(root)
    ledger_path = ledger_path_for(project, assignment_id)
    if ledger_path is None:
        return _project_and_persist(
            root,
            meta,
            stamp,
            project=project,
            terminal=terminal,
            terminal_cause=terminal_cause,
            known_turn_dirs=extra_turn_dirs,
            bead_reader=bead_reader,
        )
    from sase.memory.locks import locked_file

    with locked_file(
        ledger_path.with_suffix(".lock"),
        fcntl.LOCK_EX,
        timeout=LEDGER_LOCK_TIMEOUT_SECONDS,
    ):
        ledger = read_ledger(ledger_path, assignment_id)
        known = [*ledger["turns"], *extra_turn_dirs]
        status = _project_and_persist(
            root,
            meta,
            stamp,
            project=project,
            terminal=terminal,
            terminal_cause=terminal_cause,
            known_turn_dirs=known,
            bead_reader=bead_reader,
        )
        _write_ledger(ledger_path, ledger, root, extra_turn_dirs, status)
    return status


def _project_and_persist(
    root: Path,
    meta: Mapping[str, Any],
    stamp: Mapping[str, Any],
    *,
    project: str | None,
    terminal: str,
    terminal_cause: str | None,
    known_turn_dirs: Iterable[str],
    bead_reader: BeadReader | None,
) -> CommitExpectationStatus:
    gathered = gather_assignment_facts(
        root,
        stamp,
        terminal=terminal,
        terminal_cause=terminal_cause,
        known_turn_dirs=known_turn_dirs,
        bead_reader=bead_reader,
    )
    status = project_session_commit_status(gathered.facts)
    record: dict[str, Any] = dict(status.wire)
    record[SETTLEMENT_FIELD] = {
        "schema_version": SETTLEMENT_SCHEMA_VERSION,
        "assignment_id": str(stamp["assignment_id"]),
        "project": project,
        "source": str(stamp["source"]),
        "inherited_from": stamp.get("inherited_from"),
        "agent_name": str_or_none(meta.get("name")),
        "terminal": terminal,
        "terminal_cause": (terminal_cause or "").strip() or None,
        "settled_at": now_iso(),
        "turn_artifacts_dirs": list(gathered.turn_artifacts_dirs),
        "assigned_bead_id": gathered.assigned_bead_id,
        "diagnostics": list(gathered.diagnostics),
    }
    from sase.finalizers.artifacts import write_json_atomic

    write_json_atomic(root / COMMIT_EXPECTATION_STATUS_FILENAME, record)
    return status


def _write_ledger(
    path: Path,
    ledger: dict[str, Any],
    root: Path,
    extra_turn_dirs: Iterable[str],
    status: CommitExpectationStatus,
) -> None:
    turns: list[str] = list(ledger["turns"])
    for turn in (str(root), *extra_turn_dirs):
        if turn not in turns:
            turns.append(turn)
    ledger["turns"] = turns
    if status.status != _PENDING_STATUS:
        ledger["settlements"] = [
            item
            for item in ledger["settlements"]
            if item.get("artifacts_dir") != str(root)
        ] + [
            {
                "artifacts_dir": str(root),
                "status": status.status,
                "loud": status.loud,
                "summary": status.summary,
                "settled_at": now_iso(),
            }
        ]
    from sase.finalizers.artifacts import write_json_atomic

    write_json_atomic(path, ledger)


def record_settlement_error(artifacts_dir: str | Path, exc: BaseException) -> None:
    try:
        from sase.finalizers.artifacts import write_json_atomic

        root = Path(artifacts_dir)
        if not root.is_dir():
            return
        write_json_atomic(
            root / COMMIT_EXPECTATION_ERROR_FILENAME,
            {
                "schema_version": SETTLEMENT_SCHEMA_VERSION,
                "error": f"{type(exc).__name__}: {exc}",
                "recorded_at": now_iso(),
            },
        )
    except Exception:  # noqa: BLE001 - the log line above is the last resort.
        _LOGGER.debug("could not record commit expectation error", exc_info=True)
