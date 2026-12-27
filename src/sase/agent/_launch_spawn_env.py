"""Shape the environment of an agent runner process.

The ambient environment describes whoever launches the runner. What belongs to
that process is removed first; the managed scratch directories, the launch's own
values and the paths of its workspace are applied on top.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

from sase.env_contracts import (
    SASE_HOST_PATH_SNAPSHOT_ENV,
    SASE_LAUNCH_SCRATCH_KEY_ENV,
)

if TYPE_CHECKING:
    from sase.core.agent_launch_wire import AgentLaunchPreparedWire
    from sase.linked_repos import LinkedRepoResolution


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


def runner_process_env(
    ambient: Mapping[str, str],
    prepared: AgentLaunchPreparedWire,
    *,
    workspace_dir: str,
    workspace_num: int,
    timestamp: str,
    extra_env: dict[str, str],
    chop_launch_env: Mapping[str, str] | None,
    linked_repos: LinkedRepoResolution,
) -> dict[str, str]:
    """Return the environment of a runner that is started from *ambient*.

    What *ambient* says about the process that launches it is left out.
    """
    from sase.linked_repos import apply_linked_repo_env
    from sase.sdd.env import set_sdd_dir_env

    env = dict(ambient)
    _remove_inherited_sase_codex_home(env)
    _remove_inherited_workspace_preallocation_env(env)
    _remove_inherited_agent_identity_env(env)
    _remove_inherited_chop_context_env(env)
    _remove_inherited_proc_operation_env(env)
    _remove_inherited_executor_ownership_env(env)
    _remove_inherited_multi_agent_prompt_env(env)
    _remove_inherited_swarm_macros_env(env)
    _remove_inherited_sase_plan_env(env)
    _remove_inherited_launch_submission_env(env)
    _remove_inherited_model_alias_overrides(env, extra_env)
    _remove_inherited_linked_repo_env(env)
    _restore_host_path_env(env)
    managed_scratch_env = _managed_agent_scratch_env(
        safe_name=prepared.safe_name,
        workspace_num=workspace_num,
        timestamp=timestamp,
    )
    env.update(managed_scratch_env)
    env.update(prepared.env_delta)
    if chop_launch_env is not None:
        # Continuations do not repeat the original proposal's extra_env, so
        # explicitly restore only the four durable linkage variables.
        env.update(chop_launch_env)
    apply_linked_repo_env(env, linked_repos)
    _overwrite_project_dir_env(env, workspace_dir)
    # Re-apply so a deliberately empty override (Cargo's env semantics)
    # is not lost if the launch wire omitted blank values.
    env.update(extra_env)
    _apply_launch_cargo_env(env, extra_env=extra_env)
    env[SASE_LAUNCH_SCRATCH_KEY_ENV] = managed_scratch_env[SASE_LAUNCH_SCRATCH_KEY_ENV]
    set_sdd_dir_env(env, workspace_dir=workspace_dir, workspace_num=workspace_num)
    return env
