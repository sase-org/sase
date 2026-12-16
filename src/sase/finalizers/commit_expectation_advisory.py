"""Live ``commit_expectation`` advisory for ``sase final context``.

``sase final context`` publishes this block as a top-level sibling of
``unscanned_writes``. It sits outside the finalizer context wire, so it never
changes the context digest or ``submission_required``.

The block appears only when all of these hold:

- the turn carries a host-stamped ``commit_expectation`` in ``required`` mode
  (opted-out ``optional`` work is never asked for a reason);
- this turn has no pending commit: no dirty non-SDD repository that the
  declaration would commit;
- no staged handoff continues the assignment (see below);
- the live projection over the assignment's turns so far is not ``met``.

So a committing agent sees nothing new. When the block appears, it reports the
live status, why, and the single next action. When the expectation is
unsatisfied, it also carries the fix-or-gate ladder, which ends with a typed
``NO_COMMIT_REASON`` as the last resort.

A staged handoff usually stays silent: its successor inherits the expectation,
and a gate's, question's, or plan's outcome is not known yet. A staged monitor
with neither a follow-up on success (``--next``) nor a prepared completion has
no successor, though: it settles as a dead chain, which no typed reason can
explain. Its block predicts that loud ``unexplained`` settlement and says how
to avoid it instead of offering the ladder.

The advisory is warn-only and fail-open: any error omits the block and logs a
warning, so ``sase final context`` behaves exactly as it did before this
feature.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    MODE_REQUIRED,
    coerce_commit_expectation,
)
from sase.finalizers.commit_expectation_core import (
    LOUD_NO_COMMIT_REASON_KINDS,
    NO_COMMIT_REASON_KINDS,
    NO_COMMIT_REASON_VAR,
    CommitExpectationStatus,
    NoCommitReasonCheck,
    parse_no_commit_reason,
    project_session_commit_status,
)
from sase.finalizers.commit_expectation_facts import (
    TERMINAL_DEAD_CHAIN,
    TERMINAL_SETTLED,
    BeadReader,
    gather_assignment_facts,
    read_agent_meta,
)
from sase.finalizers.commit_expectation_settlement import (
    recorded_assignment_turn_dirs,
    unlaunched_monitor_cause,
)

_LOGGER = logging.getLogger(__name__)

COMMIT_EXPECTATION_ADVISORY_FIELD = "commit_expectation"
COMMIT_EXPECTATION_ADVISORY_SCHEMA_VERSION = 1

_SDD_REPO_KIND = "sdd"
_SILENT_STATUSES = frozenset(
    {"met", "pending", "optional_none", "not_expected", "unavailable"}
)
_EXPLAINED = "explained"
_UNEXPLAINED = "unexplained"
_MONITOR_HANDOFF_KIND = "monitor"
# The monitor outcome branch a successful run takes.
_MONITOR_SUCCESS_BRANCH = "completed"
_DEAD_CHAIN_ACTION = (
    "The staged monitor has no --next follow-up, so this assignment ends when "
    "it settles, and no NO_COMMIT_REASON can explain that. Either land the work "
    "now (declare it through /sase_final so the host commits it), or restart "
    "the monitor with a --next follow-up that continues the assignment."
)

_SET_REASON_COMMAND = f"sase var set {NO_COMMIT_REASON_VAR}='<kind>: <detail>'"

COMMIT_EXPECTATION_LADDER: tuple[str, ...] = (
    "Fix it in this turn when the change is concrete, reversible, and verified "
    "by `just check`, then declare the commit through /sase_final so the host "
    "commits it.",
    "If a command needs approval, use /sase_gate (or /sase_sudo for privileged "
    "commands). If the scope is ambiguous, use /sase_questions. The work "
    "continues in a successor turn that inherits this expectation.",
    "Only when no change is warranted, record an honest typed reason: "
    f"`{_SET_REASON_COMMAND}`, where <kind> is one of "
    + ", ".join(NO_COMMIT_REASON_KINDS)
    + " and <detail> says concretely why (at least 16 characters). Never make "
    "a cosmetic commit and never use placeholder text.",
)


def build_commit_expectation_advisory(
    root: str | Path,
    *,
    pending_commit_repo_kinds: Iterable[str],
    staged_handoff_kind: str | None = None,
    staged_handoff_payload: object = None,
    bead_reader: BeadReader | None = None,
) -> dict[str, Any] | None:
    """Return the live advisory block for *root*, or ``None``; never raises.

    *pending_commit_repo_kinds* holds the kind of every dirty repository in
    the live context. Any repository other than an SDD sidecar becomes a
    commit when the agent declares it, so that turn is on track and gets no
    advisory.

    *staged_handoff_kind* and *staged_handoff_payload* describe this turn's
    staged handoff record, if any. Only a staged monitor that will not
    continue the assignment keeps the advisory; every other staged handoff,
    or a payload that cannot be read, leaves it silent.
    """
    try:
        meta = read_agent_meta(root)
        stamp = coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD))
        if stamp is None or stamp["mode"] != MODE_REQUIRED:
            return None
        if any(kind != _SDD_REPO_KIND for kind in pending_commit_repo_kinds):
            return None
        terminal, cause = TERMINAL_SETTLED, None
        if staged_handoff_kind is not None:
            cause = _dead_end_monitor_cause(staged_handoff_kind, staged_handoff_payload)
            if cause is None:
                return None
            terminal = TERMINAL_DEAD_CHAIN
        gathered = gather_assignment_facts(
            root,
            stamp,
            terminal=terminal,
            terminal_cause=cause,
            known_turn_dirs=recorded_assignment_turn_dirs(
                root, str(stamp["assignment_id"])
            ),
            bead_reader=bead_reader,
        )
        status = project_session_commit_status(gathered.facts)
        if status.status in _SILENT_STATUSES:
            return None
        if terminal == TERMINAL_DEAD_CHAIN:
            return _dead_chain_block(stamp, status)
        raw_reason = gathered.facts.get("no_commit_reason")
        reason_check: NoCommitReasonCheck | None = (
            parse_no_commit_reason(raw_reason) if raw_reason is not None else None
        )
        return _advisory_block(stamp, status, raw_reason, reason_check)
    except Exception:  # noqa: BLE001 - advisory only: never break final context.
        _LOGGER.warning(
            "commit expectation advisory failed for %s", root, exc_info=True
        )
        return None


def _dead_end_monitor_cause(kind: str, payload: object) -> str | None:
    """Return the dead-chain cause a staged monitor will settle with.

    ``None`` means the staged handoff continues the assignment, or that its
    outcome cannot be told yet: any kind other than a monitor, a monitor
    with a success follow-up or a prepared completion, or an unreadable
    payload.
    """
    if kind != _MONITOR_HANDOFF_KIND or not isinstance(payload, Mapping):
        return None
    from sase.monitor._start_stage_shared import prepared_intent_ref

    if prepared_intent_ref(dict(payload)):
        return None
    workspace = payload.get("workspace")
    claim = workspace.get("claim_context") if isinstance(workspace, Mapping) else None
    if not isinstance(claim, Mapping):
        return None
    if _has_text(claim.get("next_action")):
        return None
    policy = payload.get("policy")
    branches = policy.get("branches") if isinstance(policy, Mapping) else None
    success = (
        branches.get(_MONITOR_SUCCESS_BRANCH) if isinstance(branches, Mapping) else None
    )
    if isinstance(success, Mapping) and _has_text(success.get("next_action")):
        return None
    suffix = claim.get("suffix")
    return unlaunched_monitor_cause(suffix if isinstance(suffix, str) else None)


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _dead_chain_block(
    stamp: Mapping[str, Any],
    status: CommitExpectationStatus,
) -> dict[str, Any]:
    return {
        "schema_version": COMMIT_EXPECTATION_ADVISORY_SCHEMA_VERSION,
        "expected": True,
        "mode": str(stamp["mode"]),
        "source": str(stamp["source"]),
        "satisfied": False,
        "status": status.status,
        "loud": True,
        "why": status.cause or status.summary,
        "action": _DEAD_CHAIN_ACTION,
    }


def _advisory_block(
    stamp: Mapping[str, Any],
    status: CommitExpectationStatus,
    raw_reason: str | None,
    reason_check: NoCommitReasonCheck | None,
) -> dict[str, Any] | None:
    if status.status == _EXPLAINED:
        satisfied = True
        why = status.summary
        action = _explained_action(status)
    elif status.status == _UNEXPLAINED:
        satisfied = False
        why = status.cause or status.summary
        action = _unexplained_action(status, reason_check)
    else:
        return None
    block: dict[str, Any] = {
        "schema_version": COMMIT_EXPECTATION_ADVISORY_SCHEMA_VERSION,
        "expected": True,
        "mode": str(stamp["mode"]),
        "source": str(stamp["source"]),
        "satisfied": satisfied,
        "status": status.status,
        "loud": status.loud,
        "why": why,
        "action": action,
    }
    if status.warnings:
        block["warnings"] = list(status.warnings)
    if raw_reason is not None and reason_check is not None:
        block["no_commit_reason"] = _reason_block(raw_reason, reason_check)
    if not satisfied:
        block["ladder"] = list(COMMIT_EXPECTATION_LADDER)
    return block


def _explained_action(status: CommitExpectationStatus) -> str:
    kind = status.reason_kind or "?"
    action = f"None. This session will settle as NO COMMIT ({kind}); return normally."
    if kind in LOUD_NO_COMMIT_REASON_KINDS:
        action += " This kind is loud: it is flagged to the user for follow-up."
    if status.warnings:
        action += " Resolve the warnings first if they show the reason is wrong."
    return action


def _unexplained_action(
    status: CommitExpectationStatus,
    reason_check: NoCommitReasonCheck | None,
) -> str:
    if status.cause_code == "contradicted_reason":
        return (
            f"Correct {NO_COMMIT_REASON_VAR}: blocked and incomplete contradict "
            "an assigned bead this session closed, so either finish the work "
            "or use the kind that matches it, then rerun "
            "`sase final context -f json`."
        )
    if reason_check is not None and not reason_check.valid:
        return (
            f"Fix {NO_COMMIT_REASON_VAR} ({reason_check.error}), or better, "
            "work the ladder from the top. Rerun `sase final context -f json` "
            "afterwards."
        )
    return (
        "This turn would end with no qualifying commit. Work the ladder in "
        "order, using the reason only as the last resort, then rerun "
        "`sase final context -f json`."
    )


def _reason_block(raw: str, check: NoCommitReasonCheck) -> dict[str, Any]:
    block: dict[str, Any] = {"value": raw, "valid": check.valid}
    if check.valid:
        block["kind"] = check.kind
        block["detail"] = check.detail
    else:
        block["error_code"] = check.error_code
        block["error"] = check.error
    return block


__all__ = [
    "COMMIT_EXPECTATION_ADVISORY_FIELD",
    "COMMIT_EXPECTATION_LADDER",
    "build_commit_expectation_advisory",
]
