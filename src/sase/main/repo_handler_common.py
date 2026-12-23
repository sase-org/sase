"""Shared resolution helpers for ``sase repo`` commands."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from sase.core.clone_admission import CloneAdmission, admit_repo_clone
from sase.repo_inventory import RepoCloneRecord, RepoInventory, RepoRecord
from sase.workspace_provider.marker import CheckoutMarker

from ._repo_handler_collisions import external_checkout_matches
from ._repo_handler_resolution import (
    RepoMatchResolution,
    ambiguous_repo_error,
    match_repo_record,
    resolve_repo_record,
)
from ._repo_handler_support import (
    RepoOpenResolutionError,
    host_checkout_path,
    record_belongs_to_host_project,
)
from .workspace_handler_context import ProjectContext

__all__ = [
    "InventoryCollector",
    "MarkerFinder",
    "ProjectContextResolver",
    "RepoMatchResolution",
    "RepoOpenResolutionError",
    "admit_configured_repo",
    "ambiguous_repo_error",
    "clone_for_workspace",
    "external_checkout_matches",
    "match_repo_record",
    "record_belongs_to_host_project",
    "resolve_list_workspace_num",
    "resolve_repo_record",
    "validate_workspace_context",
]


InventoryCollector = Callable[..., RepoInventory]
MarkerFinder = Callable[[str], tuple[str, CheckoutMarker] | None]
ProjectContextResolver = Callable[[str | None], ProjectContext]


def admit_configured_repo(
    host_ctx: ProjectContext,
    repo: RepoRecord,
    workspace_num: int,
    resolve_target: Callable[[], str],
    *,
    inventory: RepoInventory,
) -> CloneAdmission | None:
    """Guard the resolved linked or sidecar target before any seed is created."""
    from sase._linked_repo_config import HIDDEN_SIDECAR_ROLES
    from sase._linked_repo_workspaces import linked_checkout_reusable

    role: str = repo.kind
    if repo.kind == "sidecar":
        role = "hidden" if repo.name in HIDDEN_SIDECAR_ROLES else repo.name
    primary = clone_for_workspace(repo, 0).path

    def checked_target() -> Path:
        target = Path(resolve_target())
        if repo.kind == "sidecar":
            # Inventory paths are normalized. Check the original managed slot
            # too, including the primary seed when opening a numbered clone.
            host = host_checkout_path(
                inventory, host_ctx=host_ctx, workspace_num=workspace_num
            )
            for checkout in (host_ctx.primary_workspace_dir, host):
                if checkout:
                    slot = Path(checkout).resolve() / "sase" / "repos" / repo.name
                    if slot.resolve() != slot:
                        raise RuntimeError(
                            f"Refusing redirected sidecar checkout at {slot}"
                        )
        return target

    admission = admit_repo_clone(
        host_primary_dir=host_ctx.primary_workspace_dir,
        workspace_num=workspace_num,
        repo_role=role,
        auto_clone=repo.auto_clone,
        resolve_target=checked_target,
        reusable=lambda target: linked_checkout_reusable(
            target, repo.remote_url, workspace_num, primary_dir=primary
        ),
    )
    if admission is not None and not admission.reuse and repo.remote_url:
        from sase.sdd._store_clone_transaction import CLONE_STAGE_CONTAINER_NAME

        admission.check(admission.target.parent / CLONE_STAGE_CONTAINER_NAME)
    return admission


def clone_for_workspace(record: RepoRecord, workspace_num: int) -> RepoCloneRecord:
    clone = record.clone_for_workspace(workspace_num)
    if clone is not None:
        return clone
    if workspace_num == 0:
        # Compatibility for callers constructing the pre-enrichment record
        # shape, including ACE fixtures and third-party consumers.
        return RepoCloneRecord(0, record.path, record.exists)
    raise RepoOpenResolutionError(
        f"workspace #{workspace_num} is not registered for project '{record.project}'"
    )


def resolve_list_workspace_num(
    host_ctx: ProjectContext,
    requested_workspace: int | None,
    *,
    find_marker: MarkerFinder,
    cwd: Path | None = None,
) -> int:
    if requested_workspace is not None:
        workspace_num = int(requested_workspace)
        if workspace_num < 0:
            raise RepoOpenResolutionError(
                f"workspace number must be >= 0, got {workspace_num}"
            )
        return workspace_num

    found = find_marker(str((cwd or Path.cwd()).resolve(strict=False)))
    if found is None:
        return 0
    _, marker = found
    marker_primary = Path(marker.primary_workspace_dir).resolve(strict=False)
    host_primary = Path(host_ctx.primary_workspace_dir).resolve(strict=False)
    if marker_primary != host_primary:
        return 0
    return marker.workspace_num if marker.workspace_num >= 0 else 0


def validate_workspace_context(
    records: Sequence[RepoRecord],
    *,
    project: str,
    workspace_num: int,
) -> None:
    if not records or workspace_num == 0:
        return
    registered = sorted(
        {clone.workspace_num for record in records for clone in record.clones}
    )
    if workspace_num in registered:
        return
    candidates = ", ".join(str(item) for item in registered) or "0"
    raise RepoOpenResolutionError(
        f"workspace #{workspace_num} is not registered for project '{project}'. "
        f"Registered workspaces: {candidates}"
    )
