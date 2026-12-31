"""Refusal handling for scheduled jobs that propose agents without a standing task."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from sase.feature_flags import FeatureFlag, current_flags

from .chop_policy import ChopPreflight
from .chop_runner_script_lifecycle import finalize_script_chop_run
from .chop_runner_script_result_keys import release_unlaunched_once_per_keys
from .chop_runner_trace import NO_PYTHON_TRACEBACK
from .chop_runner_types import ChopRunOutcome
from .config import ChopConfig
from .standing_notices import tell_missing_standing_task
from .state import append_chop_run_output


def refuse_if_standing_task_required(
    *,
    lumberjack_name: str,
    chop: ChopConfig,
    run_id: str,
    started_at: datetime,
    result_path: Path,
    chop_verbose: bool,
    preflight: ChopPreflight,
    structured_result: dict[str, Any],
    accepted_proposals: list[Any],
    proposals: list[dict[str, Any]],
) -> ChopRunOutcome | None:
    """Refuse a scheduled launch without a standing task when required by flag."""
    if not current_flags().enabled(FeatureFlag.scheduled_agents_require_standing_task):
        return None
    job_label = f"{lumberjack_name}/{chop.name}"
    reason = (
        f"Refused scheduled agent launch for {job_label}: "
        "this job names no standing task. "
        "Add `standing: <key>` to the job config and run `sase standing new`."
    )
    append_chop_run_output(lumberjack_name, chop.name, run_id, f"Error: {reason}\n")
    release_unlaunched_once_per_keys(
        lumberjack_name=lumberjack_name,
        chop_name=chop.name,
        run_id=run_id,
        accepted_proposals=accepted_proposals,
        successful_launches=[],
        after="standing task required",
    )
    error = RuntimeError(reason)
    finalize_script_chop_run(
        lumberjack_name=lumberjack_name,
        chop_name=chop.name,
        run_id=run_id,
        started_at=started_at,
        status="action_failed",
        exit_code=0,
        error=error,
        tb=NO_PYTHON_TRACEBACK,
        result_file=result_path.name,
        structured_result=structured_result,
        proposals=proposals,
        launches=[],
        dry_run=False,
        reason=reason,
        preflight=preflight,
        checkpoint_event="action_failed",
    )
    tell_missing_standing_task(lumberjack_name, chop.base_name or chop.name)
    return ChopRunOutcome(
        lumberjack_name=lumberjack_name,
        chop_name=chop.name,
        status="action_failed",
        run_id=run_id,
        exit_code=0,
        error=error,
        traceback=NO_PYTHON_TRACEBACK,
        result=structured_result,
        proposals=tuple(proposals),
        launches=(),
        dry_run=False,
        chop_verbose=chop_verbose,
        reason=reason,
    )


__all__ = ["refuse_if_standing_task_required"]
