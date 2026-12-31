"""The one extra turn for an agent that ends without reading a bead change.

The controller calls :func:`settle_bead_changes` when finishing starts, before
it looks at the declaration. The changes unread at that moment are the cutoff:
only they can hold the run back, and a later change is too late for it.

``bead.changes.enforcement`` decides what happens to a run that still ignores
them after its extra turn. ``observe`` logs a ``would_fail`` record and lets the
run finish; ``enforce`` fails it before anything is committed. An agent that only
follows the bead is always treated as under ``observe``: one failed member would
stop its whole swarm.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sase.agent.bead_cancel import canceled_start
from sase.agent.user_kill import has_user_kill_intent
from sase.bead.changes.enforcement import get_bead_change_enforcement
from sase.bead.changes.render import render_change_notice
from sase.bead.changes.session import BeadChangeSession, current_change_session
from sase.bead.changes.unread import start_finishing, unread_bead_changes
from sase.core.bead_changes_facade import BeadChange
from sase.core.finalizer_wire import FinalizerDiagnosticWire
from sase.finalizers.bead_changes import BEAD_CHANGES_UNREAD_CODE
from sase.finalizers.controller_context import FinalizerControllerError
from sase.finalizers.declaration import (
    SASE_FINAL_TURN_NONCE_ENV,
    FinalContextPublication,
    final_submission_is_current,
    load_latest_finalizer_submission,
    mint_finalizer_turn_nonce,
    publish_final_context,
)
from sase.finalizers.declaration_recovery import (
    FINAL_DECLARATION_RECOVERY_EVIDENCE_FILENAME,
    FINAL_DECLARATION_RECOVERY_PROMPT_FILENAME,
    declaration_guidance,
)
from sase.finalizers.declaration_recovery_evidence import build_recovery_evidence
from sase.finalizers.declaration_store import write_text_atomic
from sase.finalizers.owned_turn import finalizer_owned_turn
from sase.finalizers.progress import ProgressJournal
from sase.llm_provider._instruction_boundary import invoke_with_instructions
from sase.llm_provider.commit_finalizer_config import resolve_finalizer_project_dir
from sase.llm_provider.commit_finalizer_prompting import append_response, merge_usage
from sase.llm_provider.types import InvokeResult, LLMInvocationOptions, ModelTier
from sase.logs.bead_change_log import log_ignored_bead_changes
from sase.telemetry.metrics import FINALIZER_RECOVERIES

_logger = logging.getLogger(__name__)

BEAD_CHANGE_RECOVERY_PROMPT_FILENAME = "bead_change_recovery_prompt.md"
_RESPONSE_FILENAME = "bead_change_recovery_response.md"


def settle_bead_changes(
    journal: ProgressJournal,
    *,
    provider: Any,
    invoke_result: InvokeResult,
    model_tier: ModelTier,
    suppress_output: bool,
    model_override: str | None,
    artifacts_dir: str | None,
    options: LLMInvocationOptions | None = None,
    original_prompt: str | None = None,
) -> tuple[InvokeResult, FinalizerDiagnosticWire | None]:
    """Make sure the agent has read its bead's changes, or settle that it did not.

    Returns the turn's result, extended by the extra turn when one ran, and a
    warning for the run's status when the agent ignored changes. Raises
    :class:`FinalizerControllerError` instead under ``enforce``.
    """
    if not artifacts_dir or _hands_off(artifacts_dir):
        # The session's next turn inherits whatever this one left unread.
        return invoke_result, None
    session = current_change_session(artifacts_dir=artifacts_dir)
    if session is None:
        return invoke_result, None
    cwd = Path(resolve_finalizer_project_dir())
    changes = start_finishing(session, cwd=cwd)
    if not changes:
        return invoke_result, None
    if canceled_start(artifacts_dir) is not None:
        # A person's cancel is the change, and it asks for no more work. What
        # this turn already did may still finish.
        return invoke_result, None

    root = Path(artifacts_dir)
    if not (root / BEAD_CHANGE_RECOVERY_PROMPT_FILENAME).is_file():
        journal.record("recovery_turn_started")
        failure: Exception | None = None
        try:
            invoke_result = _run_recovery_turn(
                root,
                session,
                changes,
                provider=provider,
                invoke_result=invoke_result,
                model_tier=model_tier,
                suppress_output=suppress_output,
                model_override=model_override,
                options=options,
                original_prompt=original_prompt,
            )
        except Exception as exc:  # noqa: BLE001 - sorted out just below.
            failure = exc
        changes = unread_bead_changes(session, cwd=cwd)
        FINALIZER_RECOVERIES.labels(
            kind="bead_changes", result="failed" if changes or failure else "success"
        ).inc()
        code = type(failure).__name__ if failure else BEAD_CHANGES_UNREAD_CODE
        journal.record(
            "recovery_turn_finished",
            ok=not changes and failure is None,
            **({"code": code} if changes or failure else {}),
        )
        if failure is not None:
            if (
                (not changes and session.is_owner)
                or has_user_kill_intent(artifacts_dir)
                or not _declaration_is_current(artifacts_dir)
            ):
                # The user stopped the agent, or it got to work before it
                # broke. Finishing now could commit half-done edits. A follower
                # whose repositories still match its declaration has none, and
                # what it delivered before this turn stands.
                raise failure
            _logger.warning("The bead-change recovery turn failed: %s", failure)
    if not changes:
        return invoke_result, None
    return invoke_result, _settle_ignored_changes(session, changes, artifacts_dir)


def _settle_ignored_changes(
    session: BeadChangeSession, changes: Sequence[BeadChange], artifacts_dir: str
) -> FinalizerDiagnosticWire:
    """Fail the run, or log that it would have failed and describe that."""
    event_ids = ", ".join(change.event_id for change in changes)
    summary = (
        f"the agent did not read {len(changes)} change"
        f"{'' if len(changes) == 1 else 's'} to bead {session.bead_id} ({event_ids})"
    )
    if session.is_owner and get_bead_change_enforcement() == "enforce":
        # Failed-run recovery saves the work listed in the latest context.
        _publish_context(artifacts_dir)
        raise FinalizerControllerError(
            f"{summary}; nothing was committed and the bead stays open",
            code=BEAD_CHANGES_UNREAD_CODE,
        )
    log_ignored_bead_changes(
        run_id=os.environ.get("SASE_AGENT_TIMESTAMP", ""),
        artifacts_dir=artifacts_dir,
        session_id=session.session_id,
        bead_id=session.bead_id,
        changes=changes,
        role=session.role,
    )
    return FinalizerDiagnosticWire(
        code=BEAD_CHANGES_UNREAD_CODE,
        severity="warning",
        message=f"would_fail: {summary}",
    )


def _run_recovery_turn(
    root: Path,
    session: BeadChangeSession,
    changes: Sequence[BeadChange],
    *,
    provider: Any,
    invoke_result: InvokeResult,
    model_tier: ModelTier,
    suppress_output: bool,
    model_override: str | None,
    options: LLMInvocationOptions | None,
    original_prompt: str | None,
) -> InvokeResult:
    """Ask the agent once to read *changes*, act on them and declare again."""
    artifacts_dir = str(root)
    context = _publish_context(artifacts_dir)
    declaration_missing = context is not None and not _submission_is_current(
        artifacts_dir
    )
    evidence = (
        ""
        if context is None
        else build_recovery_evidence(
            context=context,
            original_prompt=original_prompt,
            response_text=invoke_result.content,
            artifacts_dir=artifacts_dir,
        )
    )
    prompt = _recovery_prompt(
        session, changes, evidence, declaration_missing=declaration_missing
    )
    if declaration_missing:
        # This turn is the declaration's one retry too, so spend that as well.
        write_text_atomic(root / FINAL_DECLARATION_RECOVERY_EVIDENCE_FILENAME, evidence)
        write_text_atomic(root / FINAL_DECLARATION_RECOVERY_PROMPT_FILENAME, prompt)
    write_text_atomic(root / BEAD_CHANGE_RECOVERY_PROMPT_FILENAME, prompt)

    previous_nonce = os.environ.get(SASE_FINAL_TURN_NONCE_ENV)
    recovery_nonce = mint_finalizer_turn_nonce()
    try:
        with finalizer_owned_turn():
            follow_up = invoke_with_instructions(
                provider,
                prompt,
                purpose="bead_change_recovery",
                artifacts_dir=artifacts_dir,
                model_tier=model_tier,
                suppress_output=suppress_output,
                model_override=model_override,
                options=options,
            )
    finally:
        if _accepted_turn_nonce(root) != recovery_nonce:
            # The agent did not declare again, so its earlier declaration is
            # the one to check, and that one belongs to the earlier turn.
            if previous_nonce is None:
                os.environ.pop(SASE_FINAL_TURN_NONCE_ENV, None)
            else:
                os.environ[SASE_FINAL_TURN_NONCE_ENV] = previous_nonce
    write_text_atomic(root / _RESPONSE_FILENAME, follow_up.content)
    _mark_shown(session, changes)
    return InvokeResult(
        content=append_response(invoke_result.content, follow_up.content),
        usage=merge_usage(invoke_result.usage, follow_up.usage),
    )


def _mark_shown(session: BeadChangeSession, changes: Sequence[BeadChange]) -> None:
    """Record that the extra turn's prompt told the agent about *changes*."""
    try:
        session.update(shown_event_ids=[change.event_id for change in changes])
    except Exception as exc:  # noqa: BLE001 - the turn itself is done.
        _logger.warning(
            "Could not record the notice shown for bead %s: %s", session.bead_id, exc
        )


def _recovery_prompt(
    session: BeadChangeSession,
    changes: Sequence[BeadChange],
    evidence: str,
    *,
    declaration_missing: bool,
) -> str:
    subject = "Your bead" if session.is_owner else "The bead you follow"
    parts = [
        f"{subject} changed, and your turn ended before you read the change.",
        "",
        *render_change_notice(session.bead_id, changes, role=session.role),
        "",
        "This is the single bead-change recovery turn. SASE does not ask again. "
        "In this turn:",
        "",
        "1. Read the changes with the command above.",
        "2. Do any work they need, and verify it. You may edit files.",
        "3. As your last action, use your `/sase_final` skill to publish a fresh "
        "context and submit one valid declaration for every required finalizer "
        "payload. Do this even if you already declared and the changes need no "
        "work.",
        "",
        "This turn cannot be handed off. Run every command in the foreground, and "
        "do not start a monitor or propose a plan.",
    ]
    if declaration_missing:
        parts.extend(
            [
                "",
                "Your finalizer declaration is missing or stale too. This turn is "
                "also its only retry.",
            ]
        )
    parts.extend([*declaration_guidance(evidence), ""])
    return "\n".join(parts)


def _hands_off(artifacts_dir: str) -> bool:
    """Return whether another turn of this session continues the work."""
    from sase.agent.pending_handoff import has_pending_handoff
    from sase.agent.staged_handoff import StagedHandoffError, read_staged_handoff

    if has_pending_handoff(artifacts_dir):
        return True
    try:
        return read_staged_handoff(artifacts_dir) is not None
    except StagedHandoffError:
        # A damaged stage is still a stage; its reconciler owns the outcome.
        return True


def _publish_context(artifacts_dir: str) -> FinalContextPublication | None:
    """Publish the current context, or return ``None`` when there is none.

    The declaration check that follows reports a context it cannot build.
    """
    try:
        return publish_final_context(artifacts_dir=artifacts_dir)
    except Exception as exc:  # noqa: BLE001 - this step only borrows it.
        _logger.warning("No finalizer context for the bead-change turn: %s", exc)
        return None


def _submission_is_current(artifacts_dir: str) -> bool:
    try:
        return final_submission_is_current(artifacts_dir=artifacts_dir)
    except Exception:  # noqa: BLE001 - an unreadable declaration is not one.
        return False


def _declaration_is_current(artifacts_dir: str) -> bool:
    """Return whether the declaration still fits the repositories as they are."""
    return _publish_context(artifacts_dir) is not None and _submission_is_current(
        artifacts_dir
    )


def _accepted_turn_nonce(root: Path) -> str | None:
    """Return the nonce of the turn that submitted the accepted declaration."""
    try:
        accepted = load_latest_finalizer_submission(root)["accepted_context"]
        return str(accepted["turn_nonce"])
    except Exception:  # noqa: BLE001 - no usable declaration has no turn.
        return None


__all__ = ["BEAD_CHANGE_RECOVERY_PROMPT_FILENAME", "settle_bead_changes"]
