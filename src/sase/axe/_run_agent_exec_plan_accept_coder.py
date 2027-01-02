"""Coder follow-up request construction for accepted execution plans."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.axe.agent_meta import (
    live_plan_successor_meta,
    plan_successor_auto_relationships,
)
from sase.axe.commit_expectation_plan import tale_commit_expectation_request
from sase.axe.commit_expectation_stamp import COMMIT_EXPECTATION_REQUEST_FIELD
from sase.axe.queue_weight_stamp import current_turn_record
from sase.axe.run_agent_exec_plan_accept_models import (
    custom_coder_prompt_model,
    plan_followup_base_meta,
    resolve_followup_model,
    resolve_model_alias_provenance,
    resolve_model_meta,
)
from sase.axe.run_agent_exec_plan_artifacts import get_embedded_workflow_refs
from sase.axe.run_agent_exec_plan_sdd import build_saved_plan_ref
from sase.axe.run_agent_successor import FollowupModel, SuccessorRequest
from sase.plan_chain import PLAN_CHAIN_CODER_SUFFIX
from sase.sdd.plan_decision_handoff import EpicDecisionContext

if TYPE_CHECKING:
    from sase.axe.run_agent_exec import AgentExecContext, LoopState


def _wait_name_tuple(value: object) -> tuple[str, ...]:
    """Return *value* when it is a sequence of non-empty strings; otherwise ``()``."""
    if not isinstance(value, (list, tuple)):
        return ()
    names: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            return ()
        names.append(item)
    return tuple(names)


def _audience_for_inherited(inherited: EpicDecisionContext | None) -> str:
    """Return the coder-block audience for an optional epic inheritance."""
    return "epic_phase" if inherited is not None else "tale_coder"


def _reviewer_decisions_block(
    plan_result: Any, followup_plan_file: object, artifacts_dir: object
) -> str:
    """Render the host-written Reviewer decisions block for a coder prompt.

    Reads the stamped durable plan; phase coders additionally inherit their
    epic's accepted sheet. Fails open to ``""`` so a decision failure can
    never block a coder launch.

    The block quotes planner-authored frontmatter text, so it must reach the
    coder literally: it is wrapped in a disabled region so project tags,
    macro refs, directives, and file refs inside an ``ask`` are never
    expanded.
    """
    try:
        from sase.macro._disabled_regions import wrap_disabled_region
        from sase.sdd.plan_decision_handoff import (
            coder_decisions_block,
            epic_decision_context,
        )
    except Exception:
        return ""
    try:
        inherited = epic_decision_context(str(artifacts_dir or ""))
    except Exception:
        inherited = None
    audience = _audience_for_inherited(inherited)
    candidates: list[str] = []
    saved = getattr(plan_result, "saved_plan_path", None)
    if isinstance(saved, str) and saved.strip():
        candidates.append(saved.strip())
    for candidate in (followup_plan_file, getattr(plan_result, "plan_file", None)):
        if candidate is not None and str(candidate).strip():
            candidates.append(str(candidate))
    for candidate in candidates:
        try:
            block = coder_decisions_block(
                candidate, audience=audience, inherited=inherited
            )
        except Exception:
            continue
        if block.strip():
            return f"\n\n{wrap_disabled_region(block)}"
    return ""


def build_coder_successor_request(
    plan_result: Any,
    ctx: AgentExecContext,
    state: LoopState,
    *,
    source_plan_agent_name: str | None,
    host_archive_ref: str | None,
    plan_committed: bool,
    sdd_plan_path: Path | None,
    sdd_plan_meta: str | None,
    sdd_dir: Path,
    sdd_in_tree: bool,
    sdd_sidecar_storage: bool,
) -> SuccessorRequest:
    """Build the coder follow-up for an accepted plan that is already persisted.

    Also points ``SASE_PLAN`` at the plan file the coder must implement.
    """
    # VCS workflow tag prefix for coder follow-up agents
    vcs_prefix = ctx.vcs_tag or ""

    # Reconstruct non-VCS embedded workflow refs (e.g. #propose,
    # #commit) to append after the main prompt so their post-steps
    # run after the follow-up agent.
    embedded_refs = get_embedded_workflow_refs(state.current_artifacts_dir, ctx.vcs_tag)

    followup_plan_file = (
        sdd_plan_path
        if plan_committed and sdd_plan_path and host_archive_ref is None
        else Path(plan_result.plan_file)
    )
    custom_prompt_model = custom_coder_prompt_model(plan_result.coder_prompt)
    if custom_prompt_model is not None:
        custom_model, custom_model_alias = custom_prompt_model
        custom_model_alias_trail, custom_model_alias_origin = (
            resolve_model_alias_provenance(custom_model)
        )
        followup_model = FollowupModel(
            model_prefix="",
            meta=resolve_model_meta(custom_model),
            model_alias=custom_model_alias,
            model_alias_trail=custom_model_alias_trail,
            model_alias_origin=custom_model_alias_origin,
        )
    else:
        # Decide the coder follow-up model: an explicit picker model wins; otherwise
        # route through the handoff tale's size-derived phase-worker alias.
        followup_model = resolve_followup_model(
            plan_result,
            ctx,
            followup_plan_file=followup_plan_file,
        )
    model_prefix = followup_model.model_prefix
    # Seed the coder from the planner's live auto state: an ``A`` toggle made
    # while the planner ran reaches the coder. Under ``inherit_mode`` a
    # ``%auto:tale`` planner's coder keeps ``:tale``.
    seeded_meta = live_plan_successor_meta(state.current_artifacts_dir, ctx.agent_meta)
    followup_base_meta = plan_followup_base_meta(seeded_meta)

    # Point SASE_PLAN at the committed in-repo plan file only when the approval
    # committed that file. No-commit approvals must hand off the archived plan
    # because VCS workflow pre-steps may stash local SDD files.
    if plan_committed and sdd_plan_path and host_archive_ref is None:
        os.environ["SASE_PLAN"] = str(sdd_plan_path)
    else:
        os.environ["SASE_PLAN"] = plan_result.plan_file

    coder_extra = ""
    if plan_result.coder_prompt:
        coder_extra = f"\n\nAdditional instructions:\n{plan_result.coder_prompt}"

    if host_archive_ref is not None:
        coder_plan_ref = host_archive_ref
    elif plan_committed:
        coder_plan_ref = build_saved_plan_ref(
            sdd_plan_path=sdd_plan_path,
            sdd_dir=sdd_dir,
            workspace_dir=ctx.workspace_dir,
            sdd_in_tree=sdd_in_tree,
            sdd_sidecar_storage=sdd_sidecar_storage,
            fallback_plan_file=plan_result.plan_file,
        )
    else:
        coder_plan_ref = plan_result.plan_file

    # The coder starts with a fresh context window; the approved plan file is
    # the hand-off artifact. It does not inherit the planner's chat.
    decisions_block = _reviewer_decisions_block(
        plan_result, followup_plan_file, state.current_artifacts_dir
    )
    successor_prompt = (
        f"{model_prefix}{vcs_prefix}"
        f"@{coder_plan_ref}\n\n"
        "The above plan has been reviewed and approved. "
        f"Implement it now.{decisions_block}{coder_extra}\n{embedded_refs}"
    )
    wait_agents = _wait_name_tuple(getattr(plan_result, "wait_agents", ()))
    wait_beads = _wait_name_tuple(getattr(plan_result, "wait_beads", ()))
    wait_hoods = _wait_name_tuple(getattr(plan_result, "wait_hoods", ()))
    wait_turn_agents = _wait_name_tuple(getattr(plan_result, "wait_turn_agents", ()))
    if wait_agents or wait_beads or wait_hoods:
        from sase.macro.directive_edit import PromptWaitDirective, set_prompt_wait

        successor_prompt = set_prompt_wait(
            successor_prompt,
            PromptWaitDirective(
                agents=wait_agents,
                beads=wait_beads,
                hoods=wait_hoods,
                turn_target_agents=wait_turn_agents,
            ),
        )
    capacity = getattr(plan_result, "capacity", None)
    weight = getattr(plan_result, "weight", None)
    if capacity is not None or weight is not None:
        from sase.core.runner_slots import (
            WORKER_ROLE,
            resolve_turn_queue_weight,
        )
        from sase.core.runner_slots.queue_roles import read_queue_roles
        from sase.macro.directive_edit import set_prompt_queue_capacity

        # The weight the coder gets without a ``%q(w=...)`` of its own, not the
        # planner's: a heavy planner must not raise a light coder's budget.
        planner = current_turn_record(state.current_artifacts_dir, seeded_meta)
        coder_weight = resolve_turn_queue_weight(
            predecessor=planner,
            turn_role=WORKER_ROLE,
            panel_weight=weight,
            project=ctx.project_name,
            queue_roles=read_queue_roles(planner),
        )
        successor_prompt = set_prompt_queue_capacity(
            successor_prompt,
            capacity,
            weight=weight,
            inherited_weight=coder_weight.weight,
        )
    urgency = getattr(plan_result, "urgency", None)
    if urgency is not None:
        from sase.macro.urgency_directive import set_prompt_urgency

        # The panel's level is the reviewer's last word, so it also replaces one in
        # the additional prompt.
        successor_prompt = set_prompt_urgency(successor_prompt, urgency)
    return SuccessorRequest(
        base_meta=followup_base_meta,
        prompt=successor_prompt,
        suffix=PLAN_CHAIN_CODER_SUFFIX,
        relationships={
            "plan_path": plan_result.plan_file,
            "sdd_prompt_path": str(state.sdd_spec_path)
            if state.sdd_spec_path
            else None,
            "sdd_plan_path": sdd_plan_meta,
            "plan_archive_ref": host_archive_ref,
            "plan_committed": plan_committed,
            "patch_name": ctx.cl_name,
            "changespec_name": ctx.cl_name,
            "source_plan_agent_name": source_plan_agent_name,
            # Only the approved tale's ``expect_commit: false`` makes the
            # coder's commit expectation optional (``None`` otherwise).
            COMMIT_EXPECTATION_REQUEST_FIELD: tale_commit_expectation_request(
                followup_plan_file, plan_ref=coder_plan_ref
            ),
            # Persist the live ``auto_approve_*`` keys verbatim: the
            # follow-up allowlist copies only ``approve`` from base_meta.
            **plan_successor_auto_relationships(seeded_meta),
        },
        prompt_artifact_label="Full coder prompt",
        model=followup_model,
    )
