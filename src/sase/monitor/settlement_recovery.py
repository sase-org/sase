"""Finish a monitor settlement whose supervisor died partway through.

A settlement writes its terminal state first, its follow-up second, and its
closing markers last. A supervisor that dies in between leaves a record that is
terminal but unsettled, or settled with an open workflow state. The functions
here finish that record without repeating any step that already happened: the
recorded command result is kept, and a follow-up is launched only when nothing
shows that one was already dispatched.

Callers hold the monitor lane lock for the whole call. Every write below leaves
a record that reconciliation still accepts until the last one lands, so a crash
during recovery is itself recoverable.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.axe.agent_meta import write_agent_meta_atomic
from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
from sase.axe.run_agent_helpers_artifacts import update_meta_field
from sase.bead.epic_launch_handoff import publish_deferred_monitor_completion
from sase.continuation_capture.rollout import (
    monitor_continuation_records_enabled_for_meta,
)
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.process_identity import current_boot_time_utc
from sase.core.time import parse_local
from sase.history.chat import save_chat_history
from sase.monitor_interrupt import INTERRUPT_META_FIELD
from sase.monitor_state import monitor_state_bucket
from sase.monitor_status import (
    DEFAULT_MONITOR_STOP_STATUS,
    clamp_monitor_status_or_default,
)
from sase.turns.settlement import stamp_turn_finished_at
from sase.workflows.utils import get_project_file_path

from ._host_completion_shared import DEFAULT_RECOVERY_ACTION, NEEDS_ATTENTION_STATUS
from ._proc_adapter_helpers import capture_from_log, require_member
from ._settlement_retention import release_monitor_claim
from .delivery import load_host_completion_receipt, persist_host_completion_receipt
from .followup import load_frozen_monitor_result
from .hijack_settlement import monitor_hijack_pending
from .host_completion_state import FINALIZING_STATUS, record_status
from .interrupt_settlement import deciding_interrupt
from .launch_evidence import fence_open_deliveries, followup_launch_evidence
from .logs import monitor_log_path
from .models import MonitorRecord
from .outcome_policy import (
    apply_frozen_branch,
    frozen_action,
    settlement_policy_decision,
    should_launch_frozen_followup,
)
from .output import OutputCapture
from .settlement import (
    finalize_monitor_workflow_state,
    followup_refusal_error,
    refuse_followup,
    settle_claim_and_followup,
    settle_interrupted_launch,
    settle_monitor_commit_expectation,
    touch_monitor_refresh_pulse,
)

_UNRECORDED_RESULT_ERROR = (
    "monitor supervisor died before it recorded how the command ended"
)
_REBOOT_REFUSAL = (
    "follow-up not launched because the machine restarted before the monitor "
    "finished settling"
)
_UNPROVABLE_LAUNCH_REFUSAL = (
    "follow-up not launched because the monitor supervisor died while settling, "
    "and this monitor predates the records that could show whether one was "
    "already launched"
)

#: ``done.json`` copies these from the member's metadata when they are set.
_DONE_MARKER_META_FIELDS = (
    "monitor_followup_outcome",
    "monitor_followup_agent",
    "monitor_followup_degraded_reason",
    "monitor_followup_canceled_reason",
    "monitor_followup_prompt_path",
    "monitor_worktree_recovery_diff_path",
    "monitor_id",
    INTERRUPT_META_FIELD,
    "monitor_timeout_kind",
    "monitor_timeout_message",
    "monitor_termination_reason",
    "monitor_rearmed_after_reboot",
    "monitor_host_completion_status",
    "monitor_host_completion_message",
    "monitor_host_completion_reason",
    "monitor_host_completion_reasons",
    "monitor_diagnostic_manifest_path",
    "monitor_diagnostic_manifest_ref",
    "monitor_retained_log_metadata_path",
    "monitor_retained_log_ref",
    "continuation_monitor_result_id",
    "continuation_monitor_result_ref",
    "continuation_monitor_result_path",
    "continuation_monitor_result_sha256",
    "continuation_monitor_result_node_id",
    "continuation_monitor_result_node_ref",
    "continuation_monitor_result_manifest_ref",
    "continuation_monitor_result_manifest_path",
    "continuation_node_id",
    "continuation_node_ref",
    "continuation_manifest_ref",
    "continuation_manifest_path",
)


@dataclass(frozen=True, slots=True)
class _SettlementFacts:
    """What the dead supervisor recorded about the command it ran."""

    stopped_at: str
    elapsed_seconds: float
    exit_code: int | None
    timeout_kind: str | None
    capture: OutputCapture


@dataclass(frozen=True, slots=True)
class _FollowupDisposition:
    """How far one recovery pass got with the follow-up."""

    error: str | None = None
    #: Nothing was decided, so the record stays open for a later pass.
    deferred: bool = False
    #: A hijack took over the settlement, and whether it finished it.
    hijacked: bool = False
    hijack_settled: bool = False
    hijack_id: str | None = None


def recover_unfinished_settlement(
    record: MonitorRecord,
    meta: dict[str, Any],
    *,
    from_earlier_boot: bool,
) -> bool:
    """Finish settling a terminal *record*; return whether this call did.

    *record* and *meta* come from the member's own markers, read under the lane
    lock this caller holds. ``False`` means the record was left for its hijack
    or for a later pass.
    """
    artifacts_dir = record.artifacts_dir
    if monitor_hijack_pending(artifacts_dir, meta):
        return False

    facts = _settlement_facts(record, meta)
    if record.settled:
        if not (Path(artifacts_dir) / "done.json").exists():
            _write_done_marker(
                artifacts_dir,
                meta,
                project_name=record.project_name,
                monitor_state=record.monitor_state,
                exit_code=facts.exit_code,
                elapsed_seconds=facts.elapsed_seconds,
                response_path=save_monitor_chat(record, meta, facts.capture),
                error=_result_error(facts),
                followup_error=_text(meta.get("monitor_followup_error")),
            )
        close_out_settlement(
            artifacts_dir,
            project_name=record.project_name,
            monitor_state=record.monitor_state,
            settled_at=facts.stopped_at,
        )
        return True

    # In memory only until the follow-up is decided: a persisted ``stopped_at``
    # tells readers that the member has finished.
    meta["stopped_at"] = facts.stopped_at
    require_member(artifacts_dir, record.monitor_id)
    followup = _settle_followup(
        record, meta, facts, from_earlier_boot=from_earlier_boot
    )
    if followup.deferred:
        return False
    if followup.hijacked:
        if followup.hijack_settled:
            close_out_settlement(
                artifacts_dir,
                project_name=record.project_name,
                monitor_state=record.monitor_state,
                settled_at=facts.stopped_at,
                hijack_id=followup.hijack_id,
            )
        return followup.hijack_settled

    write_settled_markers(
        artifacts_dir,
        meta,
        project_name=record.project_name,
        monitor_state=record.monitor_state,
        exit_code=facts.exit_code,
        elapsed_seconds=facts.elapsed_seconds,
        response_path=save_monitor_chat(record, meta, facts.capture),
        error=_result_error(facts),
        followup_error=followup.error,
    )
    close_out_settlement(
        artifacts_dir,
        project_name=record.project_name,
        monitor_state=record.monitor_state,
        settled_at=facts.stopped_at,
    )
    return True


def save_monitor_chat(
    record: MonitorRecord,
    meta: dict[str, Any],
    capture: OutputCapture,
) -> str:
    """Save the monitored command as the member's chat; return its path.

    The file name comes from the member's own timestamp, so saving it again
    replaces an earlier copy.
    """
    return save_chat_history(
        f"sase monitor start --command {meta.get('monitor_command')!r} "
        f"--reason {meta.get('monitor_reason')!r}",
        capture.retained_text(),
        "ace-run",
        agent=str(meta.get("name") or ""),
        timestamp=os.path.basename(record.artifacts_dir.rstrip("/")),
        branch_or_workspace=_text(meta.get("cl_name")) or record.lane,
        metadata_agent=str(meta.get("name") or ""),
        metadata_model=_text(meta.get("model")),
        metadata_llm_provider=_text(meta.get("llm_provider")),
    )


def write_settled_markers(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    project_name: str,
    monitor_state: str,
    exit_code: int | None,
    elapsed_seconds: float,
    response_path: str,
    error: str | None,
    followup_error: str | None,
) -> None:
    """Mark the member settled, then write its ``done.json``."""
    require_member(artifacts_dir, meta.get("monitor_id"))
    meta["monitor_settled"] = True
    write_agent_meta_atomic(
        artifacts_dir,
        meta,
        create_parents=False,
        index_updater=update_agent_artifact_index_for_marker_mutation,
    )
    _write_done_marker(
        artifacts_dir,
        meta,
        project_name=project_name,
        monitor_state=monitor_state,
        exit_code=exit_code,
        elapsed_seconds=elapsed_seconds,
        response_path=response_path,
        error=error,
        followup_error=followup_error,
    )


def close_out_settlement(
    artifacts_dir: str,
    *,
    project_name: str,
    monitor_state: str,
    settled_at: str,
    hijack_id: str | None = None,
) -> None:
    """Run the last settlement steps, which are all safe to repeat."""
    finalize_monitor_workflow_state(artifacts_dir)
    settle_monitor_commit_expectation(artifacts_dir, hijacked=hijack_id is not None)
    touch_monitor_refresh_pulse(project_name)
    outcome = {"monitor_state": monitor_state, "settled_at": settled_at}
    if hijack_id is not None:
        outcome["hijack_id"] = hijack_id
    publish_deferred_monitor_completion(artifacts_dir, outcome=outcome)


def _write_done_marker(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    project_name: str,
    monitor_state: str,
    exit_code: int | None,
    elapsed_seconds: float,
    response_path: str,
    error: str | None,
    followup_error: str | None,
) -> None:
    raw_stop = meta.get("monitor_stop_status")
    done_marker: dict[str, Any] = {
        "outcome": "monitored",
        "name": meta.get("name"),
        "cl_name": meta.get("cl_name"),
        "workspace_dir": meta.get("workspace_dir"),
        "workspace_num": meta.get("workspace_num"),
        "monitor_state": monitor_state,
        "monitor_exit_code": exit_code,
        "monitor_elapsed_seconds": elapsed_seconds,
        "status_label": clamp_monitor_status_or_default(
            raw_stop if isinstance(raw_stop, str) else None,
            default=DEFAULT_MONITOR_STOP_STATUS,
        ),
        "status_bucket": monitor_state_bucket(monitor_state),
        "response_path": response_path,
    }
    if project_name:
        done_marker["project_file"] = get_project_file_path(project_name)
    if error:
        done_marker["error"] = error
    if followup_error:
        done_marker["monitor_followup_error"] = followup_error
    for key in _DONE_MARKER_META_FIELDS:
        if meta.get(key):
            done_marker[key] = meta[key]
    stamp_turn_finished_at(done_marker)
    require_member(artifacts_dir, meta.get("monitor_id"))
    write_done_marker_and_update_index(artifacts_dir, done_marker, create_parents=False)


def _settlement_facts(record: MonitorRecord, meta: dict[str, Any]) -> _SettlementFacts:
    """Read back the command's end from the frozen result, else from its log.

    Never publishes a result of its own: the follow-up's delivery key is derived
    from the first one, so a second would let a second follow-up launch.
    """
    try:
        result = load_frozen_monitor_result(record.artifacts_dir, meta) or {}
    except ValueError:
        result = {}
    log_path = Path(
        _text(meta.get("monitor_output_path")) or monitor_log_path(record.artifacts_dir)
    )
    stopped_at = (
        _text(meta.get("stopped_at"))
        or _text(result.get("ended_at"))
        or _last_write_time(log_path)
        or datetime.now(UTC).isoformat()
    )
    elapsed_ms = result.get("elapsed_ms")
    ended = parse_local(stopped_at)
    if isinstance(elapsed_ms, int | float):
        elapsed_seconds = elapsed_ms / 1000
    elif record.started_at is not None and ended is not None:
        elapsed_seconds = max(0.0, (ended - record.started_at).total_seconds())
    else:
        elapsed_seconds = 0.0
    return _SettlementFacts(
        stopped_at=stopped_at,
        elapsed_seconds=elapsed_seconds,
        exit_code=record.exit_code,
        timeout_kind=_text(meta.get("monitor_timeout_kind")),
        capture=capture_from_log(log_path),
    )


def _settle_followup(
    record: MonitorRecord,
    meta: dict[str, Any],
    facts: _SettlementFacts,
    *,
    from_earlier_boot: bool,
) -> _FollowupDisposition:
    """Decide the follow-up from what the dead supervisor left behind."""
    artifacts_dir = record.artifacts_dir
    project_name = record.project_name
    if meta.get("monitor_followup_outcome"):
        release_error = release_monitor_claim(
            meta, project_name=project_name, artifacts_dir=artifacts_dir
        )
        return _FollowupDisposition(
            error=release_error or _text(meta.get("monitor_followup_error"))
        )

    evidence = followup_launch_evidence(artifacts_dir, meta, project_name=project_name)
    if evidence.verdict == "starting":
        return _FollowupDisposition(deferred=True)
    if evidence.verdict != "launched" and _would_dispatch(record, meta):
        if from_earlier_boot:
            return _refuse_and_close(record, meta, _REBOOT_REFUSAL)
        if not monitor_continuation_records_enabled_for_meta(meta):
            return _refuse_and_close(record, meta, _UNPROVABLE_LAUNCH_REFUSAL)
    settled = settle_interrupted_launch(
        artifacts_dir, meta, evidence, project_name=project_name
    )
    if settled is not None:
        return _FollowupDisposition(error=settled.error)

    try:
        settlement = settle_claim_and_followup(
            artifacts_dir,
            meta,
            monitor_state=record.monitor_state,
            exit_code=facts.exit_code,
            elapsed_seconds=facts.elapsed_seconds,
            capture=facts.capture,
            timeout_kind=facts.timeout_kind,
            project_name=project_name,
            transfer_from_pid=record.pid,
        )
    except Exception as exc:  # noqa: BLE001 - one bad record must not fail every sweep
        return _settle_failed_launch(record, meta, exc)
    return _FollowupDisposition(
        error=settlement.error,
        hijacked=settlement.hijack_handled,
        hijack_settled=settlement.hijack_settled,
        hijack_id=settlement.hijack_id,
    )


def _would_dispatch(record: MonitorRecord, meta: dict[str, Any]) -> bool:
    """Return whether settling now would launch an agent or finalize work."""
    if deciding_interrupt(record.artifacts_dir, meta, record.monitor_state):
        return True
    if record.monitor_state in {"stopped", "lost"}:
        return False
    if not monitor_continuation_records_enabled_for_meta(meta):
        return bool(_text(meta.get("monitor_next_action")))
    decision = settlement_policy_decision(
        record.artifacts_dir, meta, record.monitor_state
    )
    if frozen_action(decision) == "complete":
        # A finished host completion only needs its outcome recorded.
        receipt = load_host_completion_receipt(record.artifacts_dir) or {}
        return receipt.get("status") != "completed"
    return should_launch_frozen_followup(decision, record.monitor_state)


def _settle_failed_launch(
    record: MonitorRecord,
    meta: dict[str, Any],
    exc: Exception,
) -> _FollowupDisposition:
    """Settle a monitor whose follow-up launch raised, perhaps after spawning."""
    evidence = followup_launch_evidence(
        record.artifacts_dir, meta, project_name=record.project_name
    )
    if evidence.verdict == "launched":
        settled = settle_interrupted_launch(
            record.artifacts_dir, meta, evidence, project_name=record.project_name
        )
        return _FollowupDisposition(error=settled.error if settled else None)
    detail = " ".join(str(exc).split()) or type(exc).__name__
    if not _would_dispatch(record, meta):
        # There was no follow-up to lose, only a claim to release.
        return _FollowupDisposition(error=f"monitor settlement failed: {detail}")
    return _refuse_and_close(
        record, meta, f"follow-up launch failed while recovering: {detail}"
    )


def _refuse_and_close(
    record: MonitorRecord,
    meta: dict[str, Any],
    reason: str,
) -> _FollowupDisposition:
    """Record that no follow-up runs, and close every delivery left open.

    A closed delivery keeps a later ``sase monitor list`` from launching what
    this pass refused.
    """
    artifacts_dir = record.artifacts_dir
    launched = fence_open_deliveries(
        artifacts_dir, reason=reason, include_undispatched=True
    )
    if launched is not None:
        settled = settle_interrupted_launch(
            artifacts_dir, meta, launched, project_name=record.project_name
        )
        return _FollowupDisposition(error=settled.error if settled else None)
    _prepare_resume(record, meta, reason)
    refused = refuse_followup(
        artifacts_dir,
        meta,
        followup_refusal_error(reason, meta),
        project_name=record.project_name,
    )
    return _FollowupDisposition(error=refused.error)


def _prepare_resume(record: MonitorRecord, meta: dict[str, Any], reason: str) -> None:
    """Leave the refused monitor in a state ``sase monitor resume`` accepts."""
    artifacts_dir = record.artifacts_dir
    if meta.get("monitor_host_completion_status") == FINALIZING_STATUS:
        # Commits may exist already, and resume never retries host completion.
        record_status(
            artifacts_dir, meta, NEEDS_ATTENTION_STATUS, reason=reason, reasons=[reason]
        )
        persist_host_completion_receipt(
            artifacts_dir,
            {
                **(load_host_completion_receipt(artifacts_dir) or {}),
                "status": NEEDS_ATTENTION_STATUS,
                "reason": reason,
                "reasons": [reason],
            },
        )
    if not monitor_continuation_records_enabled_for_meta(meta):
        return
    # Resume reads the next action from metadata, and a frozen policy or a
    # prepared completion only writes it there while settling.
    decision = settlement_policy_decision(artifacts_dir, meta, record.monitor_state)
    if should_launch_frozen_followup(decision, record.monitor_state):
        apply_frozen_branch(artifacts_dir, meta, decision)
    if not _text(meta.get("monitor_next_action")):
        meta["monitor_next_action"] = DEFAULT_RECOVERY_ACTION
        update_meta_field(artifacts_dir, "monitor_next_action", DEFAULT_RECOVERY_ACTION)


def _result_error(facts: _SettlementFacts) -> str | None:
    """Explain a missing exit code; a recorded one speaks for itself."""
    return _UNRECORDED_RESULT_ERROR if facts.exit_code is None else None


def _last_write_time(path: Path) -> str | None:
    try:
        modified = path.stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(modified, UTC).isoformat()


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


__all__ = [
    "close_out_settlement",
    "recover_unfinished_settlement",
    "save_monitor_chat",
    "write_settled_markers",
]
