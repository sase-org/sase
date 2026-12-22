"""Accepted-plan follow-up handling for the agent execution loop."""

from __future__ import annotations

import json
import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.axe._run_agent_exec_plan_accept_archive import (
    PlanArchiveProtocolError,
    validate_current_archive_protocol,
    validate_saved_plan_path,
)
from sase.axe._run_agent_exec_plan_accept_coder import build_coder_successor_request
from sase.axe.run_agent_exec_names import exec_turn_name
from sase.axe.run_agent_exec_plan import record_workflow_metadata

# Re-exported so successor model-meta writers honor accept-module test doubles.
from sase.axe.agent_meta import write_agent_meta_atomic
from sase.axe.run_agent_successor import (
    SuccessorRequest,
    continue_as_successor,
    write_followup_model_meta as _write_followup_model_meta,
)
from sase.axe.run_agent_exec_plan_accept_sdd import (
    accepted_plan_action_for_meta as _accepted_plan_action_for_meta,
    notify_epic_launch_failure as _notify_epic_launch_failure,
    publish_planner_prompt_archive as _publish_planner_prompt_archive,
    record_epic_store_failure,
    require_usable_sdd_store as _require_usable_sdd_store,
    store_failure_detail as _store_failure_detail,
)
from sase.axe.run_agent_exec_plan_artifacts import store_followup_prompt_artifact
from sase.axe.run_agent_exec_plan_sdd import (
    commit_sdd_files_for_exec_plan,
    plan_tier_for_action,
)
from sase.axe.run_agent_helpers import (
    create_followup_artifacts,
    promote_to_workflow,
    update_meta_field,
)

# Re-exported so successor model-meta writers honor accept-module test doubles.
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)

if TYPE_CHECKING:
    from sase.axe.run_agent_exec import AgentExecContext, LoopState

logger = logging.getLogger(__name__)

_store_followup_prompt_artifact = store_followup_prompt_artifact


@dataclass(frozen=True)
class _AcceptedPlanPreparation:
    """Prepared accepted-plan outcome before any in-process successor spawn."""

    outcome: str | None = None
    successor: SuccessorRequest | None = None


def _commit_sdd_files(
    workspace_dir: str, plan_name: str, *, plan_tier: str = "tale"
) -> bool:
    return commit_sdd_files_for_exec_plan(
        workspace_dir,
        plan_name,
        plan_tier=plan_tier,
        logger=logger,
        subprocess_run=subprocess.run,
    )


def _read_followup_provider_model(artifacts_dir: str) -> tuple[str | None, str | None]:
    """Return ``(llm_provider, model)`` already written to ``agent_meta.json``."""
    meta_path = Path(artifacts_dir) / "agent_meta.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None, None
    if not isinstance(meta, dict):
        return None, None
    provider = meta.get("llm_provider")
    model = meta.get("model")
    return (
        provider if isinstance(provider, str) and provider else None,
        model if isinstance(model, str) and model else None,
    )


def _write_followup_effort_meta(state: LoopState, followup_prompt: str) -> None:
    """Record the follow-up agent's resolved reasoning effort, when set."""
    from sase.llm_provider.config import resolve_effective_effort
    from sase.llm_provider.preprocessing import preprocess_prompt_early
    from sase.llm_provider.registry import (
        honoured_reasoning_effort,
        resolve_model_provider_with_effort,
    )

    result = preprocess_prompt_early(followup_prompt)
    resolved_provider: str | None = None
    resolved_model: str | None = None
    alias_effort: str | None = None
    if result.directives.model:
        resolved_provider, resolved_model, alias_effort = (
            resolve_model_provider_with_effort(
                result.directives.model,
                result.directives.model_alias_overrides,
            )
        )
    else:
        resolved_provider, resolved_model = _read_followup_provider_model(
            state.current_artifacts_dir
        )
    reasoning_effort, effort_explicit = resolve_effective_effort(
        result.directives, alias_effort
    )
    if not effort_explicit and reasoning_effort is not None:
        reasoning_effort = honoured_reasoning_effort(
            resolved_provider,
            reasoning_effort,
            model=resolved_model,
        )
    if reasoning_effort:
        update_meta_field(
            state.current_artifacts_dir, "reasoning_effort", reasoning_effort
        )


def _record_epic_store_failure(
    plan_result: Any,
    ctx: AgentExecContext,
    state: LoopState,
    store_unusable_error: str,
) -> str | None:
    return record_epic_store_failure(
        plan_result,
        ctx,
        state,
        store_unusable_error,
        update_meta=update_meta_field,
        notify_failure=_notify_epic_launch_failure,
        log=logger,
    )


def prepare_accepted_plan_successor(
    plan_result: Any,
    ctx: AgentExecContext,
    state: LoopState,
) -> _AcceptedPlanPreparation:
    """Persist SDD files for an accepted plan and prepare its follow-up."""
    if plan_result.action == "epic":
        from sase.plan_approval_actions import require_plan_approval_validation

        require_plan_approval_validation(plan_result.plan_file, "epic")

    update_meta_field(state.current_artifacts_dir, "plan_approved", True)
    update_meta_field(
        state.current_artifacts_dir,
        "plan_action",
        _accepted_plan_action_for_meta(plan_result),
    )
    source_plan_agent_name = exec_turn_name(ctx, state)

    # The planner always owns its prompt archive entry. For epics, the canonical
    # ``sase bead work`` command exclusively owns the plan file itself.
    from sase.sdd.files import (
        commit_sdd_store_files,
        ensure_bare_git_sdd_initialized,
        expand_prompt_for_spec,
        get_yyyymm,
        write_sdd_files,
        write_sdd_spec,
    )
    from sase.sdd.store import materialize_sdd_store

    is_epic = plan_result.action == "epic"
    raw_saved_plan = getattr(plan_result, "saved_plan_path", None)
    published_plan_path = (
        Path(raw_saved_plan)
        if isinstance(raw_saved_plan, str) and raw_saved_plan.strip()
        else None
    )
    host_archive_ref = validate_current_archive_protocol(
        plan_result,
        published_plan_path,
    )
    sdd_store: Any | None = None
    sdd_plan_name: str | None = None
    sdd_plan_path: Path | None = None
    sdd_plan_meta: str | None = None
    sdd_prompt_path_obj: Path | None = None
    sdd_commit_paths: list[Path] = []
    sdd_in_tree = True  # safe default (in-tree path is the no-op path)
    sdd_sidecar_storage = False
    sdd_dir = Path(ctx.workspace_dir)
    store_unusable_error: str | None = None
    try:
        sdd_store = materialize_sdd_store(ctx.workspace_dir, ctx.workspace_num)
        _require_usable_sdd_store(sdd_store.repo_root)
        sdd_in_tree = sdd_store.is_in_tree
        sdd_sidecar_storage = sdd_store.is_sidecar_storage
        sdd_dir = sdd_store.sdd_dir
        if published_plan_path is not None and host_archive_ref is None:
            published_plan_path = validate_saved_plan_path(
                published_plan_path,
                sdd_store,
            )
        if sdd_in_tree:
            ensure_bare_git_sdd_initialized(
                ctx.workspace_dir,
                commit=True,
                push=False,
            )
        sdd_plan_name = os.path.splitext(os.path.basename(plan_result.plan_file))[0]
        archive_month = get_yyyymm()
        try:
            expanded = expand_prompt_for_spec(state.current_prompt)
        except Exception:
            logger.warning(
                "Spec prompt expansion failed, using raw prompt", exc_info=True
            )
            expanded = state.current_prompt
        if source_plan_agent_name is not None:
            sdd_prompt_path_obj = _publish_planner_prompt_archive(
                ctx,
                state,
                agent_name=source_plan_agent_name,
                prompt_content=expanded,
                plan_name=sdd_plan_name,
                yyyymm=archive_month,
            )
        else:
            logger.warning(
                "Planner prompt archive publication skipped: agent name unavailable"
            )
        if is_epic:
            sdd_prompt_path_obj, sdd_plan_path = write_sdd_spec(
                sdd_dir,
                sdd_plan_name,
                expanded,
                plans_root=sdd_store.kind_root("plans"),
                prompt_path=sdd_prompt_path_obj,
                yyyymm=archive_month,
            )
        elif host_archive_ref is not None:
            # Approval already published the canonical tale plan in an
            # operational checkout. Do not resolve or trust that checkout path
            # here; hand off by durable logical reference instead.
            sdd_plan_meta = host_archive_ref
        elif published_plan_path is not None:
            # Approval already published the canonical tale plan. Consume that
            # path instead of writing and committing a second copy.
            sdd_plan_path = published_plan_path
            sdd_plan_meta = str(sdd_plan_path)
        else:
            plan_tier = plan_tier_for_action(plan_result.action)
            sdd_prompt_path_obj, sdd_plan_path = write_sdd_files(
                sdd_dir,
                sdd_plan_name,
                expanded,
                plan_result.plan_file,
                plan_tier=plan_tier,
                plans_root=sdd_store.kind_root("plans"),
                store=sdd_store,
                prompt_path=sdd_prompt_path_obj,
                yyyymm=archive_month,
            )
            sdd_commit_paths = [sdd_plan_path]
            sdd_plan_meta = str(sdd_plan_path)
        state.sdd_spec_path = (
            str(sdd_prompt_path_obj) if sdd_prompt_path_obj is not None else None
        )
        workflow_meta = {
            "sdd_prompt_path": (
                str(sdd_prompt_path_obj) if sdd_prompt_path_obj is not None else None
            ),
            "sdd_plan_path": sdd_plan_meta,
        }
        if host_archive_ref is not None:
            workflow_meta["plan_archive_ref"] = host_archive_ref
        record_workflow_metadata(state.current_artifacts_dir, workflow_meta)
    except Exception as exc:
        from sase.sdd._repository_transaction import SddRepositoryHealthError
        from sase.sdd._store_types import SddMaterializationError

        if isinstance(exc, PlanArchiveProtocolError):
            raise
        if is_epic and isinstance(
            exc, (SddMaterializationError, SddRepositoryHealthError)
        ):
            store_unusable_error = _store_failure_detail(exc)
            logger.error(
                "Approved epic SDD publication failed: %s", store_unusable_error
            )
        else:
            logger.warning("SDD file generation failed", exc_info=True)

    if is_epic and store_unusable_error is not None:
        outcome = _record_epic_store_failure(
            plan_result, ctx, state, store_unusable_error
        )
        if outcome is not None:
            return _AcceptedPlanPreparation(outcome=outcome)
        # Host-owned: degraded, not failed. Every block between here and the
        # epic return is ``not is_epic``-gated, so the unset ``sdd_store`` /
        # ``sdd_plan_path`` are never dereferenced on the way out.
        store_unusable_error = None

    # Planner prompts are committed by the agents-sidecar archive publisher.
    # Tale plans already published at approval time must not get a second
    # "Add SDD files" commit from this runner.
    should_commit = plan_result.commit_plan if not is_epic else True
    required_sdd_commit_succeeded = True
    try:
        if (
            should_commit
            and sdd_plan_name
            and not is_epic
            and published_plan_path is None
            and host_archive_ref is None
        ):
            if sdd_in_tree:
                required_sdd_commit_succeeded = _commit_sdd_files(
                    ctx.workspace_dir,
                    sdd_plan_name,
                    plan_tier=plan_tier_for_action(plan_result.action),
                )
            elif sdd_store is not None:
                required_sdd_commit_succeeded = bool(
                    commit_sdd_store_files(
                        sdd_store,
                        (
                            f"Add SDD prompt for {sdd_plan_name}"
                            if is_epic
                            else f"Add SDD files for {sdd_plan_name}"
                        ),
                        paths=sdd_commit_paths,
                        push_after_commit=True,
                    )
                )
            else:
                required_sdd_commit_succeeded = False
        elif (
            should_commit
            and not is_epic
            and published_plan_path is None
            and host_archive_ref is None
        ):
            required_sdd_commit_succeeded = False
    except Exception as exc:
        from sase.sdd._repository_transaction import SddRepositoryHealthError
        from sase.sdd._store_types import SddMaterializationError

        if is_epic and isinstance(
            exc, (SddMaterializationError, SddRepositoryHealthError)
        ):
            store_unusable_error = _store_failure_detail(exc)
            required_sdd_commit_succeeded = False
        else:
            raise

    if is_epic and store_unusable_error is not None:
        outcome = _record_epic_store_failure(
            plan_result, ctx, state, store_unusable_error
        )
        if outcome is not None:
            return _AcceptedPlanPreparation(outcome=outcome)
        store_unusable_error = None
    plan_committed = bool(
        not is_epic
        and (
            host_archive_ref is not None
            or (
                sdd_plan_path is not None
                and sdd_plan_path.exists()
                and (
                    published_plan_path is not None
                    or (should_commit and required_sdd_commit_succeeded)
                )
            )
        )
    )
    if not is_epic:
        update_meta_field(state.current_artifacts_dir, "plan_committed", plan_committed)
        if host_archive_ref is not None:
            update_meta_field(
                state.current_artifacts_dir,
                "sdd_plan_path",
                host_archive_ref,
            )
            update_meta_field(
                state.current_artifacts_dir,
                "plan_archive_ref",
                host_archive_ref,
            )

    if not plan_result.run_coder and plan_result.action != "epic":
        return _AcceptedPlanPreparation(outcome="plan_committed")

    if plan_result.action == "epic":
        if not required_sdd_commit_succeeded:
            logger.warning(
                "Approved epic prompt archive entry could not be committed; "
                "the host-owned epic launch continues independently"
            )
        return _AcceptedPlanPreparation(outcome="epic_approved")

    return _AcceptedPlanPreparation(
        successor=build_coder_successor_request(
            plan_result,
            ctx,
            state,
            source_plan_agent_name=source_plan_agent_name,
            host_archive_ref=host_archive_ref,
            plan_committed=plan_committed,
            sdd_plan_path=sdd_plan_path,
            sdd_plan_meta=sdd_plan_meta,
            sdd_dir=sdd_dir,
            sdd_in_tree=sdd_in_tree,
            sdd_sidecar_storage=sdd_sidecar_storage,
        )
    )


def handle_accepted_plan(
    plan_result: Any,
    ctx: AgentExecContext,
    state: LoopState,
    *,
    staged_id: str | None = None,
) -> str | None:
    """Persist SDD files for an accepted plan and spawn its follow-up agent.

    Returns a loop-outcome string to break the loop, or ``None`` to continue.
    """
    prepared = prepare_accepted_plan_successor(plan_result, ctx, state)
    if prepared.outcome is not None:
        return prepared.outcome
    assert prepared.successor is not None
    successor_name = continue_as_successor(
        ctx,
        state,
        prepared.successor,
        create_artifacts=create_followup_artifacts,
        promote=promote_to_workflow,
        store_prompt=_store_followup_prompt_artifact,
        write_model_meta=_write_followup_model_meta,
        staged_id=staged_id,
        staged_kind="plan" if staged_id else None,
    )
    if staged_id is not None and successor_name is None:
        return "completed"
    _write_followup_effort_meta(state, state.current_prompt)

    # A ``/sase_questions`` interruption from this follow-up phase must rebuild
    # from the exact code prompt (with its resolved ``%model`` directive), not
    # the initial planner prompt.
    state.question_base_prompt = state.current_prompt
    state.question_base_authored_request = state.authored_local_request
    return None  # continue loop
