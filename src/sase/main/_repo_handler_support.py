"""Host-project primitives shared by the ``sase repo`` resolution modules."""

from __future__ import annotations

from sase.repo_inventory import RepoInventory, RepoRecord

from .workspace_handler_context import ProjectContext


class RepoOpenResolutionError(ValueError):
    """Raised when a repository or workspace context cannot be resolved."""


def record_belongs_to_host_project(
    record: RepoRecord,
    host_ctx: ProjectContext,
) -> bool:
    """Match host-project records by canonical key or display name."""

    return host_ctx.project_name in {record.project, record.project_key}


def host_checkout_path(
    inventory: RepoInventory,
    *,
    host_ctx: ProjectContext,
    workspace_num: int,
) -> str | None:
    primary = next(
        (
            record
            for record in inventory.records
            if record_belongs_to_host_project(record, host_ctx)
            and record.kind == "primary"
        ),
        None,
    )
    if primary is not None:
        clone = primary.clone_for_workspace(workspace_num)
        if clone is not None:
            return clone.path
        if workspace_num == 0:
            return primary.path
    if workspace_num == 0:
        return host_ctx.primary_workspace_dir
    return None
