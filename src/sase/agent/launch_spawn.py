"""Low-level detached subprocess spawning for agents.

This module is the seam callers import. The child's environment is shaped in
``_launch_spawn_env``, and its workspace is claimed in ``_launch_spawn_claim``.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import replace
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.agent.hijack.spawn_guard import SpawnLatchGuard
    from sase.core.agent_launch_wire import (
        AgentLaunchPreparedWire,
        AgentLaunchRequestWire,
    )
    from sase.linked_repos import LinkedRepoResolution

from sase.agent._launch_spawn_env import runner_process_env
from sase.agent.launch_types import AgentLaunchResult
from sase.detach_scope import detach_scope

log = logging.getLogger(__name__)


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


def launch_linked_repos(
    *,
    project_file: str,
    workspace_dir: str,
    workspace_num: int,
    deferred_workspace: bool,
) -> LinkedRepoResolution:
    """Resolve the linked repos of a launch from the current configuration."""
    from sase.linked_repos import (
        LinkedRepoResolution,
        resolve_linked_repos_for_project,
    )

    if deferred_workspace:
        return LinkedRepoResolution(())
    return resolve_linked_repos_for_project(
        project_file=project_file,
        workspace_dir=workspace_dir,
        workspace_num=workspace_num,
        materialize=False,
    )


def prepare_runner_process(
    request: AgentLaunchRequestWire,
    *,
    output_root: str,
    vcs_ref: tuple[str, str] | None,
) -> AgentLaunchPreparedWire:
    """Shape *request* into a process of the installed interpreter and runner."""
    from sase.core.agent_launch_facade import prepare_agent_launch
    from sase.core.paths import get_sase_managed_tmpdir

    return prepare_agent_launch(
        request,
        python_executable=sys.executable,
        runner_script=_get_runner_script(),
        sase_tmpdir=get_sase_managed_tmpdir("launch-prompts"),
        output_root=output_root,
        preallocated_env=_preallocated_workspace_env(
            vcs_ref,
            workspace_num=request.workspace_num,
            workspace_dir=request.workspace_dir,
        ),
    )


def detached_runner(prepared: AgentLaunchPreparedWire) -> AgentLaunchPreparedWire:
    """Return *prepared* as a process that outlives whoever starts it."""
    # Imported lazily to keep the TUI startup closure lean.
    from sase.agent.scope_sweep import AGENT_SCOPE_UNIT_ENV, AGENT_SCOPE_UNIT_PREFIX

    scoped_launch = detach_scope(
        prepared.argv,
        description="SASE agent runner",
        unit_prefix=AGENT_SCOPE_UNIT_PREFIX,
        unit_env=AGENT_SCOPE_UNIT_ENV,
    )
    if scoped_launch.argv == prepared.argv:
        return prepared
    return replace(prepared, argv=scoped_launch.argv)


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
    from sase.agent.scope_sweep import AGENT_SCOPE_UNIT_ENV

    extra_env = dict(extra_env or {})
    # A parent's scope marker is never an input of this launch: the runner gets
    # one only from the systemd-run command that creates its own scope.
    extra_env.pop(AGENT_SCOPE_UNIT_ENV, None)
    if SASE_LAUNCH_SUBMITTED_AT_ENV not in extra_env:
        extra_env[SASE_LAUNCH_SUBMITTED_AT_ENV] = capture_launch_submitted_at()

    # Provenance default: classifying funnels stamp explicit provenance
    # into extra_env; every other spawn records generated (fail closed).
    from sase.agent.launch_provenance import fill_launch_provenance_default

    extra_env = fill_launch_provenance_default(extra_env)

    from sase.agent._launch_spawn_claim import workspace_claimer
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.artifacts import launch_artifacts_dir
    from sase.axe.chop_agents import (
        extract_chop_launch_env,
        record_chop_agent_launch_from_env,
    )
    from sase.agent.runner_start import (
        confirm_runner_start,
        runner_start_dir,
        save_runner_start,
        undo_runner_start,
    )
    from sase.core.agent_launch_facade import (
        safe_launch_name,
        spawn_prepared_agent_process,
    )
    from sase.core.agent_launch_wire import (
        AGENT_LAUNCH_WIRE_SCHEMA_VERSION,
        AgentLaunchRequestWire,
    )
    from sase.core.paths import sharded_path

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
        _get_runner_script()

    # Compute the output shard root in Python because sharding is still a
    # host-side policy. Rust owns the deterministic filename/path assembly.
    with timer.stage("output_path_derive"):
        output_filename = f"{safe_launch_name(cl_name)}_ace-run-{timestamp}.txt"
        output_path_hint = sharded_path("workflows", output_filename)
        output_root = os.path.dirname(output_path_hint)

    with timer.stage("linked_repo_resolution"):
        linked_resolution = launch_linked_repos(
            project_file=project_file,
            workspace_dir=workspace_dir,
            workspace_num=workspace_num,
            deferred_workspace=deferred_workspace,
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
        prepared = prepare_runner_process(
            request, output_root=output_root, vcs_ref=vcs_ref
        )
    # Without interpreter and script, and before a scope is wrapped around it.
    runner_arguments = list(prepared.argv[2:])
    with timer.stage("detach_scope"):
        prepared = detached_runner(prepared)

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
        subprocess_env = runner_process_env(
            os.environ,
            prepared,
            workspace_dir=workspace_dir,
            workspace_num=workspace_num,
            timestamp=timestamp,
            extra_env=extra_env,
            chop_launch_env=chop_launch_env,
            linked_repos=linked_resolution,
        )

    resolved_project_name = project_name or (
        "home" if is_home_mode else os.path.basename(os.path.dirname(project_file))
    )
    planned_agent_name_for_occupant = (extra_env or {}).get(
        "SASE_AGENT_PLANNED_NAME"
    ) or None
    claim_spawned_child = workspace_claimer(
        prepared,
        timer=timer,
        timestamp=timestamp,
        workspace_dir=workspace_dir,
        workflow_name=workflow_name,
        project_name=resolved_project_name,
        cl_name=cl_name,
        agent_name=planned_agent_name_for_occupant,
    )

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
                return claim_spawned_child(pid)
            with spawn_admission(guard, boundary="spawn_callback"):
                return claim_spawned_child(pid)
        except BaseException as exc:
            # Rust stops the child as soon as this returns.
            record_launch_rollback(
                artifacts_dir, pid=pid, reason=f"its launch failed: {exc}"
            )
            raise

    with timer.stage("runner_start_save"):
        start_dir = runner_start_dir(project_file, timestamp, is_home_mode=is_home_mode)
        subprocess_env.update(
            save_runner_start(
                start_dir,
                arguments=runner_arguments,
                deferred_workspace=deferred_workspace,
                vcs_ref=vcs_ref,
                values={**(chop_launch_env or {}), **extra_env},
            )
        )

    with timer.stage("subprocess_spawn"):
        try:
            pid = spawn_prepared_agent_process(
                prepared,
                env=subprocess_env,
                claim_callback=_guarded_claim_spawned_child,
            )
        except BaseException:
            undo_runner_start(start_dir)
            raise
    confirm_runner_start(start_dir, subprocess_env)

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


__all__ = [
    "detached_runner",
    "launch_linked_repos",
    "prepare_runner_process",
    "runner_process_env",
    "spawn_agent_subprocess",
]
