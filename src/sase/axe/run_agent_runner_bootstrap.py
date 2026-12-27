"""Pre-wait bootstrap phase for ``run_agent_runner``.

Everything here runs before the runner blocks on dependencies: artifacts
directory resolution, prompt loading, telemetry, macro preprocessing, and
directive extraction. It stops at the point where the runner knows what it is
waiting for, so ``run_agent_runner`` can own admission control.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from sase.axe.run_agent_phases import AgentInfo, extract_directives_and_write_meta
from sase.axe.run_agent_retry_spawn import RetryHandoff
from sase.axe.run_agent_runner_cli import read_prompt_file
from sase.axe.run_agent_runner_refresh import (
    RUNNER_CODE_REFRESHED_ENV,
    reconcile_prompt_with_live_auto_state,
)
from sase.axe.run_agent_runner_setup import (
    apply_retry_chain_to_meta,
    capture_launch_prompt_context,
    enter_agent_workspace,
    load_retry_handoff_from_env,
    preprocess_prompt_macros,
    print_agent_start_banner,
    setup_artifacts_directory,
    write_agent_meta,
    write_submitted_prompt_artifact,
)
from sase.axe.run_agent_runner_signals import (
    install_workspace_release_sigterm_handler,
)
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.agent.launch_hold import LAUNCH_HOLD_KEY_ENV, arm_bootstrap_hold
from sase.agent.launch_submission import LEGACY_NO_SUBMISSION_STAMP
from sase.bead.claims import (
    BeadClaimMarker,
    claim_bead_for_waiting_agent,
    retain_in_progress_bead_for_replacement,
    retain_in_progress_bead_for_session,
    write_bead_claim_marker,
)
from sase.agent.force_reuse_bead import ForceReuseBeadAssociation
from sase.core.process_identity import process_identity_token
from sase.env_contracts import (
    SASE_LAUNCH_SCRATCH_KEY_ENV,
    SASE_LAUNCH_SUBMITTED_AT_ENV,
)
from sase.telemetry import init_telemetry, register_flush_on_exit


@dataclass(frozen=True)
class RunnerBootstrap:
    """Directive-derived facts the wait and launch phases both consume."""

    info: AgentInfo
    agent_meta: dict[str, Any]
    retry_handoff: RetryHandoff | None
    deferred_workspace: bool
    # Whether this run blocks on other agents/beads/time before launching.
    has_dependency_wait: bool
    # ``has_dependency_wait`` plus the runner-slot queue admissions.
    has_wait: bool
    force_reuse_bead_association: ForceReuseBeadAssociation | None = None
    inherited_commit_finalizer_baseline: bool = False
    # Versioned keep-work recovery bootstrap ack. Set only on strict
    # recovery boots after every required inheritance effect finished; the
    # launch phase must not invoke the provider when this is missing.
    recovery_bootstrap_ack: dict[str, Any] | None = None


def _write_bootstrap_agent_meta(
    artifacts_dir: str,
    *,
    output_path: str,
    refreshed: bool,
) -> None:
    """Seed process metadata without erasing a refreshed run's launch identity."""
    agent_meta: dict[str, Any] = {}
    if refreshed:
        meta_path = os.path.join(artifacts_dir, "agent_meta.json")
        try:
            with open(meta_path, encoding="utf-8") as f:
                existing_meta = json.load(f)
            if isinstance(existing_meta, dict):
                agent_meta.update(existing_meta)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass

    submitted_at = os.environ.get(SASE_LAUNCH_SUBMITTED_AT_ENV)
    if submitted_at is not None and submitted_at != LEGACY_NO_SUBMISSION_STAMP:
        agent_meta["launch_submitted_at"] = submitted_at

    # Strand recovery is submitted as a durable proc. Carry its incident
    # ancestry in the process environment so the successor records it before
    # invoking the provider, including when bootstrap is refreshed.
    from sase.agent.escalation_lineage import (
        ESCALATION_LINEAGE_ENV,
        escalation_lineage_from_mapping,
    )

    lineage_json = os.environ.pop(ESCALATION_LINEAGE_ENV, None)
    if lineage_json:
        try:
            lineage_raw = json.loads(lineage_json)
        except json.JSONDecodeError as exc:
            raise RuntimeError("invalid strand escalation lineage payload") from exc
        lineage = escalation_lineage_from_mapping(lineage_raw)
        if lineage is None or lineage.trigger != "strand":
            raise RuntimeError("invalid strand escalation lineage payload")
        agent_meta["escalation_lineage"] = asdict(lineage)

    # Recorded before anything can fail, so a relaunch of a turn that died
    # while booting still knows its bead.
    from sase.agent.launch_bead import consume_launch_bead_env
    from sase.agent.launch_unit import consume_launch_unit_env
    from sase.agent.runner_start import consume_runner_start_env

    agent_meta.update(consume_launch_bead_env())
    agent_meta.update(consume_launch_unit_env())
    agent_meta.update(consume_runner_start_env())

    pid = os.getpid()
    agent_meta.update(
        {
            "pid": pid,
            "process_identity": process_identity_token(pid),
            "output_path": output_path,
        }
    )
    # Boot code identity for update-skew witnesses. A refresh re-exec is a
    # new process image, so it always records its own fresh identity here,
    # overwriting whatever the pre-refresh pass persisted.
    from sase.axe.runner_lifecycle_phase import boot_code_identity

    code_identity, booted_at, _ = boot_code_identity()
    agent_meta["code_identity"] = code_identity
    agent_meta["booted_at"] = booted_at
    # Durable human-authorship provenance. An explicit launch stamp wins;
    # a refreshed re-exec keeps its existing values; anything else is
    # unknown (legacy launches), never a guess.
    from sase.agent.launch_provenance import (
        PROMPT_ORIGIN_ENV,
        PROMPT_SOURCE_SURFACE_ENV,
        read_launch_provenance,
    )

    origin, surface = read_launch_provenance()
    if PROMPT_ORIGIN_ENV in os.environ:
        agent_meta["prompt_origin"] = origin
    if PROMPT_SOURCE_SURFACE_ENV in os.environ:
        agent_meta["prompt_source_surface"] = surface
    agent_meta.setdefault("prompt_origin", "unknown")
    agent_meta.setdefault("prompt_source_surface", "unknown")
    # Every descendant inherits the launch scratch key however it detaches, so
    # user-kill termination can find processes that left the runner's group.
    scratch_key = os.environ.get(SASE_LAUNCH_SCRATCH_KEY_ENV)
    if scratch_key:
        agent_meta["launch_scratch_key"] = scratch_key
    # Update-skew auto-restart provenance. The healer launches the
    # replacement with SASE_AUTO_RESTART_PROVENANCE in its segment env; the
    # replacement records it here so the identity header can render the
    # "Auto-restarted after sase update …" block. An explicit operator value
    # already on the row wins over the env (never clobber a live row).
    from sase.agent.auto_restart.provenance import (
        PROVENANCE_ENV,
        read_auto_restart_provenance,
    )

    try:
        provenance = read_auto_restart_provenance()
    finally:
        os.environ.pop(PROVENANCE_ENV, None)
    if provenance is not None and "auto_restart" not in agent_meta:
        agent_meta["auto_restart"] = provenance
    from sase.axe.runner_boot_meta import restamp_hijack_capability

    restamp_hijack_capability(agent_meta)
    write_agent_meta(artifacts_dir, agent_meta)


def _record_assigned_launch_bead(
    state: RunnerRunState, info: AgentInfo, agent_meta: dict[str, Any]
) -> None:
    """Record the launch bead of a prompt that names one with ``%id(bead=…)``.

    ``sase bead work`` passes the launch bead itself. Anything else that binds
    its agent to a bead was launched for that bead just the same.
    """
    from sase.agent.launch_bead import (
        LAUNCH_BEAD_ID_FIELD,
        assigned_launch_bead_fields,
    )
    from sase.core.agent_meta_update import update_agent_meta_locked

    if info.bead_id is None or agent_meta.get(LAUNCH_BEAD_ID_FIELD):
        return
    fields = assigned_launch_bead_fields(
        info.bead_id,
        state.project_name,
        deliberate=agent_meta.get("prompt_origin") == "typed",
    )
    agent_meta.update(fields)
    update_agent_meta_locked(state.artifacts_dir, lambda live: live.update(fields))


def _capture_commit_finalizer_baseline(
    artifacts_dir: str,
    *,
    workspace_dir: str | None = None,
    workspace_num: int | None = None,
    project_name: str | None = None,
    strict_recovery: bool = False,
) -> bool:
    """Snapshot pre-existing repository checkouts before this agent's first turn.

    An agent-session-attach continuation inherits its parent's baseline instead of
    capturing a fresh one: it runs in the same lane/workspace as its parent,
    so the parent's still-uncommitted work is this run's own responsibility
    to commit, not foreign dirt to exclude (plan
    ``202608/lane_baseline_inheritance.md``).

    Returns ``True`` when the parent's baseline was inherited.

    Deferred imports avoid a module-load cycle between ``sase.axe`` and
    ``sase.llm_provider``, the same constraint ``_invoke.py`` works around
    with its own lazy ``run_agent_helpers`` imports.
    """
    from sase.agent.hijack.recovery_successor import (
        RECOVERY_STRICT_ENV,
        RecoveryInheritanceError,
    )
    from sase.llm_provider.commit_finalizer_baseline import capture_dirty_baseline
    from sase.llm_provider.commit_finalizer_config import (
        resolve_finalizer_project_dir,
    )

    from sase.agent.agent_session_attach import (
        AgentSessionAttachError,
        load_agent_session_attach_plan_from_env,
    )

    strict = strict_recovery or os.environ.get(RECOVERY_STRICT_ENV) == "1"
    try:
        plan = load_agent_session_attach_plan_from_env()
    except AgentSessionAttachError as exc:
        if strict:
            raise RecoveryInheritanceError(
                "recovery requires the predecessor attach plan for baseline "
                f"inheritance: {exc}"
            ) from exc
        plan = None
    if plan is None and strict:
        raise RecoveryInheritanceError(
            "recovery requires the predecessor attach plan for baseline "
            "inheritance: no attach plan in the child environment"
        )
    if plan is not None:
        from sase.llm_provider.commit_finalizer_inheritance import (
            commit_inheritance_source,
            inherit_commit_finalizer_responsibility,
        )

        predecessor_dir, predecessor_name = commit_inheritance_source(plan)
        source_diagnostic = None
        if (plan.predecessor_name or plan.predecessor_artifacts_dir) and (
            predecessor_dir != plan.predecessor_artifacts_dir
        ):
            source_diagnostic = (
                f"Predecessor {plan.predecessor_name or 'unknown'} artifacts "
                f"({plan.predecessor_artifacts_dir or 'missing parent_timestamp'}) "
                f"are unavailable; inheriting from attach parent {plan.parent_name}."
            )
        if inherit_commit_finalizer_responsibility(
            parent_artifacts_dir=predecessor_dir,
            child_artifacts_dir=artifacts_dir,
            predecessor_name=predecessor_name,
            successor_name=plan.agent_name,
            project_name=project_name or plan.parent_project_name,
            parent_workspace_dir=plan.parent_workspace_dir,
            child_workspace_dir=workspace_dir,
            workspace_num=(
                workspace_num
                if workspace_num is not None
                else plan.parent_workspace_num
            ),
            source_diagnostic=source_diagnostic,
        ):
            if strict:
                _require_clean_recovery_inheritance(artifacts_dir)
            return True
        if strict:
            raise RecoveryInheritanceError(
                "recovery requires the predecessor's commit-finalizer "
                "baseline: inheritance reported failure and a fresh dirty "
                "baseline must not replace it"
            )
    capture_dirty_baseline(resolve_finalizer_project_dir(), artifacts_dir)
    return False


def _require_clean_recovery_inheritance(artifacts_dir: str) -> None:
    """Fail a recovery boot when inheritance left partial-repo diagnostics.

    :func:`inherit_commit_finalizer_responsibility` logs partial
    opened-repository failures as diagnostics while still reporting success;
    for recovery those paths must report failure instead, before any provider
    executes.
    """
    from sase.agent.hijack.recovery_successor import RecoveryInheritanceError
    from sase.llm_provider.commit_finalizer_inheritance import (
        INHERITANCE_DIAGNOSTICS_FILENAME,
    )

    diagnostics_path = os.path.join(artifacts_dir, INHERITANCE_DIAGNOSTICS_FILENAME)
    try:
        with open(diagnostics_path, encoding="utf-8") as f:
            payload = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return
    diagnostics = payload.get("diagnostics") if isinstance(payload, dict) else None
    if diagnostics:
        detail = "; ".join(str(item) for item in diagnostics)
        raise RecoveryInheritanceError(
            "recovery requires all opened-repository obligations: " + detail
        )


def _load_submitted_prompt(state: RunnerRunState) -> None:
    """Read the one-shot prompt file and persist the launch-boundary artifact."""
    from sase.legacy_xprompt_names import SUBMITTED_PROMPT_FILENAME

    refreshed_prompt_fallback: str | None = None
    if RUNNER_CODE_REFRESHED_ENV in os.environ:
        refreshed_prompt_fallback = os.path.join(
            state.artifacts_dir,
            SUBMITTED_PROMPT_FILENAME,
        )
    state.prompt = read_prompt_file(
        state.prompt_file,
        refreshed_fallback_file=refreshed_prompt_fallback,
    )
    if RUNNER_CODE_REFRESHED_ENV in os.environ:
        # A code refresh re-exec replays the prompt file verbatim so that no
        # ``sase.*`` import runs in the torn pre-exec process. Apply the live
        # ``%auto`` reconcile now, in the refreshed process, before directive
        # extraction: an ``A`` toggle made during the wait must survive.
        state.prompt = reconcile_prompt_with_live_auto_state(
            state.prompt, state.artifacts_dir
        )
    state.submitted_prompt = state.prompt
    try:
        write_submitted_prompt_artifact(state.artifacts_dir, state.submitted_prompt)
    except OSError as e:
        print(f"Warning: Failed to write submitted_prompt.md: {e}", file=sys.stderr)
        return
    if RUNNER_CODE_REFRESHED_ENV in os.environ:
        # The rest of the start file is from the first boot and stays valid.
        from sase.agent.runner_start import update_runner_start_prompt

        update_runner_start_prompt(state.artifacts_dir, state.submitted_prompt)


def _wait_flags(info: AgentInfo) -> tuple[bool, bool]:
    """Return ``(has_dependency_wait, has_wait)`` for extracted directives."""
    has_dependency_wait = (
        bool(info.wait_names)
        or bool(info.wait_identity_deps)
        or bool(info.wait_fork_sources)
        or bool(info.wait_beads)
        or bool(info.wait_hoods)
        or info.wait_duration is not None
        or info.wait_until is not None
    )
    has_wait = (
        has_dependency_wait
        or info.wait_runners is not None
        or info.queue_capacity_multiplier is not None
        or info.wait_priority is not None
        or info.queue_weight_explicit
    )
    return has_dependency_wait, has_wait


def _force_reuse_bead_association_for_run(
    *,
    agent_name: str | None,
    bead_id: str | None,
) -> ForceReuseBeadAssociation | None:
    """Consume the one-shot replacement marker if it matches this run."""
    from sase.agent.force_reuse_bead import consume_force_reuse_bead_association
    from sase.bead.force_reuse import same_current_owner_agent_name

    association = consume_force_reuse_bead_association(os.environ)
    if association is None or agent_name is None or bead_id is None:
        return None
    if association.bead_id != bead_id:
        return None
    if not same_current_owner_agent_name(association.owner_name, agent_name):
        return None
    return association


def _claim_bead_before_wait(
    state: RunnerRunState,
    info: AgentInfo,
    *,
    force_reuse_bead_association: ForceReuseBeadAssociation | None,
) -> None:
    """Hold this run's bead across the wait so a peer cannot take it."""
    if info.bead_id is None or state.agent_name is None or not state.project_name:
        return
    if (
        force_reuse_bead_association is not None
        and retain_in_progress_bead_for_replacement(
            project_name=state.project_name,
            bead_id=info.bead_id,
            agent_name=state.agent_name,
            prior_owner=force_reuse_bead_association.owner_name,
        )
    ):
        return
    from sase.plan_chain import agent_session_value

    raw_session_owner = agent_session_value(info.meta)
    session_owner = (
        raw_session_owner.strip()
        if isinstance(raw_session_owner, str) and raw_session_owner.strip()
        else None
    )
    if session_owner and retain_in_progress_bead_for_session(
        project_name=state.project_name,
        bead_id=info.bead_id,
        agent_name=state.agent_name,
        session_owner=session_owner,
    ):
        return
    claim_agent_name = session_owner or state.agent_name
    if not claim_bead_for_waiting_agent(
        project_name=state.project_name,
        bead_id=info.bead_id,
        agent_name=claim_agent_name,
    ):
        return
    state.held_bead_claim = BeadClaimMarker(
        bead_id=info.bead_id,
        agent_name=claim_agent_name,
        project_name=state.project_name,
    )
    write_bead_claim_marker(
        state.artifacts_dir,
        project_name=state.project_name,
        bead_id=info.bead_id,
        agent_name=claim_agent_name,
    )


def bootstrap_agent_run(state: RunnerRunState) -> RunnerBootstrap:
    """Resolve artifacts, prompt, and directives before any dependency wait."""
    launch_hold_key = os.environ.pop(LAUNCH_HOLD_KEY_ENV, None)

    install_workspace_release_sigterm_handler(
        project_file=state.project_file,
        workspace_num=state.workspace_num,
        workspace_dir=state.workspace_dir,
        workflow_name=state.workflow_name,
        cl_name=state.cl_name,
        is_home_mode=state.is_home_mode,
        artifacts_dir_getter=lambda: state.signal_fallback_artifacts_dir,
    )

    project_name, artifacts_timestamp, artifacts_dir = setup_artifacts_directory(
        timestamp=state.timestamp,
        project_file=state.project_file,
        cl_name=state.cl_name,
        is_home_mode=state.is_home_mode,
        launch_submitted_at=state.launch_submitted_at,
    )
    state.project_name = project_name
    state.artifacts_timestamp = artifacts_timestamp
    state.rebind_artifacts_dir(os.path.abspath(artifacts_dir))
    artifacts_dir = state.artifacts_dir

    # Persist the raw output location before any prompt processing or
    # dependency wait. A refreshed pass reuses the artifact directory, so retain
    # its durable launch metadata until directive extraction can carry it into
    # the rebuilt record.
    _write_bootstrap_agent_meta(
        artifacts_dir,
        output_path=state.output_path,
        refreshed=RUNNER_CODE_REFRESHED_ENV in os.environ,
    )
    from sase.axe.agent_meta import read_live_agent_meta

    persisted_meta = read_live_agent_meta(artifacts_dir)
    submitted_at = persisted_meta.get("launch_submitted_at")
    state.launch_submitted_at = submitted_at if isinstance(submitted_at, str) else None

    _load_submitted_prompt(state)

    deferred_workspace = bool(os.environ.get("SASE_AGENT_DEFERRED_WORKSPACE"))
    state.workspace_dir = os.path.abspath(state.workspace_dir)
    from sase.axe.run_agent_retry_spawn import ENV_RETRY_HANDOFF
    from sase.agent.multi_prompt_macros import (
        read_local_macros_path,
        set_local_macros_path,
    )

    retry_handoff_path = os.environ.get(ENV_RETRY_HANDOFF)
    if retry_handoff_path and not os.path.isabs(retry_handoff_path):
        os.environ[ENV_RETRY_HANDOFF] = os.path.abspath(retry_handoff_path)

    local_macros_path = read_local_macros_path(os.environ)
    if local_macros_path and not os.path.isabs(local_macros_path):
        # Directive extraction has always read this file after workspace
        # entry. Preserve that target while making it independent of cwd.
        set_local_macros_path(
            os.environ,
            os.path.abspath(os.path.join(state.workspace_dir, local_macros_path)),
        )

    init_telemetry()
    register_flush_on_exit(
        job="agent_runner", workflow=state.workflow_name, instance=state.timestamp
    )

    if RUNNER_CODE_REFRESHED_ENV not in os.environ:
        print_agent_start_banner(
            cl_name=state.cl_name,
            workspace_dir=state.workspace_dir,
            workflow_name=state.workflow_name,
            prompt=state.prompt,
        )

    # An assigned workspace is already known, so source-authored command
    # substitutions can run there. Snapshot the macro sources first because
    # catalog discovery has historically used the launcher's cwd. Deferred
    # launches keep expanding before entering their provisional workspace.
    launch_context = None
    if not deferred_workspace:
        launch_context = capture_launch_prompt_context(state.prompt)
        enter_agent_workspace(state.workspace_dir, state.workspace_num)

    # The preprocessed VCS tag is superseded by agent-ref resolution in the
    # launch phase, so only the rewritten prompts are carried forward.
    state.prompt, _, raw_resolved_prompt = preprocess_prompt_macros(
        state.prompt, state.artifacts_dir, launch_context=launch_context
    )
    retry_handoff = load_retry_handoff_from_env()

    if deferred_workspace:
        enter_agent_workspace(state.workspace_dir, state.workspace_num)
    inherited_commit_finalizer_baseline = _capture_commit_finalizer_baseline(
        state.artifacts_dir,
        workspace_dir=state.workspace_dir,
        workspace_num=state.workspace_num,
        project_name=state.project_name,
    )

    info = extract_directives_and_write_meta(
        state.prompt,
        state.workspace_dir,
        state.artifacts_dir,
        cl_name=state.cl_name,
        workspace_num=state.workspace_num,
        output_path=state.output_path,
        raw_resolved_prompt=raw_resolved_prompt,
    )
    state.agent_name = info.name
    state.agent_model = info.model
    state.agent_llm_provider = info.llm_provider
    state.agent_vcs_provider = info.vcs_provider
    state.agent_hidden = info.hidden
    arm_bootstrap_hold(state, info, retry_handoff, launch_hold_key)
    force_reuse_bead_association = _force_reuse_bead_association_for_run(
        agent_name=state.agent_name,
        bead_id=info.bead_id,
    )

    agent_meta = apply_retry_chain_to_meta(
        retry_handoff=retry_handoff,
        agent_meta={**info.meta, "output_path": state.output_path},
        artifacts_dir=state.artifacts_dir,
    )
    if state.launch_submitted_at is not None:
        agent_meta["launch_submitted_at"] = state.launch_submitted_at
        write_agent_meta(state.artifacts_dir, agent_meta)
    _record_assigned_launch_bead(state, info, agent_meta)

    # Publish the booting boundary only after the original prompt, expanded
    # raw prompt, and concrete launch model are durable. Hijack Continue can
    # then relaunch a turn stopped before its first provider call.
    from sase.axe.runner_lifecycle_phase import mark_lifecycle_phase

    mark_lifecycle_phase(artifacts_dir, "booting")

    has_dependency_wait, has_wait = _wait_flags(info)
    # Launch preflight is conservative: a deferred launch can still reach this
    # point with no extracted wait metadata after preprocessing or compatibility
    # normalization drops a no-op wait. That is a legitimate state, not a bug:
    # the run below skips dependency waiting, proceeds through runner-slot
    # admission, and the launch phase's `_prepare_workspace_and_repos()` claims
    # a real workspace before `launch_agent_run()` ever executes the model. Do
    # not resurrect the old fatal assertion here.
    if has_wait:
        _claim_bead_before_wait(
            state,
            info,
            force_reuse_bead_association=force_reuse_bead_association,
        )

    recovery_bootstrap_ack = _enforce_strict_recovery_bootstrap(state, info)
    if RUNNER_CODE_REFRESHED_ENV not in os.environ:
        _complete_start_file(state, info, persisted_meta)

    return RunnerBootstrap(
        info=info,
        agent_meta=agent_meta,
        retry_handoff=retry_handoff,
        deferred_workspace=deferred_workspace,
        has_dependency_wait=has_dependency_wait,
        has_wait=has_wait,
        force_reuse_bead_association=force_reuse_bead_association,
        inherited_commit_finalizer_baseline=(
            inherited_commit_finalizer_baseline is True
        ),
        recovery_bootstrap_ack=recovery_bootstrap_ack,
    )


def _complete_start_file(
    state: RunnerRunState, info: AgentInfo, boot_meta: Mapping[str, Any]
) -> None:
    """Make this run repeatable now that its one-shot inputs are used up.

    This comes last: until everything the boot took from the environment is on
    disk, a second boot would miss some of it.
    """
    from sase.agent.runner_start import RUNNER_START_ID_FIELD, complete_runner_start

    complete_runner_start(
        state.artifacts_dir,
        start_id=boot_meta.get(RUNNER_START_ID_FIELD),
        arguments={
            "cl_name": state.cl_name,
            "project_file": state.project_file,
            "output_path": state.output_path,
            "workspace_num": state.workspace_num,
            "workflow_name": state.workflow_name,
            "timestamp": state.timestamp,
            "update_target": state.update_target,
            "is_home_mode": state.is_home_mode,
        },
        prompt=state.submitted_prompt,
        local_macros=info.local_macros,
    )


def _enforce_strict_recovery_bootstrap(
    state: RunnerRunState, info: AgentInfo
) -> dict[str, Any] | None:
    """Prove required inheritance before provider execution on recovery boots.

    On strict recovery boots (``SASE_HIJACK_RECOVERY_STRICT=1``) this
    collects the child-side observation -- bound goal, bead claim, live
    permission record, baseline fingerprints, opened-repository inventory,
    and effective model -- and validates it against the reservation
    descriptor the executor bound before dispatch. The versioned ack is
    persisted only after every required bootstrap effect finished. Any
    failure raises a coded :class:`RecoveryInheritanceError` subclass so the
    runner records a typed stop and never invokes the provider. Non-recovery boots return
    ``None`` without touching the provider path.
    """
    from sase.agent.hijack.recovery_successor import RECOVERY_STRICT_ENV

    if os.environ.get(RECOVERY_STRICT_ENV) != "1":
        return None
    from sase.agent import agent_session_attach
    from sase.agent.hijack.recovery_successor import (
        RECOVERY_DESCRIPTOR_ENV,
        collect_bootstrap_observation,
        decode_recovery_descriptor,
        enforce_recovery_bootstrap,
    )

    descriptor = decode_recovery_descriptor(os.environ.get(RECOVERY_DESCRIPTOR_ENV))
    try:
        attach_plan = agent_session_attach.load_agent_session_attach_plan_from_env()
    except Exception:
        attach_plan = None
    from sase.llm_provider.commit_finalizer_inheritance import commit_inheritance_source

    parent_artifacts_dir = (
        commit_inheritance_source(attach_plan)[0] if attach_plan is not None else None
    )
    meta = info.meta if isinstance(info.meta, dict) else {}
    raw_effort = meta.get("reasoning_effort")
    if isinstance(raw_effort, str) and raw_effort.strip():
        from sase.llm_provider.registry import honoured_reasoning_effort

        raw_effort = honoured_reasoning_effort(
            info.llm_provider,
            raw_effort,
            model=info.model,
        )
    else:
        raw_effort = None
    observation = collect_bootstrap_observation(
        child_artifacts_dir=state.artifacts_dir,
        parent_artifacts_dir=parent_artifacts_dir,
        successor_name=state.agent_name,
        process_token=process_identity_token(os.getpid()),
        project=state.project_name,
        workspace_num=state.workspace_num,
        workspace_dir=state.workspace_dir,
        provider=info.llm_provider,
        model=info.model,
        effort=raw_effort,
    )
    return enforce_recovery_bootstrap(
        child_artifacts_dir=state.artifacts_dir,
        descriptor=descriptor,
        observation=observation,
    )
