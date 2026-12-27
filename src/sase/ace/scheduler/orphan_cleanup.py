"""Orphaned workspace claim cleanup utilities for the axe scheduler."""

from collections.abc import Callable

from sase.running_field import (
    get_claimed_workspaces,
    release_workspace,
)

from ..patch import Patch
from ..hooks.processes import is_process_running


def cleanup_orphaned_workspace_claims(
    all_patches: list[Patch],
    log_fn: Callable[[str, str | None], None] | None = None,
) -> int:
    """Release workspace claims for reverted Patches with dead PIDs.

    This catches orphaned workspace claims that weren't cleaned up during revert,
    such as when a mentor claims a workspace but hasn't registered in MENTORS yet.
    An agent that a restart can still bring back keeps its claim until then.

    Args:
        all_patches: All Patches in the project
        log_fn: Optional logging function (message, style)

    Returns:
        Number of orphaned workspace claims released
    """
    # Build lookup of reverted Patch names
    reverted_cls = {cs.name for cs in all_patches if cs.status == "Reverted"}
    if not reverted_cls:
        return 0

    # Get project file from first patch
    if not all_patches:
        return 0
    project_file = all_patches[0].file_path

    from sase.agent.cut_off import judge_dead_claim
    from sase.reboot.claims import RestartClaims

    restart = RestartClaims()
    claims = get_claimed_workspaces(project_file)
    released_count = 0

    for claim in claims:
        if claim.pinned:
            continue
        # Skip claims without cl_name or not for reverted Patches
        if not claim.cl_name or claim.cl_name not in reverted_cls:
            continue

        # Skip if process is still running (or if pid is not set)
        if claim.pid is not None and is_process_running(claim.pid):
            continue

        if judge_dead_claim(project_file, claim, restart)[1] == "reserve":
            continue

        # Release the orphaned workspace claim
        released = release_workspace(
            project_file,
            claim.workspace_num,
            claim.workflow,
            claim.cl_name,
            # The claim may have a new owner since it was read.
            expected_pid=claim.pid,
            artifacts_timestamp=claim.artifacts_timestamp,
        )
        if not released.success:
            continue
        released_count += 1

        if log_fn:
            log_fn(
                f"Released orphaned workspace #{claim.workspace_num} "
                f"({claim.workflow}) for reverted PR {claim.cl_name}",
                "cyan",
            )

    return released_count
