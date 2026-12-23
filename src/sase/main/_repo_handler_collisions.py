"""External-checkout matching and collision checks for ``sase repo`` references."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from sase._git_remote import git_remotes_match, parse_hosted_git_remote
from sase._git_worktree import worktree_origin
from sase.core.repository_resolution_facade import canonical_repository_identity
from sase.external_repos import (
    ExternalRepoRefError,
    external_repo_clone_parts_from_name,
    parse_external_repo_ref,
)
from sase.linked_repos import external_repo_clone_dir
from sase.repo_inventory import RepoInventory, RepoRecord

from ._repo_handler_support import (
    RepoOpenResolutionError,
    host_checkout_path,
    record_belongs_to_host_project,
)
from .workspace_handler_context import ProjectContext


def external_collision_paths(
    requested: str,
    decision: dict[str, object],
    *,
    configured_repo: RepoRecord,
    inventory: RepoInventory,
    host_ctx: ProjectContext,
    workspace_num: int,
    external_project: Mapping[str, object] | None = None,
) -> tuple[str, ...]:
    canonical = _collision_canonical_identity(
        requested,
        decision,
        external_project=external_project,
    )

    configured_path = _selected_repo_path(configured_repo, workspace_num)
    collision_paths: set[str] = set()
    if canonical:
        collision_paths.update(
            _matching_external_paths(
                canonical,
                inventory=inventory,
                host_ctx=host_ctx,
                workspace_num=workspace_num,
                configured_path=configured_path,
            )
        )
        standard = _standard_external_path(
            canonical,
            inventory=inventory,
            host_ctx=host_ctx,
            workspace_num=workspace_num,
        )
        if (
            standard is not None
            and external_checkout_matches(Path(standard), canonical)
            and not _same_path(standard, configured_path)
        ):
            collision_paths.add(standard)

    if external_project is not None:
        external_name = external_project.get("canonical_name")
        if isinstance(external_name, str) and external_name:
            remote_urls = external_project.get("remote_urls", ())
            if not isinstance(remote_urls, (list, tuple)):
                remote_urls = ()
            collision_paths.update(
                _matching_named_external_paths(
                    external_name,
                    remote_urls=remote_urls,
                    inventory=inventory,
                    host_ctx=host_ctx,
                    workspace_num=workspace_num,
                    configured_path=configured_path,
                )
            )
            project_standard = _standard_external_path(
                external_name,
                inventory=inventory,
                host_ctx=host_ctx,
                workspace_num=workspace_num,
            )
            if (
                project_standard is not None
                and external_checkout_matches(
                    Path(project_standard), external_name, remote_urls=remote_urls
                )
                and not _same_path(project_standard, configured_path)
            ):
                collision_paths.add(project_standard)

    return tuple(sorted(collision_paths))


def _collision_canonical_identity(
    requested: str,
    decision: Mapping[str, object],
    *,
    external_project: Mapping[str, object] | None,
) -> str | None:
    identity = decision.get("requested_identity")
    if not isinstance(identity, dict):
        identity = canonical_repository_identity(requested)
    if not isinstance(identity, dict) and external_project is not None:
        remote_urls = external_project.get("remote_urls", ())
        if not isinstance(remote_urls, str | bytes | bytearray) and isinstance(
            remote_urls,
            Sequence,
        ):
            for remote_url in remote_urls:
                identity = canonical_repository_identity(str(remote_url))
                if isinstance(identity, dict):
                    break
    if not isinstance(identity, dict):
        return None
    canonical = identity.get("canonical")
    return canonical if isinstance(canonical, str) and canonical else None


def external_collision_error(
    requested: str,
    *,
    configured_repo: RepoRecord,
    workspace_num: int,
    collision_paths: Sequence[str],
) -> RepoOpenResolutionError:
    configured_path = _selected_repo_path(configured_repo, workspace_num)
    collisions = ", ".join(sorted(collision_paths))
    return RepoOpenResolutionError(
        _external_collision_message(
            requested,
            configured_repo=configured_repo,
            configured_path=configured_path,
            collisions=collisions,
        )
    )


def _external_collision_message(
    requested: str,
    *,
    configured_repo: RepoRecord,
    configured_path: str,
    collisions: str,
) -> str:
    return (
        f"Repo reference '{requested}' matches configured {configured_repo.kind} "
        f"repo '{configured_repo.name}' at {configured_path}, but an existing "
        f"external checkout for the same repository is already present at "
        f"{collisions}. Open '{configured_repo.name}' explicitly or recover the "
        "external checkout before using the provider alias."
    )


def _matching_external_paths(
    canonical: str,
    *,
    inventory: RepoInventory,
    host_ctx: ProjectContext,
    workspace_num: int,
    configured_path: str,
) -> list[str]:
    paths: list[str] = []
    for record in inventory.records:
        if record.kind != "external":
            continue
        if not record_belongs_to_host_project(record, host_ctx):
            continue
        identity = canonical_repository_identity(record.name)
        if identity is None or identity.get("canonical") != canonical:
            continue
        selected = _external_record_selected_path(record, workspace_num)
        if selected is None:
            continue
        path, exists = selected
        if (
            exists
            and not _same_path(path, configured_path)
            and external_checkout_matches(Path(path), canonical)
        ):
            paths.append(path)
    return paths


def _matching_named_external_paths(
    name: str,
    *,
    remote_urls: Sequence[str],
    inventory: RepoInventory,
    host_ctx: ProjectContext,
    workspace_num: int,
    configured_path: str,
) -> list[str]:
    paths: list[str] = []
    for record in inventory.records:
        if record.kind != "external" or record.name != name:
            continue
        if not record_belongs_to_host_project(record, host_ctx):
            continue
        selected = _external_record_selected_path(record, workspace_num)
        if selected is None:
            continue
        path, exists = selected
        if (
            exists
            and not _same_path(path, configured_path)
            and external_checkout_matches(Path(path), name, remote_urls=remote_urls)
        ):
            paths.append(path)
    return paths


def _external_record_selected_path(
    record: RepoRecord,
    workspace_num: int,
) -> tuple[str, bool] | None:
    clone = record.clone_for_workspace(workspace_num)
    if clone is not None:
        return clone.path, clone.exists
    if workspace_num == 0:
        return record.path, record.exists or Path(record.path).is_dir()
    return None


def _standard_external_path(
    canonical: str,
    *,
    inventory: RepoInventory,
    host_ctx: ProjectContext,
    workspace_num: int,
) -> str | None:
    try:
        clone_parts = external_repo_clone_parts_from_name(canonical)
    except (ExternalRepoRefError, ValueError):
        return None
    host_checkout = host_checkout_path(
        inventory,
        host_ctx=host_ctx,
        workspace_num=workspace_num,
    )
    if host_checkout is None:
        return None
    return external_repo_clone_dir(host_checkout, clone_parts[0], *clone_parts[1:])


def _selected_repo_path(record: RepoRecord, workspace_num: int) -> str:
    clone = record.clone_for_workspace(workspace_num)
    return clone.path if clone is not None else record.path


def external_checkout_matches(
    path: Path, name: str, *, remote_urls: Sequence[str] = ()
) -> bool:
    """Validate an external checkout or its sibling stage without provider IO."""
    if path.resolve() != path:
        return False
    origin = worktree_origin(path)
    if not origin:
        return False
    if remote_urls:
        return any(git_remotes_match(origin, url) for url in remote_urls)
    try:
        ref = parse_external_repo_ref(name)
    except ExternalRepoRefError:
        return False
    remote = parse_hosted_git_remote(origin)
    if remote is None:
        return False
    if ref.scheme == "gh":
        from sase._linked_repo_identity import default_github_host
        from sase.config import load_merged_config

        return (
            remote.host == default_github_host(load_merged_config())
            and remote.repo.casefold() == ref.ref.casefold()
        )
    return remote.repo == ref.ref


def _same_path(left: str, right: str) -> bool:
    return Path(left).expanduser().resolve(strict=False) == Path(
        right
    ).expanduser().resolve(strict=False)
