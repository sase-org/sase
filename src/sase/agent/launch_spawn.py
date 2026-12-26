"""Low-level detached subprocess spawning for agents."""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import replace
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.agent.hijack.spawn_guard import SpawnLatchGuard

from sase.agent.launch_types import AgentLaunchResult
from sase.detach_scope import detach_scope
from sase.core.paths import sase_projects_dir
from sase.env_contracts import (
    SASE_HOST_PATH_SNAPSHOT_ENV,
    SASE_LAUNCH_SCRATCH_KEY_ENV,
)

log = logging.getLogger(__name__)


def _remove_inherited_sase_codex_home(env: dict[str, str]) -> None:
    """Drop CODEX_HOME when it points at a SASE-managed temporary Codex home."""
    codex_home = env.get("CODEX_HOME")
    if not codex_home:
        return

    from sase.llm_provider.codex import is_sase_managed_codex_home

    if is_sase_managed_codex_home(codex_home):
        env.pop("CODEX_HOME", None)


def _remove_inherited_workspace_preallocation_env(env: dict[str, str]) -> None:
    """Drop stale workspace preallocation env inherited from a parent launch."""
    suffixes = ("_PRE_ALLOCATED", "_WORKSPACE_NUM", "_WORKSPACE_DIR")
    for key in list(env):
        if key.startswith("SASE_") and key.endswith(suffixes):
            env.pop(key, None)


def _remove_inherited_agent_identity_env(env: dict[str, str]) -> None:
    """Drop all stale per-agent context unless this launch supplies it.

    This includes deferred-workspace controls and cross-agent variable context;
    every legitimate ``SASE_AGENT_*`` value is restored from ``env_delta``
    after the ambient environment has been scrubbed.
    """
    from sase.agent.env_hygiene import scrub_agent_identity_env

    scrub_agent_identity_env(env)


def _remove_inherited_chop_context_env(env: dict[str, str]) -> None:
    """Drop ambient chop context unless this is an explicitly linked launch."""
    from sase.agent.env_hygiene import scrub_chop_context_env

    scrub_chop_context_env(env)


def _remove_inherited_proc_operation_env(env: dict[str, str]) -> None:
    """Drop proc-owner sidecars unless this spawn is the proc command itself."""
    from sase.agent.env_hygiene import scrub_proc_operation_env

    scrub_proc_operation_env(env)


def _remove_inherited_executor_ownership_env(env: dict[str, str]) -> None:
    """Drop ancestor executor ownership: an agent is a new ownership root."""
    from sase.agent.env_hygiene import scrub_executor_ownership_env

    scrub_executor_ownership_env(env)


def _remove_inherited_multi_agent_prompt_env(env: dict[str, str]) -> None:
    """Drop stale multi-agent prompt file context inherited from a parent agent."""
    from sase.history.multi_agent_prompt import MULTI_AGENT_PROMPT_FILE_ENV

    env.pop(MULTI_AGENT_PROMPT_FILE_ENV, None)


def _remove_inherited_swarm_macros_env(env: dict[str, str]) -> None:
    """Drop stale swarm provenance inherited from a parent agent."""
    from sase.macro.used_macros import pop_launch_swarm_env

    pop_launch_swarm_env(env)


def _remove_inherited_sase_plan_env(env: dict[str, str]) -> None:
    """Drop ambient plan attribution unless this launch supplies it explicitly."""
    env.pop("SASE_PLAN", None)


def _remove_inherited_launch_submission_env(env: dict[str, str]) -> None:
    """Drop a parent's stamp unless this spawn carries its own request stamp."""
    from sase.env_contracts import SASE_LAUNCH_SUBMITTED_AT_ENV

    env.pop(SASE_LAUNCH_SUBMITTED_AT_ENV, None)


def _remove_inherited_model_alias_overrides(
    env: dict[str, str],
    extra_env: dict[str, str] | None,
) -> None:
    """Keep agent-session overrides off unrelated nested subprocess launches."""
    from sase.llm_provider.launch_alias_overrides import (
        SASE_MODEL_ALIAS_OVERRIDES_ENV,
    )

    if not extra_env or SASE_MODEL_ALIAS_OVERRIDES_ENV not in extra_env:
        env.pop(SASE_MODEL_ALIAS_OVERRIDES_ENV, None)


def _remove_inherited_linked_repo_env(env: dict[str, str]) -> None:
    """Drop stale linked-repo mappings inherited from parent agents."""
    from sase.linked_repos import scrub_linked_repo_env

    scrub_linked_repo_env(env)


def _restore_host_path_env(env: dict[str, str]) -> None:
    """Put the runner's PATH ahead of any entries added by its shell."""
    host_path = env.get(SASE_HOST_PATH_SNAPSHOT_ENV)
    if not host_path:
        return

    merged: list[str] = []
    seen: set[str] = set()
    for entry in (*host_path.split(os.pathsep), *env.get("PATH", "").split(os.pathsep)):
        if entry and entry not in seen:
            seen.add(entry)
            merged.append(entry)
    env["PATH"] = os.pathsep.join(merged)


def _overwrite_project_dir_env(env: dict[str, str], workspace_dir: str) -> None:
    """Bind project-dir env vars to the spawned child's actual workspace.

    The parent's ``os.environ`` may carry stale values from
    ``apply_chdir_output()`` workflow mutations; without this rewrite they
    would shadow the child's true workspace when ``_resolve_codex_project_dir``
    consults env before cwd.
    """
    if workspace_dir:
        env["SASE_ACTIVE_PROJECT_DIR"] = workspace_dir
    env.pop("CODEX_PROJECT_DIR", None)


def _cargo_build_dir_for_target(target_dir: str) -> str:
    """Return the isolated intermediates directory for a Cargo target dir."""
    return os.path.join(target_dir, "build")


def _apply_launch_cargo_env(
    env: dict[str, str],
    *,
    extra_env: dict[str, str] | None,
) -> None:
    """Keep ``CARGO_BUILD_BUILD_DIR`` aligned with the effective target.

    An independently supplied build-dir, including an empty value, is left
    alone so Cargo's own override semantics remain in effect.
    """
    extra = extra_env or {}
    if "CARGO_BUILD_BUILD_DIR" in extra:
        return
    target_dir = env.get("CARGO_TARGET_DIR")
    if target_dir:
        env["CARGO_BUILD_BUILD_DIR"] = _cargo_build_dir_for_target(target_dir)


def _managed_agent_scratch_env(
    *,
    safe_name: str,
    workspace_num: int,
    timestamp: str,
) -> dict[str, str]:
    """Return per-launch scratch env rooted in the managed temp tree."""
    from sase.config import get_managed_tmp_agent_cargo_incremental
    from sase.core.paths import get_sase_managed_tmpdir

    label_parts = (safe_name or "agent", f"ws{workspace_num}", timestamp or "launch")
    scratch_key = "-".join(
        "".join(
            character if character.isalnum() or character in "-_" else "_"
            for character in part
        )
        for part in label_parts
        if part
    )
    tmpdir = get_sase_managed_tmpdir("agent-tmp", scratch_key)
    cargo_target_dir = get_sase_managed_tmpdir("cargo-targets", scratch_key)
    try:
        incremental = get_managed_tmp_agent_cargo_incremental()
    except Exception:  # noqa: BLE001 - launch env must fail open to no-incremental.
        incremental = False
    return {
        SASE_LAUNCH_SCRATCH_KEY_ENV: scratch_key,
        "TMPDIR": tmpdir,
        "TMP": tmpdir,
        "TEMP": tmpdir,
        "CARGO_TARGET_DIR": cargo_target_dir,
        "CARGO_BUILD_BUILD_DIR": _cargo_build_dir_for_target(cargo_target_dir),
        "CARGO_INCREMENTAL": "1" if incremental else "0",
        "CARGO_PROFILE_DEV_DEBUG": "line-tables-only",
        "CARGO_PROFILE_TEST_DEBUG": "line-tables-only",
    }


@lru_cache(maxsize=1)
def _get_runner_script() -> str:
    import importlib.util

    _spec = importlib.util.find_spec("sase.axe.run_agent_runner")
    assert _spec is not None and _spec.origin is not None
    return os.path.abspath(_spec.origin)


def _preallocated_workspace_env(
    vcs_ref: tuple[str, str] | None,
    *,
    workspace_num: int,
    workspace_dir: str,
) -> dict[str, str]:
    if vcs_ref is None:
        return {}

    from sase.workspace_provider import get_pre_allocated_env_prefix

    prefix = get_pre_allocated_env_prefix(vcs_ref[0])
    if not prefix:
        return {}
    return {
        f"{prefix}_PRE_ALLOCATED": "1",
        f"{prefix}_WORKSPACE_NUM": str(workspace_num),
        f"{prefix}_WORKSPACE_DIR": workspace_dir,
    }


def spawn_agent_subprocess(
    *,
    cl_name: str,
    project_file: str,
    workspace_dir: str,
    workspace_num: int,
    workflow_name: str,
    prompt: str,
    timestamp: str,
    update_target: str = "",
    project_name: str = "",
    history_sort_key: str = "",
    is_home_mode: bool = False,
    vcs_ref: tuple[str, str] | None = None,
    deferred_workspace: bool = False,
    local_macros_file: str | None = None,
    extra_env: dict[str, str] | None = None,
    retry_transfer_from_pid: int | None = None,
    latch_guard: SpawnLatchGuard | None = None,
) -> AgentLaunchResult:
    """Spawn a detached background agent process.

    This is the low-level entry point: all parameters must already be
    resolved by the caller.  The TUI uses this directly.

    When ``retry_transfer_from_pid`` is set, the function transfers an
    existing workspace claim (held by the given PID) atomically to the new
    child instead of attempting a fresh ``claim_workspace`` -- used by the
    spawn-on-retry flow so the workspace slot stays continuously held.

    When ``latch_guard`` names a predecessor target and artifact directory,
    a pre-spawn latch check runs before process creation and a serialized
    post-spawn check runs inside the claim callback with the target-index
    lock held before ``patch_lock``. Ordinary launches with no predecessor
    identity are unchanged.

    Raises:
        RuntimeError: If workspace claiming/transfer fails (process is
            terminated before the error is raised).
        HijackLatchedError: If a hijack latch owns the predecessor. The
            child is not created on the pre-check, and is terminated if the
            claim callback refuses.
        BeadCanceledError: If a person canceled the bead this agent would
            work for. The child is not created.
    """
    # A call that bypasses the higher-level/admission funnels is itself the
    # launch ingress. Funnel callers already carry the earlier request stamp.
    from sase.agent.launch_submission import capture_launch_submitted_at
    from sase.env_contracts import SASE_LAUNCH_SUBMITTED_AT_ENV

    extra_env = dict(extra_env or {})
    if SASE_LAUNCH_SUBMITTED_AT_ENV not in extra_env:
        extra_env[SASE_LAUNCH_SUBMITTED_AT_ENV] = capture_launch_submitted_at()

    # Provenance default: classifying funnels stamp explicit provenance
    # into extra_env; every other spawn records generated (fail closed).
    from sase.agent.launch_provenance import fill_launch_provenance_default

    extra_env = fill_launch_provenance_default(extra_env)

    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.artifacts import (
        convert_timestamp_to_artifacts_format,
        launch_artifacts_dir,
    )
    from sase.axe.chop_agents import (
        extract_chop_launch_env,
        record_chop_agent_launch_from_env,
    )
    from sase.core.agent_launch_facade import (
        prepare_agent_launch,
        safe_launch_name,
        spawn_prepared_agent_process,
    )
    from sase.core.agent_launch_wire import (
        AGENT_LAUNCH_WIRE_SCHEMA_VERSION,
        AgentLaunchRequestWire,
    )
    from sase.core.paths import get_sase_managed_tmpdir, sharded_path
    from sase.running_field import (
        WorkspaceClaimError,
        claim_workspace,
        transfer_workspace_claim,
    )

    timer = LaunchTimingRecorder(
        "agent_launch_spawn",
        {
            "project_name": project_name,
            "cl_name": cl_name,
            "workspace_num": workspace_num,
            "home_mode": is_home_mode,
            "deferred_workspace": deferred_workspace,
        },
        durable=True,
    )

    # Resolve runner script path without importing the module (its top-level
    # code calls signal.signal() which fails from non-main threads).
    with timer.stage("runner_script_resolution"):
        runner_script = _get_runner_script()

    # Compute the output shard root in Python because sharding is still a
    # host-side policy. Rust owns the deterministic filename/path assembly.
    with timer.stage("output_path_derive"):
        output_filename = f"{safe_launch_name(cl_name)}_ace-run-{timestamp}.txt"
        output_path_hint = sharded_path("workflows", output_filename)
        output_root = os.path.dirname(output_path_hint)

    with timer.stage("linked_repo_resolution"):
        from sase.linked_repos import (
            LinkedRepoResolution,
            resolve_linked_repos_for_project,
        )

        linked_resolution = (
            LinkedRepoResolution(())
            if deferred_workspace
            else resolve_linked_repos_for_project(
                project_file=project_file,
                workspace_dir=workspace_dir,
                workspace_num=workspace_num,
                materialize=False,
            )
        )

    request = AgentLaunchRequestWire(
        schema_version=AGENT_LAUNCH_WIRE_SCHEMA_VERSION,
        cl_name=cl_name,
        project_file=project_file,
        workspace_dir=workspace_dir,
        workspace_num=workspace_num,
        workflow_name=workflow_name,
        prompt=prompt,
        timestamp=timestamp,
        update_target=update_target,
        project_name=project_name,
        history_sort_key=history_sort_key,
        is_home_mode=is_home_mode,
        vcs_workflow_type=None if vcs_ref is None else vcs_ref[0],
        vcs_ref=None if vcs_ref is None else vcs_ref[1],
        deferred_workspace=deferred_workspace,
        local_macros_file=local_macros_file,
        extra_env=extra_env or {},
        retry_transfer_from_pid=retry_transfer_from_pid,
    )

    with timer.stage("launch_prepare", prompt_len=len(prompt)):
        prepared = prepare_agent_launch(
            request,
            python_executable=sys.executable,
            runner_script=runner_script,
            sase_tmpdir=get_sase_managed_tmpdir("launch-prompts"),
            output_root=output_root,
            preallocated_env=_preallocated_workspace_env(
                vcs_ref,
                workspace_num=workspace_num,
                workspace_dir=workspace_dir,
            ),
        )
    with timer.stage("detach_scope"):
        # Imported lazily to keep the TUI startup closure lean.
        from sase.agent.scope_sweep import AGENT_SCOPE_UNIT_PREFIX

        scoped_launch = detach_scope(
            prepared.argv,
            description="SASE agent runner",
            unit_prefix=AGENT_SCOPE_UNIT_PREFIX,
        )
        if scoped_launch.argv != prepared.argv:
            prepared = replace(prepared, argv=scoped_launch.argv)

    # Linkage is intentionally scoped to runner-owned launches and continuation
    # respawns.  Never infer linkage from the fully merged child environment:
    # that would let ambient chop state poison unrelated nested launches.
    explicit_chop_launch_env = (
        extract_chop_launch_env(extra_env) if extra_env is not None else None
    )
    continuation_chop_launch_env = (
        extract_chop_launch_env() if retry_transfer_from_pid is not None else None
    )
    chop_launch_env = explicit_chop_launch_env or continuation_chop_launch_env

    # Build subprocess environment (copy to avoid mutating os.environ)
    with timer.stage("env_shape"):
        subprocess_env = dict(os.environ)
        _remove_inherited_sase_codex_home(subprocess_env)
        _remove_inherited_workspace_preallocation_env(subprocess_env)
        _remove_inherited_agent_identity_env(subprocess_env)
        _remove_inherited_chop_context_env(subprocess_env)
        _remove_inherited_proc_operation_env(subprocess_env)
        _remove_inherited_executor_ownership_env(subprocess_env)
        _remove_inherited_multi_agent_prompt_env(subprocess_env)
        _remove_inherited_swarm_macros_env(subprocess_env)
        _remove_inherited_sase_plan_env(subprocess_env)
        _remove_inherited_launch_submission_env(subprocess_env)
        _remove_inherited_model_alias_overrides(subprocess_env, extra_env)
        _remove_inherited_linked_repo_env(subprocess_env)
        _restore_host_path_env(subprocess_env)
        managed_scratch_env = _managed_agent_scratch_env(
            safe_name=prepared.safe_name,
            workspace_num=workspace_num,
            timestamp=timestamp,
        )
        subprocess_env.update(managed_scratch_env)
        subprocess_env.update(prepared.env_delta)
        if chop_launch_env is not None:
            # Continuations do not repeat the original proposal's extra_env, so
            # explicitly restore only the four durable linkage variables.
            subprocess_env.update(chop_launch_env)
        from sase.linked_repos import apply_linked_repo_env

        apply_linked_repo_env(subprocess_env, linked_resolution)
        _overwrite_project_dir_env(subprocess_env, workspace_dir)
        if extra_env:
            # Re-apply so a deliberately empty override (Cargo's env semantics)
            # is not lost if the launch wire omitted blank values.
            subprocess_env.update(extra_env)
        _apply_launch_cargo_env(subprocess_env, extra_env=extra_env)
        subprocess_env[SASE_LAUNCH_SCRATCH_KEY_ENV] = managed_scratch_env[
            SASE_LAUNCH_SCRATCH_KEY_ENV
        ]
        from sase.sdd.env import set_sdd_dir_env

        set_sdd_dir_env(
            subprocess_env,
            workspace_dir=workspace_dir,
            workspace_num=workspace_num,
        )

    resolved_project_name = project_name or (
        "home" if is_home_mode else os.path.basename(os.path.dirname(project_file))
    )
    planned_agent_name_for_occupant = (extra_env or {}).get(
        "SASE_AGENT_PLANNED_NAME"
    ) or None

    def _record_workspace_occupant(
        *, pid: int, workspace_num: int, artifacts_timestamp: str
    ) -> None:
        # Skip the primary checkout / deferred placeholder (#0, legacy #1):
        # markers and occupant records are only meaningful for managed,
        # claim-backed checkouts (see write_marker's identical exemption).
        if workspace_num <= 1:
            return
        # Best-effort: written at the same funnel that owns the RUNNING-field
        # claim/transfer, so a live occupant record always names the current
        # legitimate holder by the time any destructive prep checks it.
        from sase.workspace_provider.occupant import (
            new_occupant_record,
            write_occupant_record,
        )

        write_occupant_record(
            workspace_dir,
            new_occupant_record(
                pid=pid,
                workflow=workflow_name,
                project=resolved_project_name,
                workspace_num=workspace_num,
                artifacts_timestamp=artifacts_timestamp,
                agent_name=planned_agent_name_for_occupant,
                cl_name=cl_name,
            ),
        )

    def _claim_spawned_child(pid: int) -> bool:
        # Claim workspace so agent appears in Agents tab while running.
        # For deferred-workspace agents (%wait), claim with workspace_num=0
        # so the agent appears in the TUI but doesn't reserve a real workspace.
        # For retry spawns, transfer an existing claim atomically so the slot
        # stays continuously held across the parent->child handoff.
        with timer.stage("workspace_claim"):
            return _claim_or_prepare_home_project(pid)

    def _claim_or_prepare_home_project(pid: int) -> bool:
        if prepared.claim_request is not None:
            artifacts_timestamp = convert_timestamp_to_artifacts_format(timestamp)
            claim_request = prepared.claim_request
            claim_num = claim_request.workspace_num
            if claim_request.transfer_from_pid is not None:
                result = transfer_workspace_claim(
                    claim_request.project_file,
                    claim_num,
                    from_pid=claim_request.transfer_from_pid,
                    to_pid=pid,
                    new_workflow=claim_request.workflow_name,
                    new_artifacts_timestamp=artifacts_timestamp,
                    cl_name=claim_request.cl_name,
                    caller_tag="retry-transfer",
                )
                if not result.success:
                    timer.finish(outcome="claim_failed")
                    raise WorkspaceClaimError(
                        f"Failed to transfer workspace #{claim_num} from "
                        f"pid {claim_request.transfer_from_pid}: "
                        f"{result.error or 'unknown reason'}",
                        workspace_num=claim_num,
                    )
            else:
                result = claim_workspace(
                    claim_request.project_file,
                    claim_num,
                    claim_request.workflow_name,
                    pid,
                    claim_request.cl_name,
                    artifacts_timestamp=artifacts_timestamp,
                    caller_tag="spawn-claim",
                )
                if not result.success:
                    timer.finish(outcome="claim_failed")
                    raise WorkspaceClaimError(
                        f"Failed to claim workspace #{claim_num}: "
                        f"{result.error or 'unknown reason'}",
                        workspace_num=claim_num,
                    )
            _record_workspace_occupant(
                pid=pid,
                workspace_num=claim_num,
                artifacts_timestamp=artifacts_timestamp,
            )
        else:
            # Ensure home project directory and file exist
            from sase.ace.patch.project_spec_path import (
                active_project_spec_filename,
                legacy_active_project_spec_filename,
            )

            home_project_dir = str(sase_projects_dir() / "home")
            os.makedirs(home_project_dir, exist_ok=True)
            canonical_home = os.path.join(
                home_project_dir, active_project_spec_filename("home")
            )
            legacy_home = os.path.join(
                home_project_dir, legacy_active_project_spec_filename("home")
            )
            # Treat the legacy `.gp` file as satisfying the existence check so
            # users mid-migration are not forced through a one-shot rename.
            if not os.path.exists(canonical_home) and not os.path.exists(legacy_home):
                with open(canonical_home, "w", encoding="utf-8") as f:
                    f.write("")
        return True

    # Spawn detached subprocess. Rust owns the process creation and will
    # terminate the child if the Python claim/home callback raises.
    from sase.config import require_agent_owner_identity

    require_agent_owner_identity()
    from sase.agent.hijack.spawn_guard import (
        bind_recovery_identity,
        refuse_if_latched,
        spawn_admission,
    )

    guard = bind_recovery_identity(latch_guard, extra_env)
    if guard is not None:
        refuse_if_latched(guard, boundary="spawn")
    # One check is enough here: the runner asks again before it starts to work.
    from sase.agent.bead_cancel import refuse_canceled_spawn

    refuse_canceled_spawn(
        resolved_project_name,
        extra_env,
        guard.artifacts_dir if guard is not None else None,
    )

    from sase.agent.stop_requests import (
        forget_launch_rollback,
        record_launch_rollback,
    )

    artifacts_dir = launch_artifacts_dir(resolved_project_name, timestamp)
    forget_launch_rollback(artifacts_dir)

    def _guarded_claim_spawned_child(pid: int) -> bool:
        try:
            if guard is None:
                return _claim_spawned_child(pid)
            with spawn_admission(guard, boundary="spawn_callback"):
                return _claim_spawned_child(pid)
        except BaseException as exc:
            # Rust stops the child as soon as this returns.
            record_launch_rollback(
                artifacts_dir, pid=pid, reason=f"its launch failed: {exc}"
            )
            raise

    with timer.stage("subprocess_spawn"):
        pid = spawn_prepared_agent_process(
            prepared,
            env=subprocess_env,
            claim_callback=_guarded_claim_spawned_child,
        )

    if chop_launch_env is not None:
        with timer.stage("chop_registry_record"):
            try:
                record_chop_agent_launch_from_env(
                    pid=pid,
                    project_file=project_file,
                    project_name=resolved_project_name,
                    workspace_num=workspace_num,
                    workflow_name=workflow_name,
                    cl_name=cl_name,
                    timestamp=timestamp,
                    prompt=prompt,
                    env=chop_launch_env,
                )
            except Exception:
                log.exception("Failed to record chop launch metadata for pid %s", pid)

    timer.finish(outcome="ok", pid=pid)
    planned_agent_name = (extra_env or {}).get("SASE_AGENT_PLANNED_NAME") or None
    return AgentLaunchResult(
        pid=pid,
        workspace_num=workspace_num,
        workspace_dir=workspace_dir,
        output_path=prepared.output_path,
        project_file=project_file,
        project_name=resolved_project_name,
        workflow_name=workflow_name,
        cl_name=cl_name,
        timestamp=timestamp,
        artifacts_dir=artifacts_dir,
        agent_name=planned_agent_name,
    )
