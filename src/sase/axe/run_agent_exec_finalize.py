"""Final outcome assembly for the agent execution loop.

Chat persistence and artifact processing live in focused sibling modules. Private
helper imports remain available here for compatibility with existing callers.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

from sase.agent.bead_cancel import CANCELED_START_OUTCOME
from sase.axe.run_agent_exec_finalize_artifacts import (
    collect_default_artifacts as _collect_default_artifacts,
    commit_records_from_step_output as _commit_records,
    enforce_artifact_retention as _enforce_artifact_retention,
    normalized_path as _normalized_path,
    render_markdown_pdfs as _render_markdown_pdfs,
    sdd_repo_scans as _sdd_repo_scans,
)
from sase.axe.run_agent_exec_finalize_chat import (
    final_done_agent_name as _final_done_agent_name,
    final_execution_provider as _final_execution_provider,
    final_transcript_model_provider as _final_transcript_model_provider,
    link_saved_chats as _link_saved_chats,
    metadata_str as _metadata_str,
    read_plan_path as _read_plan_path,
    read_retry_handoff_meta as _read_retry_handoff_meta,
    read_transcript_agent_meta as _read_transcript_agent_meta,
)
from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
from sase.axe.run_agent_exec_retry import RetryTracker
from sase.axe.run_agent_exec_types import AgentExecContext, AgentExecResult, LoopState
from sase.axe.run_agent_helpers import extract_step_output_and_diff_path
from sase.axe.run_agent_helpers import is_workflow_noop
from sase.core.dismissed_agent_completion import (
    SHELL_HANDOFF_OUTCOMES,
    SUCCESS_OUTCOME,
)
from sase.axe.run_agent_phases import build_done_marker
from sase.history.chat import save_chat_history
from sase.history.chat_extras import format_extra_sections
from sase.llm_provider.retry_config import RetryState

_COMPLETED_MARKER_LOOP_OUTCOMES = frozenset({SUCCESS_OUTCOME}) | SHELL_HANDOFF_OUTCOMES
_SUCCESSFUL_LOOP_OUTCOMES = (
    frozenset({SUCCESS_OUTCOME, "epic_approved"}) | SHELL_HANDOFF_OUTCOMES
)

_ORIGINAL_EXTRACT_STEP_OUTPUT_AND_DIFF_PATH = extract_step_output_and_diff_path
_ORIGINAL_FORMAT_EXTRA_SECTIONS = format_extra_sections
_ORIGINAL_IS_WORKFLOW_NOOP = is_workflow_noop
_ORIGINAL_SAVE_CHAT_HISTORY = save_chat_history
_LOGGER = logging.getLogger(__name__)


def _compat_attr(name: str, current: Any, original: Any) -> Any:
    """Honor legacy patches applied to ``sase.axe.run_agent_exec``."""
    if current is not original:
        return current
    exec_mod = sys.modules.get("sase.axe.run_agent_exec")
    return getattr(exec_mod, name, current) if exec_mod is not None else current


def _extract_step_output_and_diff_path(artifacts_dir: str) -> Any:
    func = _compat_attr(
        "extract_step_output_and_diff_path",
        extract_step_output_and_diff_path,
        _ORIGINAL_EXTRACT_STEP_OUTPUT_AND_DIFF_PATH,
    )
    return func(artifacts_dir)


def _format_extra_sections(artifacts_dir: str) -> str:
    func = _compat_attr(
        "format_extra_sections",
        format_extra_sections,
        _ORIGINAL_FORMAT_EXTRA_SECTIONS,
    )
    return func(artifacts_dir)


def _is_workflow_noop(artifacts_dir: str) -> bool:
    func = _compat_attr(
        "is_workflow_noop",
        is_workflow_noop,
        _ORIGINAL_IS_WORKFLOW_NOOP,
    )
    return func(artifacts_dir)


def _save_chat_history(**kwargs: Any) -> str:
    func = _compat_attr(
        "save_chat_history",
        save_chat_history,
        _ORIGINAL_SAVE_CHAT_HISTORY,
    )
    return func(**kwargs)


def _last_saved_chat_path(state: LoopState) -> str | None:
    if not state.saved_chat_paths:
        return None
    return state.saved_chat_paths[-1][1]


def _finalizer_reports_failure(artifacts_dir: str | None) -> bool:
    """Return whether the finalizer aggregate in *artifacts_dir* says failed.

    A shell handoff (monitor, gate) must not mask a failed finalizer as a
    completed run: when this is true the handoff done marker is written with
    a ``failed`` outcome instead of ``completed``.
    """
    if not artifacts_dir:
        return False
    try:
        with open(
            os.path.join(artifacts_dir, "finalizer_result.json"), encoding="utf-8"
        ) as handle:
            payload = json.load(handle)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return False
    return isinstance(payload, dict) and payload.get("status") == "failed"


def _build_retry_metadata(tracker: RetryTracker) -> dict[str, Any] | None:
    if tracker.retry_count <= 0 and not tracker.using_fallback:
        return None
    retry_meta: dict[str, Any] = {
        "retry_count": tracker.retry_count,
        "retry_errors": tracker.retry_errors,
        "used_fallback": tracker.using_fallback,
    }
    if tracker.using_fallback and tracker.retry_cfg:
        retry_meta["fallback_model"] = tracker.retry_cfg.fallback_model
    return retry_meta


def _ring_enqueued_publication_after_done(
    ctx: AgentExecContext,
    *,
    run_id: str,
) -> None:
    """Wake the host publisher after this run's done marker is durable."""

    try:
        from sase.agents_sync._commit_publication_queue import (
            resolve_publication_project_key,
        )
        from sase.agents_sync.publication_outbox import list_agent_publications

        project_key = resolve_publication_project_key(ctx.workspace_dir)
        if project_key is None:
            return
        if not any(
            item.run_id == run_id for item in list_agent_publications(project_key)
        ):
            return

        from sase.agents_sync.publication_doorbell import ring_publication_doorbell

        ring_publication_doorbell(project_key)
    except Exception:  # noqa: BLE001 - the publisher's backstop remains available.
        _LOGGER.warning(
            "Could not ring agent-publication doorbell for completed run %s",
            run_id,
            exc_info=True,
        )


def _settle_commit_expectation(ctx: AgentExecContext, state: LoopState) -> None:
    """Settle the turn's commit expectation once its outcome is final.

    Warn-only: the settlement never raises and never changes the outcome.
    """
    try:
        from sase.finalizers.commit_expectation_settlement import (
            settle_agent_turn_commit_expectation,
        )

        extra = (
            (ctx.artifacts_dir,)
            if ctx.artifacts_dir and ctx.artifacts_dir != state.current_artifacts_dir
            else ()
        )
        settle_agent_turn_commit_expectation(
            state.current_artifacts_dir,
            loop_outcome=state.loop_outcome,
            extra_turn_dirs=extra,
        )
    except Exception:  # noqa: BLE001 - settlement never fails a finished run.
        _LOGGER.warning(
            "could not settle commit expectation for %s",
            state.current_artifacts_dir,
            exc_info=True,
        )


def _restore_execution_env(state: LoopState) -> None:
    os.environ.pop("SASE_ARTIFACTS_DIR", None)
    os.environ.pop("SASE_PLAN", None)
    os.environ.pop("SASE_AGENT_ROOT_TIMESTAMP", None)
    if state.original_agent_timestamp is None:
        os.environ.pop("SASE_AGENT_TIMESTAMP", None)
    else:
        os.environ["SASE_AGENT_TIMESTAMP"] = state.original_agent_timestamp


def _root_done_marker(
    root_artifacts_dir: str, done_marker: dict[str, Any]
) -> dict[str, Any]:
    """Copy the final member's done marker for the root artifact dir.

    The root row mirrors the chain's outcome and response, but the marker's
    ``name`` belongs to the final member's own artifact dir. Claiming it here
    would map that member's name to the root in the name registry, so a forced
    reuse of the member would wipe the root too.
    """
    root_marker = dict(done_marker)
    root_name = _metadata_str(_read_transcript_agent_meta(root_artifacts_dir), "name")
    if root_name is None:
        root_marker.pop("name", None)
    else:
        root_marker["name"] = root_name
    return root_marker


def finalize_loop(
    ctx: AgentExecContext,
    state: LoopState,
    tracker: RetryTracker,
    result: Any,
) -> AgentExecResult:
    """Post-loop cleanup: retry state, done marker, result construction."""
    from sase.axe.runner_lifecycle_phase import (
        current_lifecycle_phase,
        mark_lifecycle_phase,
    )

    phase_before_finalizing = current_lifecycle_phase()
    mark_lifecycle_phase(ctx.artifacts_dir, "finalizing")
    if state.loop_outcome != "hijacked" and state.loop_outcome:
        try:
            from sase.agent.hijack.runner_boundaries import (
                moot_runner_latch_at_run_end as _moot_at_run_end,
            )

            _moot_at_run_end(state.current_artifacts_dir, str(state.loop_outcome))
        except Exception:  # noqa: BLE001 - moot is best-effort; keep real outcome.
            _LOGGER.warning(
                "could not moot hijack latch at run end for %s",
                state.current_artifacts_dir,
                exc_info=True,
            )
    RetryState.delete_from(ctx.artifacts_dir)
    fallback_model_override = os.environ.get("SASE_MODEL_OVERRIDE")
    fallback_model_label = None
    if fallback_model_override:
        from sase.agent.identity import resolve_turn_model_label

        fallback_model_label = resolve_turn_model_label(state.current_artifacts_dir)
    if "SASE_MODEL_OVERRIDE" in os.environ:
        del os.environ["SASE_MODEL_OVERRIDE"]

    retry_meta = _build_retry_metadata(tracker)
    _restore_execution_env(state)
    done_agent_name = _final_done_agent_name(ctx, state)
    metadata_model, metadata_llm_provider = _final_transcript_model_provider(
        ctx,
        state,
        tracker,
        fallback_model_override,
    )
    if fallback_model_label and metadata_model and metadata_llm_provider:
        from sase.axe.run_agent_helpers_artifacts import update_meta_fields

        written_artifact_dirs: set[str] = set()
        for artifacts_dir in (state.current_artifacts_dir, ctx.artifacts_dir):
            if not artifacts_dir or artifacts_dir in written_artifact_dirs:
                continue
            written_artifact_dirs.add(artifacts_dir)
            try:
                update_meta_fields(
                    artifacts_dir,
                    {
                        "llm_provider": metadata_llm_provider,
                        "model": metadata_model,
                    },
                )
            except Exception:  # noqa: BLE001 - finalize model provenance best-effort.
                _LOGGER.warning(
                    "could not persist fallback model metadata for %s",
                    artifacts_dir,
                    exc_info=True,
                )
    execution_llm_provider = _final_execution_provider(state)
    if state.loop_outcome in SHELL_HANDOFF_OUTCOMES:
        done_agent_name = (
            _metadata_str(
                _read_transcript_agent_meta(state.current_artifacts_dir),
                "name",
            )
            or done_agent_name
        )

    saved_path: str | None = None
    diff_path: str | None = None
    markdown_pdf_paths: list[str] = []
    markdown_source_count = 0
    image_paths: list[str] = []
    video_paths: list[str] = []
    step_output: dict[str, Any] | None = None

    if (
        state.loop_outcome in {"completed", CANCELED_START_OUTCOME}
        and result is not None
    ):
        # A turn whose next step was refused still gave its own answer.
        response_content = getattr(result, "response_text", "") or ""
    else:
        response_content = ""

    if state.loop_outcome in SHELL_HANDOFF_OUTCOMES:
        saved_path = _last_saved_chat_path(state)
    if saved_path is None:
        extra = _format_extra_sections(state.current_artifacts_dir)
        saved_path = _save_chat_history(
            prompt=state.current_prompt,
            response=response_content,
            workflow="ace-run",
            agent=done_agent_name,
            timestamp=ctx.timestamp,
            extra_sections=extra,
            branch_or_workspace=ctx.cl_name,
            metadata_agent=done_agent_name,
            metadata_model=metadata_model,
            metadata_llm_provider=metadata_llm_provider,
            metadata_multi_agent_prompt=ctx.multi_agent_prompt_file,
        )
    print(f"\nChat history saved to: {saved_path}")

    if state.loop_outcome in _COMPLETED_MARKER_LOOP_OUTCOMES:
        if state.loop_outcome == "completed":
            try:
                from sase.agent.escalation_stage import (
                    maybe_resolve_escalation_incident,
                )

                maybe_resolve_escalation_incident(state.current_artifacts_dir)
            except Exception:  # noqa: BLE001 - resolve is best-effort at run end.
                _LOGGER.warning(
                    "could not resolve escalation incident for %s",
                    state.current_artifacts_dir,
                    exc_info=True,
                )
        continuation_projection: dict[str, str] | None = None
        if state.loop_outcome == "completed":
            from sase.continuation_capture import persist_agent_delta_best_effort

            continuation_result = persist_agent_delta_best_effort(
                ctx,
                state,
                status="completed",
                final_response=response_content,
            )
            if continuation_result is not None:
                continuation_projection = continuation_result.marker_projection()
        else:
            from sase.continuation_capture import read_latest_manifest_projection

            continuation_projection = read_latest_manifest_projection(
                state.current_artifacts_dir
            )
        if state.loop_outcome == "completed":
            _link_saved_chats(state, saved_path)
        plan_path = _read_plan_path(state.current_artifacts_dir)
        step_output, diff_path = _extract_step_output_and_diff_path(
            state.current_artifacts_dir
        )
        (
            markdown_pdf_paths,
            markdown_source_count,
            image_paths,
            video_paths,
            default_artifacts_persisted,
        ) = _collect_default_artifacts(ctx, state, saved_path, diff_path, step_output)
        _enforce_artifact_retention()

        completed_outcome = "completed"
        if state.loop_outcome in SHELL_HANDOFF_OUTCOMES and _finalizer_reports_failure(
            state.current_artifacts_dir
        ):
            completed_outcome = "failed"
        handoff_failure_facts: dict[str, Any] | None = None
        if completed_outcome == "failed":
            from sase.axe.runner_failure_facts import capture_failure_facts

            handoff_failure_facts = capture_failure_facts(
                None,
                phase=(
                    phase_before_finalizing
                    if phase_before_finalizing == "handoff"
                    else "finalizing"
                ),
            )
        if state.loop_outcome == "completed" and _is_workflow_noop(
            state.current_artifacts_dir
        ):
            completed_outcome = "noop"
        done_marker = build_done_marker(
            ctx.cl_name,
            ctx.project_file,
            ctx.timestamp,
            ctx.artifacts_timestamp,
            ctx.workspace_num,
            ctx.workspace_dir,
            ctx.output_path,
            completed_outcome,
            kill_source=state.kill_source,
            kill_evidence=state.kill_evidence,
            agent_name=done_agent_name,
            agent_model=ctx.agent_model,
            agent_llm_provider=ctx.agent_llm_provider,
            agent_exec_llm_provider=execution_llm_provider,
            agent_vcs_provider=ctx.agent_vcs_provider,
            agent_hidden=ctx.agent_hidden,
            response_path=saved_path,
            step_output=step_output,
            diff_path=diff_path,
            plan_path=plan_path,
            markdown_pdf_paths=markdown_pdf_paths,
            image_paths=image_paths,
            video_paths=video_paths,
            retry_metadata=retry_meta,
            default_artifacts_persisted=default_artifacts_persisted,
            failure_facts=handoff_failure_facts,
        )
        if continuation_projection is not None:
            done_marker["continuation"] = continuation_projection
        done_path = write_done_marker_and_update_index(
            state.current_artifacts_dir,
            done_marker,
        )
        print(f"Done marker written to: {done_path}")
    else:
        retried_as_timestamp: str | None = None
        retry_chain_root_timestamp: str | None = None
        retry_error_category: str | None = None
        if state.loop_outcome == "failed_retried":
            actual_outcome = "failed"
            (
                retried_as_timestamp,
                retry_chain_root_timestamp,
                retry_error_category,
            ) = _read_retry_handoff_meta(ctx)
        else:
            actual_outcome = state.loop_outcome

        from sase.axe.runner_failure_facts import capture_failure_facts
        from sase.axe.runner_lifecycle_phase import current_lifecycle_phase

        loop_failure_facts: dict[str, Any] | None = None
        if actual_outcome == "failed":
            loop_failure_facts = capture_failure_facts(
                None,
                phase=(
                    phase_before_finalizing
                    if phase_before_finalizing == "handoff"
                    else current_lifecycle_phase()
                ),
            )
        hijack_recovery: dict[str, Any] | None = None
        if actual_outcome == "hijacked":
            from sase.agent._user_kill_intent import pending_hijack_recovery
            from sase.agent.hijack_provenance import provenance_fields

            hijack_recovery = pending_hijack_recovery(state.current_artifacts_dir)
            try:
                from sase.agent.hijack.runner_boundaries import (
                    observe_runner_latch as _observe_latch,
                )

                _hijacked_observed = _observe_latch(
                    state.current_artifacts_dir, "run_end"
                )
                if str(_hijacked_observed.get("verdict") or "") == "applied":
                    _hid = _hijacked_observed.get("hijack_id")
                    _hrec = _hijacked_observed.get("record") or {}
                    if isinstance(_hid, str) and _hid:
                        hijack_recovery = {
                            "state": "applied",
                            "kind": "hijack",
                            "hijack_id": _hid,
                            "boundary": _hrec.get("boundary"),
                            "boundary_outcome": _hrec.get("boundary_outcome"),
                            "suppressed_followup": _hrec.get("suppressed_followup"),
                            **provenance_fields(_hrec),
                        }
            except Exception:  # noqa: BLE001 - intent recovery remains fallback.
                _LOGGER.warning(
                    "could not read applied hijack latch at finalize for %s",
                    state.current_artifacts_dir,
                    exc_info=True,
                )
        done_marker = build_done_marker(
            ctx.cl_name,
            ctx.project_file,
            ctx.timestamp,
            ctx.artifacts_timestamp,
            ctx.workspace_num,
            ctx.workspace_dir,
            ctx.output_path,
            actual_outcome,
            kill_source=state.kill_source,
            kill_evidence=state.kill_evidence,
            agent_name=done_agent_name,
            agent_model=ctx.agent_model,
            agent_llm_provider=ctx.agent_llm_provider,
            agent_exec_llm_provider=execution_llm_provider,
            agent_vcs_provider=ctx.agent_vcs_provider,
            agent_hidden=ctx.agent_hidden,
            response_path=saved_path,
            retry_metadata=retry_meta,
            retried_as_timestamp=retried_as_timestamp,
            retry_chain_root_timestamp=retry_chain_root_timestamp,
            retry_error_category=retry_error_category,
            failure_facts=loop_failure_facts,
            recovery=hijack_recovery,
            stop_reason=(
                state.stop_reason if actual_outcome == CANCELED_START_OUTCOME else None
            ),
        )
        done_path = write_done_marker_and_update_index(
            state.current_artifacts_dir,
            done_marker,
        )
        print(f"Done marker written to: {done_path} (outcome: {state.loop_outcome})")
        if actual_outcome == CANCELED_START_OUTCOME:
            print(f"Stopped: {state.stop_reason}")
        if actual_outcome == "hijacked":
            try:
                from sase.agent.hijack.ledger import mark_stopping_if_requested

                mark_stopping_if_requested(state.current_artifacts_dir)
            except Exception:  # noqa: BLE001 - settlement is best-effort here.
                _LOGGER.warning(
                    "could not advance hijack ledger after hijacked done marker",
                    exc_info=True,
                )

    try:
        from sase.axe.run_agent_exec_staged_inactive import maybe_settle_inactive_stage

        maybe_settle_inactive_stage(state.current_artifacts_dir, blocking=False)
    except Exception:  # noqa: BLE001 - settlement is best effort after done.json.
        _LOGGER.warning(
            "could not settle inactive staged handoff after done marker for %s",
            state.current_artifacts_dir,
            exc_info=True,
        )

    if state.current_artifacts_dir != ctx.artifacts_dir:
        write_done_marker_and_update_index(
            ctx.artifacts_dir,
            _root_done_marker(ctx.artifacts_dir, done_marker),
        )

    if state.loop_outcome != CANCELED_START_OUTCOME:
        # Nobody waits for the commit of a bead that was canceled.
        _settle_commit_expectation(ctx, state)

    _ring_enqueued_publication_after_done(
        ctx,
        run_id=state.original_agent_timestamp or ctx.timestamp,
    )

    return AgentExecResult(
        success=state.loop_outcome in _SUCCESSFUL_LOOP_OUTCOMES,
        outcome=state.loop_outcome,
        saved_path=saved_path,
        diff_path=diff_path,
        markdown_pdf_paths=markdown_pdf_paths,
        markdown_source_count=markdown_source_count,
        image_paths=image_paths,
        video_paths=video_paths,
        current_artifacts_dir=state.current_artifacts_dir,
        step_output=step_output,
        workspace_dir=ctx.workspace_dir,
        workspace_num=ctx.workspace_num,
    )


_finalize_loop = finalize_loop
