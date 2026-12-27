"""Compatibility facade for agent runner lifecycle phase helpers.

The implementation is split across focused ``run_agent_*`` modules while this
module keeps the historical import and patch surface used by callers/tests.
"""

from collections.abc import Callable
import os
import sys

from sase.axe.run_agent_directive_clans import ClanSummaryResolutionRequest
from sase.axe.run_agent_directives import (
    AgentInfo,
    extract_directives_and_write_meta,
)
from sase.axe.run_agent_markers import (
    build_done_marker,
    persist_refreshed_clan_summary,
    record_run_started_at,
    record_stop_time,
    write_agent_meta,
)
from sase.axe.run_agent_refs import (
    WaitDependencyResolution,
    WaitRuntimeNamespace,
    last_wait_resolution_or_chats,
    resolve_agent_refs_in_prompt,
    resolve_wait_context,
    resolve_wait_chat_paths,
)
from sase.axe.run_agent_wait import (
    remaining_until,
    wait_for_dependencies,
)
from sase.axe.run_agent_wait_slots import wait_for_runner_slot


def claim_deferred_workspace(
    project_file: str,
    project_name: str,
    workflow_name: str,
    cl_name: str,
    artifacts_timestamp: str,
) -> tuple[int, str]:
    """Allocate a real workspace after deferred workspace wait completes.

    Releases the placeholder workspace_num=0 claim, then atomically
    allocates-and-claims a workspace *before* materializing the checkout.
    A pinned agent-session-attach target is a single-shot claim: an occupied
    checkout fails the run with the occupant named, unless
    ``SASE_AGENT_PINNED_WORKSPACE_FALLBACK=pool`` requests relocation to a
    pool workspace.

    Returns (workspace_num, workspace_dir).
    """
    from sase.agent.launch_executor import workspace_allocation_attempt_limit
    from sase.running_field import release_workspace

    # Release the placeholder workspace_num=0 claim.
    release_workspace(
        project_file,
        0,
        workflow_name,
        cl_name,
        caller_tag="deferred-placeholder-release",
    )

    vcs_wf_type = os.environ.get("SASE_AGENT_VCS_WORKFLOW_TYPE")
    prefix = None
    ws_get_dir = None
    primary_workspace_dir: str | None = None
    if vcs_wf_type:
        from sase.workspace_provider import get_pre_allocated_env_prefix
        from sase.workspace_provider import get_workspace_directory as _ws_get_dir
        from sase.workspace_provider.utils import parse_workspace_dir

        prefix = get_pre_allocated_env_prefix(vcs_wf_type)
        ws_get_dir = _ws_get_dir
        primary_workspace_dir = parse_workspace_dir(project_file)
        if not primary_workspace_dir:
            raise RuntimeError(
                f"VCS deferred workspace for workflow type {vcs_wf_type!r} "
                f"requires WORKSPACE_DIR in ProjectSpec {project_file!r}"
            )

    max_attempts = workspace_allocation_attempt_limit()
    target_workspace_num = _deferred_target_workspace_num()
    target_workspace_dir = os.environ.get("SASE_AGENT_DEFERRED_TARGET_WORKSPACE_DIR")
    if target_workspace_num is not None:
        workspace_num, workspace_dir, pinned_error = _claim_pinned_deferred_workspace(
            project_file=project_file,
            project_name=project_name,
            workflow_name=workflow_name,
            cl_name=cl_name,
            artifacts_timestamp=artifacts_timestamp,
            target_workspace_num=target_workspace_num,
            target_workspace_dir=target_workspace_dir,
            vcs_wf_type=vcs_wf_type,
            ws_get_dir=ws_get_dir,
            primary_workspace_dir=primary_workspace_dir,
        )
        if (not workspace_dir or workspace_num == 0) and _pinned_fallback_requested():
            print(
                f"{pinned_error or f'Pinned workspace #{target_workspace_num} is claimed'}; "
                "relocating to a pool workspace",
                file=sys.stderr,
            )
            workspace_num, workspace_dir, last_error = _claim_next_deferred_workspace(
                project_file=project_file,
                project_name=project_name,
                workflow_name=workflow_name,
                cl_name=cl_name,
                artifacts_timestamp=artifacts_timestamp,
                max_attempts=max_attempts,
                vcs_wf_type=vcs_wf_type,
                ws_get_dir=ws_get_dir,
            )
            if not workspace_dir or workspace_num == 0:
                print(
                    "Failed to claim a real workspace after dependencies completed "
                    f"for {project_name}/{cl_name} after {max_attempts} attempts; "
                    + (
                        f" {last_error}"
                        if last_error
                        else " allocator returned no slot."
                    ),
                    file=sys.stderr,
                )
                sys.exit(1)
        elif not workspace_dir or workspace_num == 0:
            print(
                pinned_error
                or (
                    f"Pinned workspace #{target_workspace_num} could not be "
                    f"claimed for {project_name}/{cl_name}."
                ),
                file=sys.stderr,
            )
            sys.exit(1)
    else:
        workspace_num, workspace_dir, last_error = _claim_next_deferred_workspace(
            project_file=project_file,
            project_name=project_name,
            workflow_name=workflow_name,
            cl_name=cl_name,
            artifacts_timestamp=artifacts_timestamp,
            max_attempts=max_attempts,
            vcs_wf_type=vcs_wf_type,
            ws_get_dir=ws_get_dir,
            primary_workspace_dir=primary_workspace_dir,
        )
        if not workspace_dir or workspace_num == 0:
            print(
                "Failed to claim a real workspace after dependencies completed "
                f"for {project_name}/{cl_name} after {max_attempts} attempts; "
                + (f" {last_error}" if last_error else " allocator returned no slot."),
                file=sys.stderr,
            )
            sys.exit(1)

    if prefix:
        os.environ[f"{prefix}_PRE_ALLOCATED"] = "1"
        os.environ[f"{prefix}_WORKSPACE_NUM"] = str(workspace_num)
        os.environ[f"{prefix}_WORKSPACE_DIR"] = workspace_dir

    os.chdir(workspace_dir)
    os.environ["SASE_ACTIVE_PROJECT_DIR"] = workspace_dir
    from sase.sdd.env import set_sdd_dir_env

    set_sdd_dir_env(
        os.environ,
        workspace_dir=workspace_dir,
        workspace_num=workspace_num,
    )
    from sase.linked_repos import (
        apply_linked_repo_env,
        resolve_linked_repos_for_project,
    )

    apply_linked_repo_env(
        os.environ,
        resolve_linked_repos_for_project(
            project_file=project_file,
            workspace_dir=workspace_dir,
            workspace_num=workspace_num,
            materialize=False,
        ),
    )
    if workspace_num > 1:
        from sase.workspace_provider.occupant import (
            new_occupant_record,
            write_occupant_record,
        )

        write_occupant_record(
            workspace_dir,
            new_occupant_record(
                pid=os.getpid(),
                workflow=workflow_name,
                project=project_name,
                workspace_num=workspace_num,
                artifacts_timestamp=artifacts_timestamp,
                cl_name=cl_name,
            ),
        )
    print(f"Claimed workspace #{workspace_num}: {workspace_dir}")
    return workspace_num, workspace_dir


def _claim_next_deferred_workspace(
    *,
    project_file: str,
    project_name: str,
    workflow_name: str,
    cl_name: str,
    artifacts_timestamp: str,
    max_attempts: int,
    vcs_wf_type: str | None,
    ws_get_dir: Callable[[str, int, str, str], str] | None,
    primary_workspace_dir: str | None,
) -> tuple[int, str, BaseException | None]:
    """Atomically allocate, then materialize; release the slot if materialize fails."""
    from sase.running_field import claim_next_axe_workspace, release_workspace

    last_error: BaseException | None = None
    failed_slots: dict[int, str] = {}
    for _attempt in range(1, max_attempts + 1):
        claimed_num = 0
        try:
            claimed_num = claim_next_axe_workspace(
                project_file,
                workflow_name,
                os.getpid(),
                cl_name,
                artifacts_timestamp=artifacts_timestamp,
                caller_tag="deferred-claim",
                exclude_workspaces=tuple(failed_slots),
            )
            workspace_dir = _resolve_deferred_workspace_dir(
                workspace_num=claimed_num,
                project_name=project_name,
                vcs_wf_type=vcs_wf_type,
                ws_get_dir=ws_get_dir,
                primary_workspace_dir=primary_workspace_dir,
                target_workspace_num=None,
                target_workspace_dir=None,
            )
            return claimed_num, workspace_dir, None
        except Exception as exc:
            last_error = exc
            if claimed_num:
                failed_slots[claimed_num] = f"{type(exc).__name__}: {exc}"
                from sase.workspace_provider.materialization_failure import (
                    notify_slot_materialization_failure,
                )

                notify_slot_materialization_failure(
                    project_name,
                    claimed_num,
                    exc,
                )
                release_workspace(
                    project_file,
                    claimed_num,
                    workflow_name,
                    cl_name,
                    caller_tag="deferred-claim",
                )
    if failed_slots:
        details = "; ".join(
            f"#{workspace_num}: {error}"
            for workspace_num, error in sorted(failed_slots.items())
        )
        if last_error is not None and not claimed_num:
            details += f"; allocator: {type(last_error).__name__}: {last_error}"
        return 0, "", RuntimeError(f"Slot materialization failures: {details}")
    return 0, "", last_error


def _claim_pinned_deferred_workspace(
    *,
    project_file: str,
    project_name: str,
    workflow_name: str,
    cl_name: str,
    artifacts_timestamp: str,
    target_workspace_num: int,
    target_workspace_dir: str | None,
    vcs_wf_type: str | None,
    ws_get_dir: Callable[[str, int, str, str], str] | None,
    primary_workspace_dir: str | None,
) -> tuple[int, str, str | None]:
    """Claim an agent-session-attach pin once. Occupied checkouts fail with the occupant named."""
    from sase.running_field import claim_workspace, release_workspace

    claim_result = claim_workspace(
        project_file,
        target_workspace_num,
        workflow_name,
        os.getpid(),
        cl_name,
        artifacts_timestamp=artifacts_timestamp,
        caller_tag="deferred-claim",
    )
    if not claim_result.success:
        occupant = _describe_workspace_occupant(project_file, target_workspace_num)
        if occupant is not None:
            return (
                0,
                "",
                f"Pinned workspace #{target_workspace_num} is already claimed by "
                f"{occupant}",
            )
        return (
            0,
            "",
            f"Pinned workspace #{target_workspace_num} could not be claimed: "
            f"{claim_result.error or 'unknown reason'}",
        )

    try:
        workspace_dir = _resolve_deferred_workspace_dir(
            workspace_num=target_workspace_num,
            project_name=project_name,
            vcs_wf_type=vcs_wf_type,
            ws_get_dir=ws_get_dir,
            primary_workspace_dir=primary_workspace_dir,
            target_workspace_num=target_workspace_num,
            target_workspace_dir=target_workspace_dir,
        )
    except Exception as exc:
        release_workspace(
            project_file,
            target_workspace_num,
            workflow_name,
            cl_name,
            caller_tag="deferred-claim",
        )
        return (
            0,
            "",
            f"Pinned workspace #{target_workspace_num} was claimed but "
            f"failed to materialize: {exc}",
        )
    return target_workspace_num, workspace_dir, None


def _resolve_deferred_workspace_dir(
    *,
    workspace_num: int,
    project_name: str,
    vcs_wf_type: str | None,
    ws_get_dir: Callable[[str, int, str, str], str] | None,
    primary_workspace_dir: str | None,
    target_workspace_num: int | None,
    target_workspace_dir: str | None,
) -> str:
    from sase.running_field import get_workspace_directory_for_num

    if vcs_wf_type:
        if ws_get_dir is None:
            raise RuntimeError(
                f"VCS workflow type {vcs_wf_type!r} has no workspace directory resolver"
            )
        if not primary_workspace_dir:
            raise RuntimeError(
                f"VCS workflow type {vcs_wf_type!r} has no primary workspace directory"
            )
        return ws_get_dir(
            vcs_wf_type,
            workspace_num,
            project_name,
            primary_workspace_dir,
        )
    if target_workspace_num and target_workspace_dir:
        return target_workspace_dir
    return get_workspace_directory_for_num(workspace_num, project_name)[0]


def _describe_workspace_occupant(project_file: str, workspace_num: int) -> str | None:
    from sase.running_field import describe_workspace_occupant

    return describe_workspace_occupant(project_file, workspace_num)


def _pinned_fallback_requested() -> bool:
    from sase.agent.launch_executor_workspace import (
        is_pinned_workspace_fallback_requested,
    )

    return is_pinned_workspace_fallback_requested(os.environ)


def _deferred_target_workspace_num() -> int | None:
    raw_value = os.environ.get("SASE_AGENT_DEFERRED_TARGET_WORKSPACE_NUM")
    if not raw_value:
        return None
    try:
        value = int(raw_value)
    except ValueError:
        return None
    return value if value > 0 else None


__all__ = [
    "AgentInfo",
    "ClanSummaryResolutionRequest",
    "build_done_marker",
    "claim_deferred_workspace",
    "extract_directives_and_write_meta",
    "remaining_until",
    "persist_refreshed_clan_summary",
    "record_run_started_at",
    "record_stop_time",
    "resolve_agent_refs_in_prompt",
    "resolve_wait_context",
    "resolve_wait_chat_paths",
    "last_wait_resolution_or_chats",
    "WaitDependencyResolution",
    "WaitRuntimeNamespace",
    "wait_for_dependencies",
    "wait_for_runner_slot",
    "write_agent_meta",
]
