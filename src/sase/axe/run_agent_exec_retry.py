"""Retry and error handling for the agent execution loop."""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sase.agent.bead_cancel import BeadCanceledError, canceled_start
from sase.agent.start_refusal import StartRefusedError
from sase.axe.run_agent_exec_attempts import snapshot_attempt
from sase.axe.run_agent_helpers import append_meta_list_field
from sase.axe.runner_kill_provenance import (
    killed_loop_outcome,
    record_kill_provenance,
)
from sase.axe.runner_cut_off import leave_if_cut_off
from sase.axe.runner_signals import killed_at, was_killed
from sase.axe.runner_workspace import (
    prepare_workspace,
    prepare_workspace_with_reclone,
)
from sase.core.index_lookup_errors import IndexLookupUnavailable
from sase.llm_provider.provider_disable import get_active_provider_disable
from sase.telemetry.metrics import LLM_RETRIES
from sase.llm_provider.retry_config import (
    ProviderRetryConfig,
    RetryState,
    find_retry_config_for_error,
    get_wait_time,
    is_host_owned_failure,
    is_retryable_error,
    truncate_error_snippet,
)
from sase.llm_provider.usage_limit_config import (
    UsageLimitDetection,
    detect_usage_limit,
    find_usage_limit_detection_for_error,
)
from sase.llm_provider.usage_limit_disable import handle_possible_usage_limit

if TYPE_CHECKING:
    from sase.axe.run_agent_exec import AgentExecContext, LoopState

logger = logging.getLogger(__name__)

_RetryAction = Literal["continue", "break", "raise"]


def _has_index_lookup_failure(exc: BaseException) -> bool:
    """Return whether any linked exception is a typed index lookup failure."""
    seen: set[int] = set()
    pending = [exc]
    while pending:
        node = pending.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, IndexLookupUnavailable):
            return True
        if node.__cause__ is not None:
            pending.append(node.__cause__)
        if node.__context__ is not None:
            pending.append(node.__context__)
    return False


def _reenter_recreated_retry_workspace(ctx: AgentExecContext) -> None:
    """Chdir back into a re-created checkout and re-check the retry claim.

    The checkout was moved aside and re-materialized: the process cwd still
    points at the trashed directory, so chdir back in, re-apply
    cwd-derived environment, and re-check occupancy before the second
    preparation pass touches the new checkout.
    """
    _guard_retry_prep_not_occupied(ctx)
    os.chdir(ctx.workspace_dir)
    os.environ["SASE_ACTIVE_PROJECT_DIR"] = ctx.workspace_dir
    from sase.sdd.env import set_sdd_dir_env

    set_sdd_dir_env(
        os.environ,
        workspace_dir=ctx.workspace_dir,
        workspace_num=ctx.workspace_num,
    )


def _retry_prepare_workspace(ctx: AgentExecContext) -> None:
    """Re-prepare the checkout for a retry, re-creating it once if needed.

    Shares the launch path's last-resort fallback: when in-place healing
    fails with a re-creation-eligible error, the numbered checkout is rescued
    and re-materialized from the primary before preparing once more.
    """
    _guard_retry_prep_not_occupied(ctx)
    prepare_workspace_with_reclone(
        prepare_workspace,
        workspace_dir=ctx.workspace_dir,
        workspace_num=ctx.workspace_num,
        cl_name=ctx.cl_name,
        update_target=ctx.update_target,
        project_basename=ctx.project_name,
        backup_suffix="ace",
        project_file=ctx.project_file,
        after_recreate=lambda: _reenter_recreated_retry_workspace(ctx),
    )


def _guard_retry_prep_not_occupied(ctx: AgentExecContext) -> None:
    """Refuse a retry re-prep if this checkout is no longer this agent's.

    Same in-process guard used at initial launch prep — see
    ``run_agent_runner_setup_workspace.guard_workspace_not_occupied``. This is
    ordinarily a same-pid self-check, but it also catches the case where
    something else clobbered the claim mid-run.
    """
    from sase.core.occupancy_guard import (
        OccupancyCaller,
        ensure_workspace_not_occupied,
    )

    ensure_workspace_not_occupied(
        ctx.workspace_dir,
        project_file=ctx.project_file,
        caller=OccupancyCaller(
            pid=os.getpid(),
            workspace_num=ctx.workspace_num,
            project=ctx.project_name,
            workflow=ctx.workflow_name,
            artifacts_timestamp=ctx.artifacts_timestamp,
        ),
    )


@dataclass
class RetryTracker:
    """Mutable retry state across loop iterations."""

    retry_cfg: ProviderRetryConfig | None
    retry_errors: list[str] = field(default_factory=list)
    retry_count: int = 0
    using_fallback: bool = False
    attempt_start_epoch: float = field(default_factory=time.time)
    # The provider resolved to actually execute the agent's LLM calls (after
    # load-balancing / SASE_LLM_EXEC_PROVIDER override), used to scope
    # usage-limit detection to the provider that ran. None when the caller
    # never resolved one (e.g. no provider requested and no override set).
    execution_provider: str | None = None


def _maybe_prepend_continuation(state: LoopState, cfg: ProviderRetryConfig) -> None:
    """Prepend the retry continuation nudge to the current prompt if set.

    Idempotent: if the nudge is already at the head of the prompt, it is
    not re-applied (guards against compounding across multiple retries).
    """
    nudge = cfg.continuation_prompt
    if not nudge or not state.current_prompt:
        return
    if state.current_prompt.startswith(nudge):
        return
    state.current_prompt = f"{nudge}\n\n{state.current_prompt}"


def _resolve_fallback_provider(fallback_model: str | None) -> str | None:
    """Return the provider a configured ``fallback_model`` resolves to, if any."""
    if not fallback_model:
        return None
    from sase.llm_provider.registry import resolve_model_provider

    try:
        provider, _ = resolve_model_provider(fallback_model)
    except Exception:
        return None
    return provider


def _read_recorded_execution_provider(artifacts_dir: str | None) -> str | None:
    """Return the ``exec_llm_provider`` written for the attempt that just ran."""
    if not artifacts_dir:
        return None
    try:
        payload = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    recorded = payload.get("exec_llm_provider")
    if isinstance(recorded, str) and recorded.strip():
        return recorded
    return None


def _refresh_execution_provider(
    tracker: RetryTracker, artifacts_dir: str | None
) -> str | None:
    """Pin usage-limit attribution to the provider that just executed.

    ``_invoke.py`` records the authoritative ``exec_llm_provider`` before each
    subprocess, including after a fallback switches models. The loop-start
    provider is only a fallback for workflows that never wrote one.
    """
    recorded = _read_recorded_execution_provider(artifacts_dir)
    if recorded is not None:
        tracker.execution_provider = recorded
    return tracker.execution_provider


def _detect_usage_limit_for_error(
    error_str: str, execution_provider: str | None
) -> UsageLimitDetection | None:
    """Detect a usage-limit match for the provider that actually ran.

    When that provider is known, only its config is consulted — quoted
    another-provider limit prose must not change retry policy. Scanning
    every configured provider is reserved for workflows that genuinely
    lack execution-provider provenance.
    """
    if execution_provider:
        return detect_usage_limit(execution_provider, error_str)
    return find_usage_limit_detection_for_error(error_str)


def _usage_limit_retry_precedence(
    error_str: str,
    tracker: RetryTracker,
    active_retry_cfg: ProviderRetryConfig,
) -> tuple[UsageLimitDetection | None, bool]:
    """Return ``(detection, fallback_blocked)`` for a possible usage-limit error.

    A usage-limit match means the wait-and-retry branch must never run for
    the provider that hit it — sleeping through a retry window helps nobody
    when the provider itself just reported it is out of quota.
    ``fallback_blocked`` reports whether the configured fallback is also
    unusable (none configured, already used, resolves to the same
    now-disabled provider, or carries a *hard* disable of its own — a soft
    disable never disqualifies the fallback), in which case the caller must
    raise immediately.

    Detection failures fail open (returns ``(None, False)``) so a bug in
    this subsystem can never block an otherwise-healthy retry.
    """
    try:
        detection = _detect_usage_limit_for_error(error_str, tracker.execution_provider)
        if detection is None:
            return None, False
        fallback_provider = _resolve_fallback_provider(active_retry_cfg.fallback_model)
        fallback_disable = (
            get_active_provider_disable(fallback_provider)
            if fallback_provider is not None
            else None
        )
        fallback_ok = (
            bool(active_retry_cfg.fallback_model)
            and not tracker.using_fallback
            and fallback_provider is not None
            and fallback_provider != detection.provider
            and (fallback_disable is None or not fallback_disable.is_hard)
        )
        return detection, not fallback_ok
    except Exception:
        logger.debug(
            "usage-limit retry precedence check failed; retrying normally",
            exc_info=True,
        )
        return None, False


def _usage_limit_skip_reason(detection: UsageLimitDetection) -> str:
    return (
        f"usage limit: {detection.provider} hit its usage limit and was "
        "disabled; retry skipped instead of waiting through a futile window"
    )


def _staged_blocks_retry(artifacts_dir: str | None) -> str | None:
    """Return why a staged handoff forbids retry, or ``None`` when absent.

    Both a valid staged record and malformed staged state block automatic
    retry, fallback, re-clone, and re-preparation: the staged turn must reach
    the completion controller instead of re-running ordinary work.
    """
    if not artifacts_dir:
        return None
    try:
        from sase.agent.staged_handoff import (
            StagedHandoffError,
            read_staged_handoff,
        )

        if read_staged_handoff(artifacts_dir) is not None:
            return "staged handoff pending; retry skipped"
    except StagedHandoffError:
        return "malformed staged handoff; retry skipped"
    except Exception:  # noqa: BLE001 - retry guard fails open.
        return None
    return None


def handle_workflow_error(
    exc: Exception,
    tracker: RetryTracker,
    ctx: AgentExecContext,
    state: LoopState,
) -> _RetryAction:
    """Handle a workflow execution error with retry/fallback logic.

    Returns ``"continue"`` to retry, ``"break"`` if killed during wait,
    or ``"raise"`` to propagate the exception.
    """
    if isinstance(exc, StartRefusedError):
        raise exc
    try:
        from sase.agent.hijack.runner_boundaries import (
            check_retry_latch as _check_retry,
        )

        _check_retry(state.current_artifacts_dir or ctx.artifacts_dir)
    except StartRefusedError:
        raise
    except Exception:  # noqa: BLE001 - an unreadable latch does not stop a retry.
        pass
    error_str = str(exc)
    artifacts_dir = state.current_artifacts_dir or ctx.artifacts_dir
    staged_block_reason = _staged_blocks_retry(artifacts_dir)
    if staged_block_reason is not None:
        snippet = truncate_error_snippet(error_str)
        snapshot_attempt(
            state.current_artifacts_dir or ctx.artifacts_dir,
            tracker.retry_count + 1,
            status="raised",
            start_epoch=tracker.attempt_start_epoch,
            end_epoch=time.time(),
            error_full=error_str,
            error_snippet=snippet,
            model=ctx.agent_model,
            used_fallback=tracker.using_fallback,
            reason=staged_block_reason,
        )
        return "raise"
    _refresh_execution_provider(tracker, artifacts_dir)
    from sase.continuation_capture import (
        persist_agent_delta_best_effort,
        persist_workspace_facts_best_effort,
        release_attempt_continuation_pointers,
    )

    persist_agent_delta_best_effort(
        ctx,
        state,
        status="failed",
    )

    # Host finalizer, commit-publish, and index lookup failures never retry the agent turn.
    # Their text embeds host-owned stderr (git push, `sase stitch create`)
    # that collides with generic provider patterns ("Internal server
    # error", "rate limit"). The finalizer's own durable retry
    # (`sase stitch create --resume`) is the recovery path. This check runs
    # before usage-limit handling so finalizer stderr also cannot trigger a
    # provider disable, and it snapshots nothing: there is no retry wait
    # and no attempt snapshot for a failure that must surface immediately.
    if is_host_owned_failure(exc):
        if _has_index_lookup_failure(exc):
            logger.info(
                "host lookup failure; skipping provider retry: %s",
                truncate_error_snippet(error_str),
            )
            return "raise"
        logger.info(
            "host finalizer failure; skipping provider retry: %s",
            truncate_error_snippet(error_str),
        )
        return "raise"

    # Second writer: Claude quota errors match none of Claude's retry
    # patterns, so this function used to ``return "raise"`` before any
    # disable write. Skip when the execution provider is unknown so
    # quoted another-provider prose cannot change policy. A successful
    # ``_invoke`` write is a silent first-writer no-op here.
    if tracker.execution_provider:
        handle_possible_usage_limit(
            provider=tracker.execution_provider,
            error_text=error_str,
            model=ctx.agent_model,
            artifacts_dir=artifacts_dir,
        )

    # Try the agent's own provider config first; fall back to
    # checking all configured providers (handles the case where
    # an inner workflow step uses a different LLM provider than
    # the outer workflow).
    active_retry_cfg = tracker.retry_cfg
    if not (active_retry_cfg and is_retryable_error(error_str, active_retry_cfg)):
        active_retry_cfg = find_retry_config_for_error(error_str)

    if not active_retry_cfg:
        return "raise"

    # Promote to retry_cfg so subsequent iterations use it
    tracker.retry_cfg = active_retry_cfg
    snippet = truncate_error_snippet(error_str)
    tracker.retry_errors.append(snippet)

    # The attempt that just failed is always attempt (retry_count + 1).
    attempt_number_of_failed = tracker.retry_count + 1
    attempt_end_epoch = time.time()

    def _snapshot(
        status: Literal["failed", "raised"], *, reason: str | None = None
    ) -> None:
        snapshot_attempt(
            state.current_artifacts_dir or ctx.artifacts_dir,
            attempt_number_of_failed,
            status=status,
            start_epoch=tracker.attempt_start_epoch,
            end_epoch=attempt_end_epoch,
            error_full=error_str,
            error_snippet=snippet,
            model=ctx.agent_model,
            used_fallback=tracker.using_fallback,
            reason=reason,
        )

    # A usage-limit failure takes precedence over ordinary retry
    # classification: even if the error also matches a configured retry
    # pattern (e.g. codex's "rate limit" / "429" patterns), sleeping
    # through wait_times to re-hit an account-wide usage limit only holds
    # the workspace claim hostage for no benefit.
    usage_limit_detection, fallback_blocked_by_usage_limit = (
        _usage_limit_retry_precedence(error_str, tracker, active_retry_cfg)
    )

    can_wait_and_retry = (
        usage_limit_detection is None
        and tracker.retry_count < active_retry_cfg.max_retries
    )

    def _refuse_canceled_retry(*, snapshot: bool) -> None:
        canceled = canceled_start(artifacts_dir)
        if canceled is None:
            return
        if snapshot:
            _snapshot("raised", reason=canceled.reason)
        raise BeadCanceledError(canceled)

    if can_wait_and_retry:
        _refuse_canceled_retry(snapshot=True)
        _snapshot("failed")
        release_attempt_continuation_pointers(state, artifacts_dir)
        # Retry with wait
        tracker.retry_count += 1
        LLM_RETRIES.labels(provider=ctx.agent_llm_provider or "unknown").inc()
        _maybe_prepend_continuation(state, active_retry_cfg)
        wait_time = get_wait_time(tracker.retry_count, active_retry_cfg)
        RetryState(
            status="retrying",
            retry_count=tracker.retry_count,
            max_retries=active_retry_cfg.max_retries,
            wait_seconds=wait_time,
            next_retry_at_epoch=time.time() + wait_time,
            last_error_snippet=snippet,
        ).write_to(ctx.artifacts_dir)

        # Sleep in 1s increments
        for _ in range(wait_time):
            if was_killed():
                break
            time.sleep(1)
        if was_killed():
            turn_dir = state.current_artifacts_dir or ctx.artifacts_dir
            leave_if_cut_off(turn_dir, ctx.artifacts_dir)
            record_kill_provenance(turn_dir, state, kill_time=killed_at())
            state.loop_outcome = killed_loop_outcome(turn_dir, state)
            return "break"
        # The wait is long enough for a person to cancel the bead.
        _refuse_canceled_retry(snapshot=False)

        # ----------------------------------------------------------------
        # Spawn-on-retry path (opt-in via ProviderRetryConfig.spawn_new_agent)
        # ----------------------------------------------------------------
        # When the active provider's retry config sets spawn_new_agent=True,
        # we replace the in-process retry with a fresh detached child agent
        # (as if `sase run` had been invoked).  The child inherits the
        # workspace claim, chat history, plan path, and continuation nudge
        # via retry_handoff.json.  On spawn-side failure we fall back to
        # the legacy in-process retry path so the user is never worse off.
        if active_retry_cfg.spawn_new_agent and not ctx.is_home_mode:
            from sase.axe.run_agent_retry_spawn import (
                mark_parent_retried,
                spawn_retry_agent,
            )

            spawn_result = spawn_retry_agent(
                ctx=ctx,
                state=state,
                tracker=tracker,
                error_snippet=snippet,
                continuation_prompt=active_retry_cfg.continuation_prompt,
            )
            if spawn_result is not None:
                mark_parent_retried(
                    artifacts_dir=ctx.artifacts_dir,
                    child_artifacts_timestamp=spawn_result["child_artifacts_timestamp"],
                    chain_root_timestamp=spawn_result["chain_root_timestamp"],
                    handoff_path=spawn_result["handoff_path"],
                    error_category=spawn_result["error_category"],
                    agent_name=ctx.agent_name,
                )
                # Mark the loop outcome as retried-and-handed-off so the
                # parent runner exits cleanly with FAILED status, leaving
                # the child to carry the work forward.
                state.loop_outcome = "failed_retried"
                return "break"
            # Spawn failed — fall through to the in-process retry path.

        # Re-prepare workspace
        RetryState(
            status="running_retry",
            retry_count=tracker.retry_count,
            max_retries=active_retry_cfg.max_retries,
            last_error_snippet=snippet,
        ).write_to(ctx.artifacts_dir)
        append_meta_list_field(
            ctx.artifacts_dir,
            "retry_started_at",
            datetime.now(UTC).isoformat(),
        )
        if (
            ctx.update_target
            and not ctx.is_home_mode
            and not active_retry_cfg.preserve_workspace
        ):
            _retry_prepare_workspace(ctx)
        os.chdir(ctx.workspace_dir)
        os.environ["SASE_ACTIVE_PROJECT_DIR"] = ctx.workspace_dir
        from sase.sdd.env import set_sdd_dir_env

        set_sdd_dir_env(
            os.environ,
            workspace_dir=ctx.workspace_dir,
            workspace_num=ctx.workspace_num,
        )
        persist_workspace_facts_best_effort(ctx, state)
        tracker.attempt_start_epoch = time.time()
        return "continue"

    elif (
        active_retry_cfg.fallback_model
        and not tracker.using_fallback
        and not fallback_blocked_by_usage_limit
    ):
        _refuse_canceled_retry(snapshot=True)
        _snapshot("failed")
        release_attempt_continuation_pointers(state, artifacts_dir)
        # Fallback to alternate model
        tracker.using_fallback = True
        os.environ["SASE_MODEL_OVERRIDE"] = active_retry_cfg.fallback_model
        RetryState(
            status="running_fallback",
            retry_count=tracker.retry_count,
            max_retries=active_retry_cfg.max_retries,
            fallback_model=active_retry_cfg.fallback_model,
            using_fallback=True,
            last_error_snippet=snippet,
        ).write_to(ctx.artifacts_dir)
        append_meta_list_field(
            ctx.artifacts_dir,
            "retry_started_at",
            datetime.now(UTC).isoformat(),
        )

        if (
            ctx.update_target
            and not ctx.is_home_mode
            and not active_retry_cfg.preserve_workspace
        ):
            _retry_prepare_workspace(ctx)
        os.chdir(ctx.workspace_dir)
        os.environ["SASE_ACTIVE_PROJECT_DIR"] = ctx.workspace_dir
        from sase.sdd.env import set_sdd_dir_env

        set_sdd_dir_env(
            os.environ,
            workspace_dir=ctx.workspace_dir,
            workspace_num=ctx.workspace_num,
        )
        persist_workspace_facts_best_effort(ctx, state)
        tracker.attempt_start_epoch = time.time()
        return "continue"

    if usage_limit_detection is not None:
        _snapshot("raised", reason=_usage_limit_skip_reason(usage_limit_detection))
    else:
        _snapshot("raised")
    return "raise"
