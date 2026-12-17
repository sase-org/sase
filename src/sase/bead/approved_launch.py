"""Approved-launch admission adapter: the host-local grant journal facade.

The journal (a sqlite file under the host SASE state directory, never inside
a git store) is the only launch authority. Grants are not a bead field, so a
forged bead field launches nothing. Core owns the admission policy and the
journal mechanics in ``sase_core``; this module only adapts them for sase
callers: identity refusal, config defaults, and evaluator-input assembly.

Every writer refuses inside an agent run and fails closed when the caller
identity cannot be read. Readers (``reservation``, ``status``, ``dry_run``)
never refuse. The TaskTriage tick calls the journal operations directly;
those calls are not agent runs.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone, UTC
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sase.agent.identity import agent_marker_present
from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding

APPROVED_LAUNCH_JOURNAL_FILENAME = "approved_launch.sqlite"
_NEW_YORK = "America/New_York"

_SOURCE_INTAKES = ("on", "off", "tripped")


class ApprovedLaunchRefusal(RuntimeError):
    """An approved-launch writer was called where it must not run."""


def approved_launch_journal_path() -> Path:
    """Return the host-local approved-launch journal path.

    The journal lives directly under the SASE state root, like the other
    machine-local sqlite stores, and never inside a git checkout.
    """
    return sase_home() / APPROVED_LAUNCH_JOURNAL_FILENAME


def _now_unix() -> int:
    return int(time.time())


def _is_agent_caller() -> bool:
    """Return whether the caller runs inside an agent run.

    Fails closed: an unreadable identity counts as an agent run.
    """
    try:
        return bool(agent_marker_present())
    except Exception:  # noqa: BLE001 - refusal fails closed.
        return True


def _refuse_agent_writer(verb: str) -> None:
    """Raise :class:`ApprovedLaunchRefusal` when *verb* runs inside an agent.

    Only two setters exist (the bridge Python API and the human CLI), and
    both refuse here: an agent run never grants, revokes, reports, pauses,
    resumes, or resolves an approved launch. Identity that cannot be read
    also refuses, so a missing identity launches nothing.
    """
    if _is_agent_caller():
        raise ApprovedLaunchRefusal(
            f"sase approved-launch {verb} refuses inside an agent run: "
            "only the bridge job or a human shell may change launch "
            "authority. Grants stay recorded; nothing was changed."
        )


def _human_caller_name() -> str:
    """Return the local username for a human ``by`` stamp.

    Raises :class:`ApprovedLaunchRefusal` when no username can be read, so
    an unattributed grant is never recorded.
    """
    try:
        from sase.agent.identity import resolve_audit_identity

        name = resolve_audit_identity().name
    except Exception as exc:  # noqa: BLE001 - unattributed fails closed.
        raise ApprovedLaunchRefusal(
            "sase approved-launch grant refuses without a readable caller "
            f"identity: {exc}. Nothing was recorded."
        ) from exc
    if not name or name == "unknown":
        raise ApprovedLaunchRefusal(
            "sase approved-launch grant refuses without a readable caller "
            "identity (pass --by with an explicit identity). Nothing was "
            "recorded."
        )
    return name


def grant(
    project: str,
    bead_id: str,
    *,
    request_id: str,
    generation: int,
    via: str,
    by: str | None = None,
    granted_at: int | None = None,
    journal_path: Path | str | None = None,
) -> dict[str, Any]:
    """Record one approved-launch grant, idempotently.

    An exact retry returns the prior row. A second grant for the same
    ``(project, request_id)`` with a different bead or generation is
    refused as a collision. Refuses inside an agent run.
    """
    _refuse_agent_writer("grant")
    binding = require_rust_binding("approved_launch_grant")
    payload: dict[str, Any] = binding(
        str(journal_path or approved_launch_journal_path()),
        {
            "project": project,
            "bead_id": bead_id,
            "request_id": request_id,
            "generation": int(generation),
            "via": via,
            "by": by if by else f"human:{_human_caller_name()}",
            "granted_at": (int(granted_at) if granted_at is not None else _now_unix()),
            "state": "granted",
        },
    )
    return payload


def revoke(
    project: str,
    request_id: str,
    *,
    journal_path: Path | str | None = None,
) -> dict[str, Any]:
    """Revoke a not-yet-launched grant. Refuses inside an agent run."""
    _refuse_agent_writer("revoke")
    binding = require_rust_binding("approved_launch_revoke")
    payload: dict[str, Any] = binding(
        str(journal_path or approved_launch_journal_path()),
        project,
        request_id,
    )
    return payload


def retire_grant(
    project: str,
    request_id: str,
    *,
    journal_path: Path | str | None = None,
) -> dict[str, Any]:
    """Retire a grant whose bead no longer needs admission.

    Called by the admission tick for retired verdicts; not a human verb.
    """
    binding = require_rust_binding("approved_launch_retire")
    payload: dict[str, Any] = binding(
        str(journal_path or approved_launch_journal_path()),
        project,
        request_id,
    )
    return payload


# symvision: https://github.com/bobs-org/sase-bob.git
def report_source(
    via: str,
    *,
    intake: str,
    unreviewed: int,
    observed_at: int | None = None,
    journal_path: Path | str | None = None,
) -> dict[str, Any]:
    """Record one bridge source report. Refuses inside an agent run.

    ``intake`` is ``on``, ``off``, or ``tripped``. A report older than the
    configured ``report_max_age`` holds every grant from that source.
    """
    _refuse_agent_writer("report-source")
    if intake not in _SOURCE_INTAKES:
        raise ValueError(
            f"intake must be one of {', '.join(_SOURCE_INTAKES)}: {intake!r}"
        )
    binding = require_rust_binding("approved_launch_report_source")
    payload: dict[str, Any] = binding(
        str(journal_path or approved_launch_journal_path()),
        {
            "via": via,
            "intake": intake,
            "unreviewed": int(unreviewed),
            "observed_at": (
                int(observed_at) if observed_at is not None else _now_unix()
            ),
        },
    )
    return payload


def pause(
    reason: str,
    *,
    at_unix: int | None = None,
    journal_path: Path | str | None = None,
) -> None:
    """Pause admission durably. Refuses inside an agent run."""
    _refuse_agent_writer("pause")
    if not reason.strip():
        raise ValueError("pause needs a non-empty reason")
    binding = require_rust_binding("approved_launch_pause")
    binding(
        str(journal_path or approved_launch_journal_path()),
        int(at_unix) if at_unix is not None else _now_unix(),
    )


def resume(
    *,
    at_unix: int | None = None,
    journal_path: Path | str | None = None,
) -> None:
    """Resume admission durably. Refuses inside an agent run."""
    _refuse_agent_writer("resume")
    binding = require_rust_binding("approved_launch_resume")
    binding(
        str(journal_path or approved_launch_journal_path()),
        int(at_unix) if at_unix is not None else _now_unix(),
    )


# symvision: https://github.com/bobs-org/sase-bob.git
def reservation(
    project: str,
    request_id: str,
    *,
    journal_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return the reservation for ``(project, request_id)``, if any."""
    snapshot = status(journal_path=journal_path)
    for row in snapshot.get("reservations", []):
        if (
            isinstance(row, dict)
            and row.get("project") == project
            and row.get("request_id") == request_id
        ):
            return dict(row)
    return None


def status(
    *,
    journal_path: Path | str | None = None,
) -> dict[str, Any]:
    """Return the journal snapshot: pause state, grants, reports, counts."""
    binding = require_rust_binding("approved_launch_status")
    payload: dict[str, Any] = binding(
        str(journal_path or approved_launch_journal_path())
    )
    return payload


def _new_york_day(when_unix: int | None = None) -> str:
    """Return the ``YYYY-MM-DD`` New York day for *when_unix* (now by default)."""
    moment = datetime.fromtimestamp(
        _now_unix() if when_unix is None else int(when_unix),
        tz=UTC,
    ).astimezone(ZoneInfo(_NEW_YORK))
    return moment.strftime("%Y-%m-%d")


def _daily_admitted_count(
    snapshot: dict[str, Any] | None = None,
    *,
    day: str | None = None,
    journal_path: Path | str | None = None,
) -> int:
    """Return today's admitted count from a status snapshot."""
    rows = (
        snapshot if snapshot is not None else status(journal_path=journal_path)
    ).get("daily_counts", [])
    wanted = day or _new_york_day()
    for row in rows:
        if isinstance(row, dict) and row.get("day") == wanted:
            try:
                return int(row.get("count", 0))
            except (TypeError, ValueError):
                return 0
    return 0


def _admission_config() -> dict[str, int]:
    """Return the configured admission caps in core wire units."""
    from sase.bead.config import (
        get_approved_launch_daily_cap,
        get_approved_launch_report_max_age_seconds,
        get_approved_launch_tick_cap,
        get_approved_launch_unreviewed_hold,
    )

    return {
        "daily_cap": get_approved_launch_daily_cap(),
        "tick_cap": get_approved_launch_tick_cap(),
        "unreviewed_hold": get_approved_launch_unreviewed_hold(),
        "report_max_age_seconds": (get_approved_launch_report_max_age_seconds()),
    }


def issue_to_evaluator_dict(issue: Any) -> dict[str, Any]:
    """Return the minimal bead wire dict the admission evaluator reads.

    Only the identity, status, and dependency edges matter; every other
    wire field keeps its core default.
    """
    wire_status = (
        issue.status.value if hasattr(issue.status, "value") else str(issue.status)
    )
    dependencies = [
        {
            "issue_id": getattr(dep, "issue_id", "") or "",
            "depends_on_id": getattr(dep, "depends_on_id", "") or "",
        }
        for dep in (getattr(issue, "dependencies", None) or [])
        if getattr(dep, "depends_on_id", "")
    ]
    return {
        "id": issue.id,
        "title": getattr(issue, "title", "") or "",
        "status": wire_status,
        "dependencies": dependencies,
    }


def build_evaluation_input(
    *,
    project_beads: list[dict[str, Any]],
    launch_proofs: list[dict[str, Any]] | None = None,
    tick_admitted: int = 0,
    snapshot: dict[str, Any] | None = None,
    journal_path: Path | str | None = None,
) -> dict[str, Any]:
    """Assemble the admission evaluator input from journal and bead facts."""
    live = snapshot if snapshot is not None else status(journal_path=journal_path)
    return {
        "grants": list(live.get("grants", [])),
        "project_beads": list(project_beads),
        "launch_proofs": list(launch_proofs or []),
        "source_reports": list(live.get("source_reports", [])),
        "reservations": list(live.get("reservations", [])),
        "paused": bool(live.get("paused", False)),
        "daily_admitted": _daily_admitted_count(live),
        "tick_admitted": int(tick_admitted),
        "config": _admission_config(),
    }


def evaluate(
    evaluation_input: dict[str, Any],
    *,
    now_unix: int | None = None,
) -> list[dict[str, Any]]:
    """Evaluate admission without mutating the journal."""
    binding = require_rust_binding("approved_launch_evaluate_admission")
    payload: list[dict[str, Any]] = binding(
        evaluation_input, int(now_unix) if now_unix is not None else _now_unix()
    )
    return payload


def dry_run(
    *,
    project_beads: list[dict[str, Any]],
    launch_proofs: list[dict[str, Any]] | None = None,
    snapshot: dict[str, Any] | None = None,
    journal_path: Path | str | None = None,
    now_unix: int | None = None,
) -> list[dict[str, Any]]:
    """Evaluate admission without mutating the journal or submitting."""
    binding = require_rust_binding("approved_launch_dry_run")
    payload: list[dict[str, Any]] = binding(
        build_evaluation_input(
            project_beads=project_beads,
            launch_proofs=launch_proofs,
            snapshot=snapshot,
            journal_path=journal_path,
        ),
        int(now_unix) if now_unix is not None else _now_unix(),
    )
    return payload


def resolve(
    bead_id: str,
    *,
    launched: bool,
    journal_path: Path | str | None = None,
) -> dict[str, Any]:
    """Resolve a stuck reservation for *bead_id* by hand.

    When *launched* is true the reservation is marked launched from its
    proven launch; otherwise it is released so the next pass re-evaluates
    the grant. Refuses inside an agent run.
    """
    _refuse_agent_writer("resolve")
    live = status(journal_path=journal_path)
    match = _find_open_reservation(live, bead_id)
    if match is None:
        raise LookupError(
            f"no open approved-launch reservation names {bead_id}: nothing was changed"
        )
    project = str(match["project"])
    request_id = str(match["request_id"])
    path = str(journal_path or approved_launch_journal_path())
    if launched:
        binding = require_rust_binding("approved_launch_mark_launched")
        payload: dict[str, Any] = binding(path, project, request_id, None, _now_unix())
        return payload
    release_binding = require_rust_binding("approved_launch_release")
    released: dict[str, Any] = release_binding(path, project, request_id)
    return released


def _find_open_reservation(
    snapshot: dict[str, Any], bead_id: str
) -> dict[str, Any] | None:
    """Return the open reservation naming *bead_id*, if exactly one exists."""
    candidates = [
        row
        for row in snapshot.get("reservations", [])
        if isinstance(row, dict)
        and _same_bead(row.get("bead_id"), bead_id)
        and row.get("state") in ("reserved", "submitted")
    ]
    if len(candidates) != 1:
        return None
    return dict(candidates[0])


def _same_bead(stored: Any, given: str) -> bool:
    """Return whether a stored bead id matches a full id or its suffix."""
    if not isinstance(stored, str) or not stored:
        return False
    if stored == given:
        return True
    return stored.rsplit("-", 1)[-1] == given


__all__ = [
    "APPROVED_LAUNCH_JOURNAL_FILENAME",
    "ApprovedLaunchRefusal",
    "approved_launch_journal_path",
    "build_evaluation_input",
    "dry_run",
    "evaluate",
    "grant",
    "issue_to_evaluator_dict",
    "pause",
    "report_source",
    "reservation",
    "resolve",
    "resume",
    "retire_grant",
    "revoke",
    "status",
]
