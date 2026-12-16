"""Settle a stamped assignment's commit expectation once its work settles.

Every completion path calls in here after its own outcome is final:

- the agent runner's finalize step calls
  :func:`settle_agent_turn_commit_expectation` once the loop outcome, done
  marker, and staged-handoff classification are written;
- the monitor supervisor and its recovery sweeps call
  :func:`settle_monitor_turn_commit_expectation` once the monitor's follow-up
  disposition (launched, host-completed, suppressed, refused, or none) is
  recorded;
- gate-turn settlement calls :func:`settle_gate_turn_commit_expectation`
  once a gate member is terminal and its follow-up disposition (launched,
  suppressed, failed, or none) is recorded.

Each call gathers the assignment's session-span facts
(:mod:`sase.finalizers.commit_expectation_facts`), asks the sase-core
projection for a verdict exactly once, and persists one
``commit_expectation_status.json`` record in the turn's artifacts directory.
The record is the core status wire dict plus a ``settlement`` block naming the
project, assignment, and turns it covers. Every surface (TUI chip, receipt,
notification, bead note, CLI status) reads it through
:func:`read_commit_expectation_record`.

A per-assignment ledger under the project's state directory registers every
turn that reached settlement, so a later turn finds earlier turns even when no
metadata link reaches them, and the ledger's settlement block keeps
re-settlement idempotent.

Settlement is warn-only and fail-open: for an unstamped turn nothing runs;
any exception is logged, written to ``commit_expectation_error.json``, and
swallowed, so a commit is never blocked or failed by this module.
"""

from __future__ import annotations

import fcntl
import json
import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    coerce_commit_expectation,
)
from sase.finalizers.commit_expectation_core import (
    CommitExpectationStatus,
    commit_expectation_status_from_dict,
    project_session_commit_status,
)
from sase.finalizers.commit_expectation_facts import (
    TERMINAL_DEAD_CHAIN,
    TERMINAL_HANDOFF_PENDING,
    TERMINAL_SETTLED,
    BeadReader,
    gather_assignment_facts,
    project_name_for_artifacts_dir,
    read_agent_meta,
)

_LOGGER = logging.getLogger(__name__)

COMMIT_EXPECTATION_STATUS_FILENAME = "commit_expectation_status.json"
COMMIT_EXPECTATION_ERROR_FILENAME = "commit_expectation_error.json"
COMMIT_EXPECTATION_LEDGER_DIRNAME = "commit_expectation"
LEDGER_PUBLISHED_FIELD = "published"
SETTLEMENT_FIELD = "settlement"
SETTLEMENT_SCHEMA_VERSION = 1
_LEDGER_LOCK_TIMEOUT_SECONDS = 10.0
_SAFE_ASSIGNMENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_PENDING_STATUS = "pending"

# Agent loop outcomes whose next turn continues the same assignment.
_HANDOFF_LOOP_OUTCOMES = frozenset({"monitored", "gated", "failed_retried"})
# Agent loop outcomes that end the assignment's work normally.
_SETTLED_LOOP_OUTCOMES = frozenset(
    {"completed", "noop", "epic_approved", "plan_committed"}
)
_LAUNCHED_FOLLOWUP_OUTCOMES = frozenset({"launched", "launched-degraded"})
_MONITOR_HOST_COMPLETED_OUTCOME = "host-completed"
_GATE_LAUNCH_FAILED_OUTCOMES = frozenset({"failed", "not-launchable"})
_GATE_ANSWERED_STATES = frozenset({"answered", "completed"})
# Turn states whose own name already says why no follow-up ran.
_SELF_EXPLAINING_TURN_STATES = frozenset({"lost", "stopped"})


@dataclass(frozen=True)
class CommitExpectationRecord:
    """One persisted settlement: the core status plus its host bookkeeping."""

    status: CommitExpectationStatus
    assignment_id: str | None
    project: str | None
    terminal: str | None
    terminal_cause: str | None
    settled_at: str | None
    turn_artifacts_dirs: tuple[str, ...]
    assigned_bead_id: str | None
    diagnostics: tuple[str, ...]


def read_commit_expectation_record(
    artifacts_dir: str | Path,
) -> CommitExpectationRecord | None:
    """Return the persisted record for *artifacts_dir*, or ``None``.

    A missing, unreadable, or malformed record reads as ``None`` so every
    surface falls back to today's rendering.
    """
    try:
        payload = json.loads(
            (Path(artifacts_dir) / COMMIT_EXPECTATION_STATUS_FILENAME).read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return commit_expectation_record_from_payload(payload)


def commit_expectation_record_from_payload(
    payload: object,
) -> CommitExpectationRecord | None:
    """Rehydrate an already-parsed ``commit_expectation_status.json`` payload.

    Lets callers that own a cached JSON reader (the TUI's artifact-file
    cache) skip a second disk read. A malformed payload reads as ``None``.
    """
    if not isinstance(payload, Mapping):
        return None
    settlement = payload.get(SETTLEMENT_FIELD)
    block = settlement if isinstance(settlement, Mapping) else {}
    try:
        status = commit_expectation_status_from_dict(
            {key: value for key, value in payload.items() if key != SETTLEMENT_FIELD}
        )
    except (ValueError, KeyError, TypeError):
        return None
    return CommitExpectationRecord(
        status=status,
        assignment_id=_str_or_none(block.get("assignment_id")),
        project=_str_or_none(block.get("project")),
        terminal=_str_or_none(block.get("terminal")),
        terminal_cause=_str_or_none(block.get("terminal_cause")),
        settled_at=_str_or_none(block.get("settled_at")),
        turn_artifacts_dirs=_str_tuple(block.get("turn_artifacts_dirs")),
        assigned_bead_id=_str_or_none(block.get("assigned_bead_id")),
        diagnostics=_str_tuple(block.get("diagnostics")),
    )


def _settle_commit_expectation(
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
        _record_error(artifacts_dir, exc)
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


def settle_agent_turn_commit_expectation(
    artifacts_dir: str,
    *,
    loop_outcome: str | None,
    extra_turn_dirs: Iterable[str] = (),
) -> CommitExpectationStatus | None:
    """Settle after the agent runner's finalize step; never raises.

    A monitor, gate, or spawn-on-retry handoff, or an adopted staged handoff
    whose detached successor carries the same assignment, settles
    ``pending``; a normal finish settles now; anything else (failed, killed,
    hijacked, rejected plan, ...) ends the chain with that outcome as cause.
    """
    try:
        terminal, cause = _agent_terminal(artifacts_dir, loop_outcome)
    except Exception as exc:  # noqa: BLE001 - warn-only: never block a commit.
        _LOGGER.warning(
            "commit expectation classification failed for %s",
            artifacts_dir,
            exc_info=True,
        )
        _record_error(artifacts_dir, exc)
        return None
    return _settle_commit_expectation(
        artifacts_dir,
        terminal=terminal,
        terminal_cause=cause,
        extra_turn_dirs=extra_turn_dirs,
    )


def settle_monitor_turn_commit_expectation(
    artifacts_dir: str,
    *,
    hijacked: bool = False,
) -> CommitExpectationStatus | None:
    """Settle after a monitor member's follow-up disposition; never raises.

    Reads the disposition the monitor settlement already persisted: a
    launched follow-up inherits the assignment (``pending``), a host-completed
    prepared monitor settles now, and anything else (stopped, lost, refused,
    no ``--next``) ends the chain with that cause. A hijacked monitor ends
    the chain as ``--mon hijacked``.
    """
    try:
        terminal, cause = _monitor_terminal(
            read_agent_meta(artifacts_dir), hijacked=hijacked
        )
    except Exception as exc:  # noqa: BLE001 - warn-only: never block a commit.
        _LOGGER.warning(
            "commit expectation classification failed for %s",
            artifacts_dir,
            exc_info=True,
        )
        _record_error(artifacts_dir, exc)
        return None
    return _settle_commit_expectation(
        artifacts_dir, terminal=terminal, terminal_cause=cause
    )


def settle_gate_turn_commit_expectation(
    artifacts_dir: str,
    *,
    hijacked: bool = False,
) -> CommitExpectationStatus | None:
    """Settle after a terminal gate member's follow-up disposition; never raises.

    A launched follow-up inherits the assignment (``pending``); a gate that
    ends with no follow-up (an unanswered reserved state with no declared
    branch, ``prompt: null``, or a failed launch) ends the chain with that
    cause. A hijacked gate ends the chain as ``--gate hijacked``. Unstamped
    members, such as planners' plan-approval gates, return before any write.
    """
    try:
        meta = read_agent_meta(artifacts_dir)
        if coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD)) is None:
            return None
        terminal, cause = _gate_terminal(meta, hijacked=hijacked)
    except Exception as exc:  # noqa: BLE001 - warn-only: never block a commit.
        _LOGGER.warning(
            "commit expectation classification failed for %s",
            artifacts_dir,
            exc_info=True,
        )
        _record_error(artifacts_dir, exc)
        return None
    return _settle_commit_expectation(
        artifacts_dir, terminal=terminal, terminal_cause=cause
    )


def unlaunched_monitor_cause(role_suffix: str | None = None) -> str:
    """Return the dead-chain cause of a monitor that settles with no follow-up.

    The live ``sase final context`` advisory predicts a staged monitor's
    settlement before it runs, so the state reads as ``settled``.
    """
    return _monitor_terminal({"role_suffix": role_suffix})[1] or ""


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
    ledger_path = _ledger_path(project, assignment_id)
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
        timeout=_LEDGER_LOCK_TIMEOUT_SECONDS,
    ):
        ledger = _read_ledger(ledger_path, assignment_id)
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
        "agent_name": _str_or_none(meta.get("name")),
        "terminal": terminal,
        "terminal_cause": (terminal_cause or "").strip() or None,
        "settled_at": _now_iso(),
        "turn_artifacts_dirs": list(gathered.turn_artifacts_dirs),
        "assigned_bead_id": gathered.assigned_bead_id,
        "diagnostics": list(gathered.diagnostics),
    }
    from sase.finalizers.artifacts import write_json_atomic

    write_json_atomic(root / COMMIT_EXPECTATION_STATUS_FILENAME, record)
    return status


def _agent_terminal(
    artifacts_dir: str,
    loop_outcome: str | None,
) -> tuple[str, str | None]:
    outcome = (loop_outcome or "").strip() or "unknown"
    if outcome in _HANDOFF_LOOP_OUTCOMES:
        return TERMINAL_HANDOFF_PENDING, None
    if outcome in _SETTLED_LOOP_OUTCOMES:
        if _detached_successor_inherits(artifacts_dir):
            return TERMINAL_HANDOFF_PENDING, None
        return TERMINAL_SETTLED, None
    return TERMINAL_DEAD_CHAIN, f"agent {outcome}"


def _detached_successor_inherits(artifacts_dir: str) -> bool:
    """Return whether an adopted handoff launched a same-assignment successor."""
    from sase.agent._staged_handoff_receipts import read_adoption_receipt

    own = read_agent_meta(artifacts_dir)
    stamp = coerce_commit_expectation(own.get(COMMIT_EXPECTATION_FIELD))
    if stamp is None:
        return False
    try:
        receipt = read_adoption_receipt(artifacts_dir)
    except Exception:  # noqa: BLE001 - an unreadable receipt proves nothing.
        return False
    if not isinstance(receipt, Mapping) or receipt.get("outcome") != "adopted":
        return False
    refs = receipt.get("refs")
    if not isinstance(refs, Mapping):
        return False
    own_dir = Path(artifacts_dir).resolve(strict=False)
    for key in ("successor_artifacts_dir", "member_artifacts_dir"):
        candidate = refs.get(key)
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        if Path(candidate).resolve(strict=False) == own_dir:
            continue
        successor = coerce_commit_expectation(
            read_agent_meta(candidate).get(COMMIT_EXPECTATION_FIELD)
        )
        if successor is not None and (
            successor["assignment_id"] == stamp["assignment_id"]
        ):
            return True
    return False


def _monitor_terminal(
    meta: Mapping[str, Any],
    *,
    hijacked: bool = False,
) -> tuple[str, str | None]:
    suffix = _role_suffix(meta, "mon")
    if hijacked:
        return TERMINAL_DEAD_CHAIN, f"--{suffix} hijacked"
    outcome = _str_or_none(meta.get("monitor_followup_outcome"))
    if outcome in _LAUNCHED_FOLLOWUP_OUTCOMES:
        return TERMINAL_HANDOFF_PENDING, None
    if outcome == _MONITOR_HOST_COMPLETED_OUTCOME:
        return TERMINAL_SETTLED, None
    state = _str_or_none(meta.get("monitor_state")) or "settled"
    cause = f"--{suffix} {state}"
    if outcome == "not-launchable" and state not in _SELF_EXPLAINING_TURN_STATES:
        cause += " (follow-up not launched)"
    elif outcome is None and not _str_or_none(meta.get("monitor_next_action")):
        cause += " (no --next)"
    return TERMINAL_DEAD_CHAIN, cause


def _gate_terminal(
    meta: Mapping[str, Any],
    *,
    hijacked: bool = False,
) -> tuple[str, str | None]:
    suffix = _role_suffix(meta, "gate")
    if hijacked:
        return TERMINAL_DEAD_CHAIN, f"--{suffix} hijacked"
    outcome = _str_or_none(meta.get("gate_followup_outcome"))
    state = _str_or_none(meta.get("gate_state")) or "settled"
    requested = _str_or_none(meta.get("gate_next_action")) is not None
    if outcome in _LAUNCHED_FOLLOWUP_OUTCOMES:
        return TERMINAL_HANDOFF_PENDING, None
    # Outside a stop, ``suppressed`` without a hijack means the creator was
    # still live and continues in-process; a requested follow-up with no
    # recorded disposition means the core refused to pick between ambiguous
    # successors. Either way a live turn may still carry the assignment.
    if (outcome == "suppressed" and state != "stopped") or (
        outcome is None and requested
    ):
        return TERMINAL_HANDOFF_PENDING, None
    cause = f"--{suffix} {state}"
    selected = meta.get("gate_selected_option_ids")
    if state in _GATE_ANSWERED_STATES and isinstance(selected, list):
        options = ",".join(str(item) for item in selected if str(item).strip())
        if options:
            cause += f" {options}"
    if (
        outcome in _GATE_LAUNCH_FAILED_OUTCOMES
        and state not in _SELF_EXPLAINING_TURN_STATES
    ):
        cause += " (follow-up not launched)"
    elif outcome is None:
        cause += " (no follow-up)"
    return TERMINAL_DEAD_CHAIN, cause


def _role_suffix(meta: Mapping[str, Any], default: str) -> str:
    """Return the member's suffix without dashes (metadata stores ``--mon``)."""
    raw = _str_or_none(meta.get("role_suffix")) or ""
    return raw.lstrip("-") or default


def _ledger_path(project: str | None, assignment_id: str) -> Path | None:
    if not project or not _SAFE_ASSIGNMENT_ID.match(assignment_id):
        return None
    from sase.core.paths import sase_projects_dir

    directory = sase_projects_dir() / project / COMMIT_EXPECTATION_LEDGER_DIRNAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{assignment_id}.json"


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
        return tuple(_read_ledger(path, assignment_id)["turns"])
    except Exception:  # noqa: BLE001 - the ledger only widens the turn walk.
        _LOGGER.debug("could not read commit expectation ledger", exc_info=True)
        return ()


def _read_ledger(path: Path, assignment_id: str) -> dict[str, Any]:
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
    empty["turns"] = list(_str_tuple(payload.get("turns")))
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
                "settled_at": _now_iso(),
            }
        ]
    from sase.finalizers.artifacts import write_json_atomic

    write_json_atomic(path, ledger)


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
    ledger_path = _ledger_path(record.project, record.assignment_id)
    if ledger_path is None:
        return False
    from sase.finalizers.artifacts import write_json_atomic
    from sase.memory.locks import locked_file

    with locked_file(
        ledger_path.with_suffix(".lock"),
        fcntl.LOCK_EX,
        timeout=_LEDGER_LOCK_TIMEOUT_SECONDS,
    ):
        ledger = _read_ledger(ledger_path, record.assignment_id)
        published = ledger[LEDGER_PUBLISHED_FIELD]
        if channel in published:
            return False
        published[channel] = {
            "artifacts_dir": str(artifacts_dir),
            "status": record.status.status,
            "claimed_at": _now_iso(),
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
        ledger_path = _ledger_path(record.project, record.assignment_id)
        if ledger_path is None:
            return
        from sase.finalizers.artifacts import write_json_atomic
        from sase.memory.locks import locked_file

        with locked_file(
            ledger_path.with_suffix(".lock"),
            fcntl.LOCK_EX,
            timeout=_LEDGER_LOCK_TIMEOUT_SECONDS,
        ):
            ledger = _read_ledger(ledger_path, record.assignment_id)
            entry = ledger[LEDGER_PUBLISHED_FIELD].get(channel)
            if entry is None:
                return
            entry["delivered"] = error is None
            entry["finished_at"] = _now_iso()
            if error is not None:
                entry["error"] = error
            write_json_atomic(ledger_path, ledger)
    except Exception:  # noqa: BLE001 - bookkeeping only.
        _LOGGER.debug("could not record %s publication outcome", channel, exc_info=True)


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
            ledger = _read_ledger(ledger_path, assignment_id)
            for entry in reversed(ledger["settlements"]):
                candidate_dir = _str_or_none(entry.get("artifacts_dir"))
                if candidate_dir is None:
                    continue
                candidate = read_commit_expectation_record(candidate_dir)
                if candidate is not None and candidate.assignment_id == assignment_id:
                    return Path(candidate_dir), candidate
    if own is None:
        return None
    return root, own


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


def _record_error(artifacts_dir: str | Path, exc: BaseException) -> None:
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
                "recorded_at": _now_iso(),
            },
        )
    except Exception:  # noqa: BLE001 - the log line above is the last resort.
        _LOGGER.debug("could not record commit expectation error", exc_info=True)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _str_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


__all__ = [
    "COMMIT_EXPECTATION_ERROR_FILENAME",
    "COMMIT_EXPECTATION_LEDGER_DIRNAME",
    "COMMIT_EXPECTATION_STATUS_FILENAME",
    "CommitExpectationRecord",
    "claim_commit_expectation_publication",
    "commit_expectation_record_from_payload",
    "latest_commit_expectation_record",
    "read_commit_expectation_record",
    "record_commit_expectation_publication",
    "recorded_assignment_turn_dirs",
    "settle_agent_turn_commit_expectation",
    "settle_gate_turn_commit_expectation",
    "settle_monitor_turn_commit_expectation",
    "unlaunched_monitor_cause",
]
