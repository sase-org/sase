"""Shared text and JSON for a settled commit-expectation record.

Every read-only surface (the TUI ⊛ FINAL receipt, ``sase agent show``,
``sase final status``, the loud-status notification, and the assigned-bead
note) renders a record through this module, so all of them use the same
wording. The settlement module owns the record; this module only formats it.

With the ``expected_commit_policy`` flag off, :func:`commit_expectation_enabled`
is false and callers render nothing, which is exactly today's output.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.finalizers.commit_expectation_settlement import (
        CommitExpectationRecord,
    )

#: Label used by the CLI text surfaces.
COMMIT_EXPECTATION_LABEL = "Commit expectation"

#: Status tones: ``loud`` renders amber and notifies, ``neutral`` renders dim,
#: ``quiet`` is shown only on diagnostic CLI surfaces.
TONE_LOUD = "loud"
TONE_NEUTRAL = "neutral"
TONE_QUIET = "quiet"

#: Statuses that mean the session ended without a qualifying commit and say
#: why (or that nobody said why); these are the ones a bead note records.
NO_COMMIT_STATUSES = frozenset({"explained", "unexplained"})

_QUIET_STATUSES = frozenset({"met", "pending", "not_expected"})


def commit_expectation_enabled() -> bool:
    """Return whether the commit-expectation surfaces should render."""
    from sase.axe.commit_expectation_stamp import commit_expectation_policy_enabled

    return commit_expectation_policy_enabled()


def commit_expectation_tone(record: CommitExpectationRecord) -> str:
    """Return the record's tone: loud, neutral, or quiet."""
    status = record.status
    if status.loud:
        return TONE_LOUD
    if status.status in _QUIET_STATUSES:
        return TONE_QUIET
    return TONE_NEUTRAL


def commit_expectation_line(record: CommitExpectationRecord) -> str:
    """Return the one-line outcome, e.g. ``NO COMMIT (blocked): <detail>``.

    No-commit outcomes keep the exact ``NO COMMIT (<kind>): <detail>`` /
    ``NO COMMIT (unexplained): <cause>`` shape so bead notes, receipts, and
    CLI text can all be searched for the same prefix. Adjudication warnings
    (for example ``already_done`` with the assigned bead still open) follow
    after an em dash.
    """
    status = record.status
    kind = status.status
    if kind == "met":
        text = "met · " + _met_counts(status.commit_count, status.deferral_count)
    elif kind == "pending":
        text = "pending · a later turn of this assignment settles it"
    elif kind == "explained":
        text = (
            f"NO COMMIT ({status.reason_kind}): {status.detail}"
            if status.reason_kind and status.detail
            else status.summary
        )
    elif kind == "unexplained":
        text = (
            f"NO COMMIT (unexplained): {status.cause}"
            if status.cause
            else status.summary
        )
    elif kind == "optional_none":
        text = "no commit (optional)"
    elif kind == "unavailable":
        text = f"unavailable · {status.error}" if status.error else status.summary
    elif kind == "not_expected":
        text = "not expected"
    else:
        text = status.summary or kind
    if status.warnings:
        text += " — " + "; ".join(status.warnings)
    return text


def commit_expectation_json(
    record: CommitExpectationRecord,
    *,
    artifacts_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Return the JSON block for CLI ``--format json`` output.

    The core status wire is kept verbatim and the host's settlement
    bookkeeping plus the rendered ``line`` and ``tone`` are added beside it.
    """
    payload: dict[str, Any] = dict(record.status.wire)
    payload["line"] = commit_expectation_line(record)
    payload["tone"] = commit_expectation_tone(record)
    payload["assignment_id"] = record.assignment_id
    payload["terminal"] = record.terminal
    payload["terminal_cause"] = record.terminal_cause
    payload["settled_at"] = record.settled_at
    payload["assigned_bead_id"] = record.assigned_bead_id
    if artifacts_dir is not None:
        payload["artifacts_dir"] = str(artifacts_dir)
    return payload


def _met_counts(commits: int, deferrals: int) -> str:
    parts: list[str] = []
    if commits:
        parts.append(f"{commits} commit" + ("" if commits == 1 else "s"))
    if deferrals:
        parts.append(f"{deferrals} upheld deferral" + ("" if deferrals == 1 else "s"))
    return ", ".join(parts) or "satisfied"


__all__ = [
    "COMMIT_EXPECTATION_LABEL",
    "NO_COMMIT_STATUSES",
    "TONE_LOUD",
    "TONE_NEUTRAL",
    "TONE_QUIET",
    "commit_expectation_enabled",
    "commit_expectation_json",
    "commit_expectation_line",
    "commit_expectation_tone",
]
