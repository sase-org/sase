"""Thin adapter over the sase-core commit-expectation projection.

sase-core owns the policy: which commit markers qualify, how a reserved
``NO_COMMIT_REASON`` output variable is validated, and how one stamped
assignment's facts project to a typed status record. This module only
converts between Python values and the core wire dicts.

The facts mapping passed to :func:`project_session_commit_status` is the
``CommitExpectationFactsWire`` shape::

    {
        "schema_version": 1,
        "mode": "required" | "optional" | "absent",
        "markers": [{"method", "run_id", "cwd", "commit_sha", "result",
                     "pushed", "settled", "superseded_by", "beads_sidecar"}],
        "upheld_deferrals": [{"reason", "repo"}],
        "no_commit_reason": "<kind>: <detail>" | None,
        "assigned_bead": {"id", "state": "open" | "closed",
                          "closed_by_session"} | None,
        "terminal": "settled" | "handoff_pending" | "dead_chain",
        "terminal_cause": "--mon stopped" | None,
        "evidence_errors": ["..."],
    }

Every key except ``schema_version`` is optional; the core rejects unknown
keys and a mismatched schema version with ``ValueError``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sase.core.rust import require_rust_binding

COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION = 1
NO_COMMIT_REASON_VAR = "NO_COMMIT_REASON"
NO_COMMIT_REASON_KINDS = (
    "already_done",
    "no_change_needed",
    "non_repository_work",
    "delegated",
    "blocked",
    "incomplete",
)
LOUD_NO_COMMIT_REASON_KINDS = frozenset({"blocked", "incomplete"})
COMMIT_EXPECTATION_STATUSES = (
    "not_expected",
    "met",
    "pending",
    "explained",
    "optional_none",
    "unexplained",
    "unavailable",
)


@dataclass(frozen=True)
class NoCommitReasonCheck:
    """Verdict for one raw ``NO_COMMIT_REASON`` value."""

    valid: bool
    kind: str | None = None
    detail: str | None = None
    error_code: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class CommitExpectationStatus:
    """One settled commit-expectation status record.

    ``wire`` keeps the core's exact wire dict so callers can persist it
    verbatim; the typed fields are read-only conveniences over it.
    """

    status: str
    mode: str
    loud: bool
    summary: str
    commit_count: int = 0
    deferral_count: int = 0
    reason_kind: str | None = None
    detail: str | None = None
    warnings: tuple[str, ...] = ()
    cause_code: str | None = None
    cause: str | None = None
    error: str | None = None
    schema_version: int = COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION
    wire: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


def parse_no_commit_reason(raw: str) -> NoCommitReasonCheck:
    """Validate a raw ``NO_COMMIT_REASON`` value; never raises for bad text."""

    binding = require_rust_binding("parse_no_commit_reason")
    payload = binding(str(raw))
    if not isinstance(payload, dict):
        raise TypeError("parse_no_commit_reason returned a non-mapping")
    return NoCommitReasonCheck(
        valid=bool(payload["valid"]),
        kind=_optional_str(payload.get("kind")),
        detail=_optional_str(payload.get("detail")),
        error_code=_optional_str(payload.get("error_code")),
        error=_optional_str(payload.get("error")),
    )


def project_session_commit_status(
    facts: Mapping[str, Any],
) -> CommitExpectationStatus:
    """Project one stamped assignment's facts to a status record."""

    binding = require_rust_binding("project_session_commit_status")
    payload = binding(dict(facts))
    if not isinstance(payload, dict):
        raise TypeError("project_session_commit_status returned a non-mapping")
    return commit_expectation_status_from_dict(payload)


def commit_expectation_status_from_dict(
    data: Mapping[str, Any],
) -> CommitExpectationStatus:
    """Rehydrate a status record from its persisted core wire dict."""

    status = str(data["status"])
    if status not in COMMIT_EXPECTATION_STATUSES:
        raise ValueError(f"unknown commit expectation status {status!r}")
    warnings = data.get("warnings") or ()
    if isinstance(warnings, str) or not isinstance(warnings, (list, tuple)):
        raise ValueError("commit expectation warnings must be a list")
    return CommitExpectationStatus(
        status=status,
        mode=str(data["mode"]),
        loud=bool(data["loud"]),
        summary=str(data.get("summary") or ""),
        commit_count=int(data.get("commit_count") or 0),
        deferral_count=int(data.get("deferral_count") or 0),
        reason_kind=_optional_str(data.get("reason_kind")),
        detail=_optional_str(data.get("detail")),
        warnings=tuple(str(item) for item in warnings),
        cause_code=_optional_str(data.get("cause_code")),
        cause=_optional_str(data.get("cause")),
        error=_optional_str(data.get("error")),
        schema_version=int(
            data.get("schema_version", COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION)
        ),
        wire=dict(data),
    )


def _optional_str(value: Any) -> str | None:
    return None if value is None else str(value)


__all__ = [
    "COMMIT_EXPECTATION_STATUSES",
    "COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION",
    "CommitExpectationStatus",
    "LOUD_NO_COMMIT_REASON_KINDS",
    "NO_COMMIT_REASON_KINDS",
    "NO_COMMIT_REASON_VAR",
    "NoCommitReasonCheck",
    "commit_expectation_status_from_dict",
    "parse_no_commit_reason",
    "project_session_commit_status",
]
