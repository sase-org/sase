"""Pre-wait bootstrap phase for ``run_agent_runner``.

Everything here runs before the runner blocks on dependencies: artifacts
directory resolution, prompt loading, telemetry, macro preprocessing, and
directive extraction. It stops at the point where the runner knows what it is
waiting for, so ``_run_agent_runner_admission`` can own admission control.

The focused steps live in private sibling modules:

- ``_run_agent_runner_bootstrap_meta``: boot-time ``agent_meta.json`` seeding.
- ``_run_agent_runner_bootstrap_bead``: launch bead, force-reuse marker, and
  the pre-wait bead claim.
- ``_run_agent_runner_bootstrap_inheritance``: commit-finalizer baseline and
  strict recovery checks.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sase.axe._run_agent_runner_bootstrap_bead import (
    claim_bead_before_wait,
    force_reuse_bead_association_for_run,
    record_assigned_launch_bead,
)
from sase.axe._run_agent_runner_bootstrap_inheritance import (
    capture_commit_finalizer_baseline,
    enforce_strict_recovery_bootstrap,
)
from sase.axe._run_agent_runner_bootstrap_meta import write_bootstrap_agent_meta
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
from sase.agent.force_reuse_bead import ForceReuseBeadAssociation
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
    write_bootstrap_agent_meta(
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
    inherited_commit_finalizer_baseline = capture_commit_finalizer_baseline(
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
    force_reuse_bead_association = force_reuse_bead_association_for_run(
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
    record_assigned_launch_bead(state, info, agent_meta)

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
        claim_bead_before_wait(
            state,
            info,
            force_reuse_bead_association=force_reuse_bead_association,
        )

    recovery_bootstrap_ack = enforce_strict_recovery_bootstrap(state, info)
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
