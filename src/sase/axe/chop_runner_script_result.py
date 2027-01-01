"""Structured-result handling and proposal launch for script-backed chops."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from sase.core.axe_chop_facade import parse_chop_result
from sase.macro.queue_directive import QueueCapacity

from .chop_subprocess_diagnostics import capture_chop_subprocess_diagnostic
from .chop_policy import (
    ChopPreflight,
    apply_chop_once_per,
)
from .chop_proposals import (
    plan_chop_proposals,
    prepare_chop_proposals,
    proposal_previews,
)
from .chop_runner_policy import append_once_per_summary
from .chop_runner_script_lifecycle import (
    append_structured_result_summary,
    finalize_script_chop_run,
)
from .chop_runner_script_result_launch import launch_accepted_script_chop_proposals
from .chop_runner_trace import NO_PYTHON_TRACEBACK, capture_traceback
from .chop_runner_types import ChopRunOutcome, RunStart
from .chop_swap_guard import CodeSwapWriterProbe, overlapping_exit_reason
from .config import ChopConfig
from .state import ChopRunSource, append_chop_run_output


class _ScriptResult(Protocol):
    returncode: int | None
    output_bytes: int


def process_script_chop_result(
    *,
    lumberjack_name: str,
    chop: ChopConfig,
    run_id: str,
    started_at: datetime,
    result_path: Path,
    result: _ScriptResult,
    dry_run: bool,
    chop_verbose: bool,
    preflight: ChopPreflight,
    wait_runners_default: QueueCapacity | None,
    launch_agent_from_cwd_fn: Callable[..., Any] | None,
    launch_agents_from_cwd_fn: Callable[..., Any] | None,
    pause_requested_fn: Callable[[], bool] | None = None,
    code_swap_writer_holder_fn: CodeSwapWriterProbe | None = None,
    source: ChopRunSource = "manual",
    start: RunStart | None = None,
) -> ChopRunOutcome:
    """Validate a script result, apply dedupe, and launch accepted proposals."""
    from .chop_runner_script_result_keys import release_unlaunched_once_per_keys

    structured_result: dict[str, Any] | None = None
    proposals: list[dict[str, Any]] = []
    prepared_proposals = []
    if result_path.is_file():
        try:
            structured_result = parse_chop_result(
                result_path.read_text(encoding="utf-8")
            )
            prepared_proposals = prepare_chop_proposals(
                chop.base_name or chop.name,
                structured_result,
                target_key=chop.target_key or None,
                run_id=run_id,
                lumberjack_wait_runners=wait_runners_default,
            )
            # Clan allocation must be based on proposals that survive once-per
            # filtering. Use structural fallbacks until that set is known.
            proposals = proposal_previews(prepared_proposals, launch_plans=[])
        except Exception as exc:
            tb = capture_traceback()
            finalize_script_chop_run(
                lumberjack_name=lumberjack_name,
                chop_name=chop.name,
                run_id=run_id,
                started_at=started_at,
                status="check_error",
                exit_code=result.returncode,
                error=exc,
                tb=tb,
                result_file=result_path.name,
                dry_run=dry_run,
                preflight=preflight,
            )
            return ChopRunOutcome(
                lumberjack_name=lumberjack_name,
                chop_name=chop.name,
                status="check_error",
                run_id=run_id,
                exit_code=result.returncode,
                output_bytes=result.output_bytes,
                error=exc,
                traceback=tb,
                dry_run=dry_run,
                chop_verbose=chop_verbose,
            )

    if result.returncode != 0:
        error = RuntimeError(f"exit code {result.returncode}")
        subprocess_diagnostic = capture_chop_subprocess_diagnostic(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            exit_code=result.returncode,
        )
        swap_reason = overlapping_exit_reason(
            chop_name=chop.name,
            exit_code=result.returncode,
            output=_diagnostic_output(subprocess_diagnostic),
            started_at=started_at,
            finished_at=datetime.now(started_at.tzinfo),
            holder_fn=code_swap_writer_holder_fn,
        )
        if swap_reason is not None:
            return _record_swap_overlap_retry(
                lumberjack_name=lumberjack_name,
                chop=chop,
                run_id=run_id,
                started_at=started_at,
                result=result,
                reason=swap_reason,
                subprocess_diagnostic=subprocess_diagnostic,
                dry_run=dry_run,
                chop_verbose=chop_verbose,
                preflight=preflight,
            )
        finalize_script_chop_run(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="failure",
            exit_code=result.returncode,
            error=error,
            tb=NO_PYTHON_TRACEBACK,
            subprocess_diagnostic=subprocess_diagnostic,
            output_bytes=result.output_bytes,
            result_file=result_path.name if structured_result is not None else None,
            structured_result=structured_result,
            proposals=proposals,
            dry_run=dry_run,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="failure",
            run_id=run_id,
            exit_code=result.returncode,
            output_bytes=result.output_bytes,
            error=error,
            traceback=NO_PYTHON_TRACEBACK,
            subprocess_diagnostic=subprocess_diagnostic,
            result=structured_result,
            proposals=tuple(proposals),
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    if structured_result is None:
        finalize_script_chop_run(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="success",
            exit_code=0,
            output_bytes=result.output_bytes,
            dry_run=dry_run,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="success",
            run_id=run_id,
            exit_code=0,
            output_bytes=result.output_bytes,
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    append_structured_result_summary(
        lumberjack_name,
        chop.name,
        run_id,
        structured_result,
    )
    result_status = str(structured_result["status"])
    if result_status == "check_error":
        error = RuntimeError(
            str(
                structured_result.get("reason")
                or structured_result.get("summary")
                or "job reported a degraded check"
            )
        )
        subprocess_diagnostic = capture_chop_subprocess_diagnostic(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            exit_code=0,
        )
        finalize_script_chop_run(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="check_error",
            exit_code=0,
            error=error,
            tb=NO_PYTHON_TRACEBACK,
            subprocess_diagnostic=subprocess_diagnostic,
            output_bytes=result.output_bytes,
            result_file=result_path.name,
            structured_result=structured_result,
            proposals=proposals,
            dry_run=dry_run,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="check_error",
            run_id=run_id,
            exit_code=0,
            output_bytes=result.output_bytes,
            error=error,
            traceback=NO_PYTHON_TRACEBACK,
            subprocess_diagnostic=subprocess_diagnostic,
            result=structured_result,
            proposals=tuple(proposals),
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    if result_status in {"no_op", "undecided"}:
        undecided = result_status == "undecided"
        reason = str(structured_result["reason"]) if undecided else None
        finalize_script_chop_run(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="no_op",
            exit_code=0,
            result_file=result_path.name,
            structured_result=structured_result,
            proposals=proposals,
            dry_run=dry_run,
            reason=reason,
            preflight=preflight,
            # What the trigger saw still waits for an answer.
            checkpoint_event="action_failed" if undecided else None,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="no_op",
            run_id=run_id,
            exit_code=0,
            reason=reason,
            result=structured_result,
            proposals=tuple(proposals),
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    try:
        once_per = apply_chop_once_per(
            lumberjack_name=lumberjack_name,
            chop=chop,
            proposals=prepared_proposals,
            persist=not dry_run,
            repeat=start is not None,
        )
    except Exception as exc:
        tb = capture_traceback()
        finalize_script_chop_run(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="check_error",
            exit_code=0,
            error=exc,
            tb=tb,
            result_file=result_path.name,
            structured_result=structured_result,
            proposals=proposals,
            dry_run=dry_run,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="check_error",
            run_id=run_id,
            exit_code=0,
            error=exc,
            traceback=tb,
            result=structured_result,
            proposals=tuple(proposals),
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    if once_per.decisions:
        append_once_per_summary(
            lumberjack_name,
            chop.name,
            run_id,
            once_per.decisions,
        )
    accepted_indices = set(once_per.accepted_indices)
    accepted_proposals = [
        replace(
            proposal,
            dedupe_key=(
                once_per.decisions.get(proposal.index, {}).get("key")
                or proposal.dedupe_key
            ),
            wait_on=once_per.effective_waits[proposal.index],
        )
        for proposal in prepared_proposals
        if proposal.index in accepted_indices
    ]

    try:
        launch_plans = plan_chop_proposals(accepted_proposals)
        proposals = proposal_previews(
            prepared_proposals,
            once_per_decisions=once_per.decisions,
            effective_waits=once_per.effective_waits,
            launch_plans=launch_plans,
        )
    except Exception as exc:
        tb = capture_traceback()
        if not dry_run:
            release_unlaunched_once_per_keys(
                lumberjack_name=lumberjack_name,
                chop_name=chop.name,
                run_id=run_id,
                accepted_proposals=accepted_proposals,
                successful_launches=[],
            )
        finalize_script_chop_run(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="check_error",
            exit_code=0,
            error=exc,
            tb=tb,
            result_file=result_path.name,
            structured_result=structured_result,
            proposals=proposals,
            dry_run=dry_run,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="check_error",
            run_id=run_id,
            exit_code=0,
            error=exc,
            traceback=tb,
            result=structured_result,
            proposals=tuple(proposals),
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    if not prepared_proposals or dry_run:
        finalize_script_chop_run(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="success",
            exit_code=0,
            result_file=result_path.name,
            structured_result=structured_result,
            proposals=proposals,
            dry_run=dry_run,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="success",
            run_id=run_id,
            exit_code=0,
            result=structured_result,
            proposals=tuple(proposals),
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    if not accepted_proposals:
        reason = f"all {len(prepared_proposals)} proposal(s) skipped by once-per dedupe"
        finalize_script_chop_run(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="skipped",
            exit_code=0,
            result_file=result_path.name,
            structured_result=structured_result,
            proposals=proposals,
            dry_run=False,
            reason=reason,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="skipped",
            run_id=run_id,
            exit_code=0,
            result=structured_result,
            proposals=tuple(proposals),
            dry_run=False,
            chop_verbose=chop_verbose,
            reason=reason,
        )

    if chop.standing is not None and not chop.runs.observe:
        from .standing_launch import AgentLaunchers, launch_standing_run

        return launch_standing_run(
            lumberjack_name=lumberjack_name,
            chop=chop,
            run_id=run_id,
            started_at=started_at,
            result_path=result_path,
            preflight=preflight,
            structured_result=structured_result,
            accepted_proposals=accepted_proposals,
            launchers=AgentLaunchers(
                one=launch_agent_from_cwd_fn,
                many=launch_agents_from_cwd_fn,
                pause_requested=pause_requested_fn,
                chop_verbose=chop_verbose,
            ),
            start=start,
        )
    if chop.standing is None and source == "scheduled":
        from .standing_refusal import refuse_if_standing_task_required

        refused = refuse_if_standing_task_required(
            lumberjack_name=lumberjack_name,
            chop=chop,
            run_id=run_id,
            started_at=started_at,
            result_path=result_path,
            chop_verbose=chop_verbose,
            preflight=preflight,
            structured_result=structured_result,
            accepted_proposals=accepted_proposals,
            proposals=proposals,
        )
        if refused is not None:
            return refused
        append_chop_run_output(
            lumberjack_name,
            chop.name,
            run_id,
            "Warning: this scheduled job launches agents without a standing task. "
            "A later version of SASE will refuse that. Add standing: to the job "
            "and run sase standing new.\n",
        )
    return launch_accepted_script_chop_proposals(
        lumberjack_name=lumberjack_name,
        chop=chop,
        run_id=run_id,
        started_at=started_at,
        result_path=result_path,
        chop_verbose=chop_verbose,
        preflight=preflight,
        structured_result=structured_result,
        prepared_proposals=prepared_proposals,
        accepted_proposals=accepted_proposals,
        proposals=proposals,
        once_per_decisions=once_per.decisions,
        once_per_effective_waits=once_per.effective_waits,
        launch_plans=launch_plans,
        launch_agent_from_cwd_fn=launch_agent_from_cwd_fn,
        launch_agents_from_cwd_fn=launch_agents_from_cwd_fn,
        pause_requested_fn=pause_requested_fn,
    )


def _diagnostic_output(subprocess_diagnostic: dict[str, Any] | None) -> str | None:
    if not isinstance(subprocess_diagnostic, dict):
        return None
    excerpt = subprocess_diagnostic.get("output_excerpt")
    return excerpt if isinstance(excerpt, str) else None


def _record_swap_overlap_retry(
    *,
    lumberjack_name: str,
    chop: ChopConfig,
    run_id: str,
    started_at: datetime,
    result: _ScriptResult,
    reason: str,
    subprocess_diagnostic: dict[str, Any] | None,
    dry_run: bool,
    chop_verbose: bool,
    preflight: ChopPreflight,
) -> ChopRunOutcome:
    """Record a run killed by an overlapping code swap as an inhibited retry.

    The exit code and output diagnostic stay on the run record for forensics,
    but the run carries no error, so nothing reaches the error ring, and the
    checkpoint sees a failed action so an on-success cursor is retried.
    """
    try:
        append_chop_run_output(lumberjack_name, chop.name, run_id, f"\n{reason}\n")
    except OSError:
        pass
    finalize_script_chop_run(
        lumberjack_name=lumberjack_name,
        chop_name=chop.name,
        run_id=run_id,
        started_at=started_at,
        status="skipped",
        exit_code=result.returncode,
        subprocess_diagnostic=subprocess_diagnostic,
        output_bytes=result.output_bytes,
        dry_run=dry_run,
        reason=reason,
        preflight=preflight,
        checkpoint_event="action_failed",
    )
    return ChopRunOutcome(
        lumberjack_name=lumberjack_name,
        chop_name=chop.name,
        status="skipped",
        run_id=run_id,
        exit_code=result.returncode,
        output_bytes=result.output_bytes,
        dry_run=dry_run,
        chop_verbose=chop_verbose,
        reason=reason,
        advances_cadence=False,
        skip_reason="inhibited",
    )


__all__ = ["process_script_chop_result"]
