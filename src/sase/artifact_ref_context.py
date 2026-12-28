"""Machine- and project-specific artifact-reference context assembly."""

from __future__ import annotations

import logging
from pathlib import Path

from sase.artifact_ref_entity_context import collect_entity_context
from sase.artifact_ref_models import (
    ArtifactRefContext,
    ArtifactRefDocumentExpansion,
    ArtifactRefDocumentRoot,
    ArtifactRefFileRoot,
    ArtifactRefProject,
    ArtifactRefRepository,
)
from sase._linked_repo_config import resolution_config
from sase.content_layout import resolve_project_config_read_path
from sase.core.artifact_file_facade import default_artifact_files_index_path
from sase.core.paths import sase_projects_dir, sase_subdir
from sase.core.project_lifecycle_facade import list_project_records
from sase.core.project_lifecycle_wire import effective_project_name
from sase.repo_inventory import collect_repo_inventory
from sase.sdd.plan_refs import workspace_context_for_plan_resolution
from sase.sdd.store import SddStore, document_sidecar_roles, resolve_sdd_store
from sase.sidecar_ref_config import SidecarRefPolicy, effective_sidecar_ref_policies


ARTIFACT_REF_LSP_CATALOG_SCHEMA_VERSION = 1
log = logging.getLogger(__name__)


def artifact_ref_repositories(
    *,
    project: str | None,
    workspace_num: int,
) -> tuple[ArtifactRefRepository, ...] | None:
    """Return repository rows for one project, or ``None`` on inventory failure.

    ``project`` is passed straight to ``collect_repo_inventory`` (``None``
    means every enabled project). ``None`` signals "project not found /
    inventory failed" so VCS materialization can fall back to caller-supplied
    repositories; an empty tuple is never returned for failure, only when the
    inventory succeeds but records no repositories.
    """

    try:
        inventory = collect_repo_inventory(project=project)
    except Exception:
        log.debug(
            "Unable to collect artifact-reference repository inventory for project %r",
            project,
            exc_info=True,
        )
        return None
    return tuple(
        ArtifactRefRepository(
            name=record.name,
            aliases=tuple(
                dict.fromkeys(
                    value for value in (record.slug,) if value and value != record.name
                )
            ),
            checkout_path=_repository_checkout_path(record, workspace_num),
            checkout_paths=_repository_checkout_paths(record, workspace_num),
            kind=record.kind,
        )
        for record in inventory.records
    )


def artifact_ref_context(
    workspace_dir: str | Path,
    workspace_num: int,
    project: str | None = None,
    *,
    store: SddStore | None = None,
) -> ArtifactRefContext:
    """Build resolution context using an explicit store or the workspace's own."""

    workspace = Path(workspace_dir).expanduser().resolve(strict=False)
    if store is None:
        store = resolve_sdd_store(workspace, workspace_num)
    store_roles = document_sidecar_roles(
        store.split_sidecar_roles(),
        include_plans=True,
    )
    policies = _sidecar_ref_policies(workspace, store_roles)
    document_roots: list[ArtifactRefDocumentRoot] = []
    document_expansions: list[ArtifactRefDocumentExpansion] = []
    seen_roots: set[tuple[str, Path]] = set()
    for role in store_roles:
        policy = policies.get(role)
        if policy is None or not policy.is_document:
            continue
        try:
            root = store.kind_root(role)
        except (KeyError, OSError, ValueError):
            continue
        _append_document_root(
            document_roots,
            seen_roots,
            policy.ref_kind,
            root,
            path_globs=policy.path_globs,
        )
        document_expansions.append(
            ArtifactRefDocumentExpansion(
                kind=policy.ref_kind,
                role=policy.role,
                expansion_format=policy.expansion_format,
                is_pointer=policy.is_pointer_expansion,
            )
        )
        if role == "plans":
            _append_document_root(
                document_roots,
                seen_roots,
                policy.ref_kind,
                sase_subdir("plans"),
                path_globs=policy.path_globs,
            )

    project_filter = project or _workspace_project_ref(workspace)
    repositories = artifact_ref_repositories(
        project=project_filter,
        workspace_num=workspace_num,
    )
    if repositories is None:
        repositories = ()

    try:
        project_records = list_project_records(
            sase_projects_dir(),
            "all",
            include_home=False,
            projects_only=True,
        )
    except Exception:
        project_records = []
    projects = tuple(
        ArtifactRefProject(
            name=effective_project_name(record),
            key=record.project_name,
            aliases=tuple(dict.fromkeys(record.aliases)),
        )
        for record in project_records
    )
    bead_stores, agent_roots, agent_owner = collect_entity_context(
        store,
        project_filter,
        projects,
    )
    file_roots, file_capture_max_bytes = _file_ref_context()
    return ArtifactRefContext(
        document_roots=tuple(document_roots),
        chats_root=sase_subdir("chats").expanduser().resolve(strict=False),
        artifact_index_path=default_artifact_files_index_path()
        .expanduser()
        .resolve(strict=False),
        repositories=repositories,
        projects=projects,
        file_roots=file_roots,
        bead_stores=bead_stores,
        agent_roots=agent_roots,
        agent_owner=agent_owner,
        home_dir=Path.home().expanduser().resolve(strict=False),
        file_capture_max_bytes=file_capture_max_bytes,
        selected_project=_selected_project_name(project_filter, projects),
        document_expansions=tuple(document_expansions),
    )


def artifact_ref_lsp_catalog_payload(
    launch_workspace: str | Path | None = None,
) -> dict[str, object]:
    """Build the local artifact-reference catalog consumed by ``sase lsp``.

    Catalog construction is deliberately best-effort per project. A stale
    project record or unavailable workspace cannot prevent the other enabled
    projects from contributing editor context.
    """

    from sase.artifact_ref_lsp import build_artifact_ref_lsp_catalog_payload

    return build_artifact_ref_lsp_catalog_payload(
        launch_workspace,
        artifact_ref_context_fn=artifact_ref_context,
        effective_project_name_fn=effective_project_name,
        list_project_records_fn=list_project_records,
        projects_root=sase_projects_dir(),
        schema_version=ARTIFACT_REF_LSP_CATALOG_SCHEMA_VERSION,
        workspace_context_fn=workspace_context_for_plan_resolution,
        workspace_project_ref_fn=_workspace_project_ref,
    )


def launch_artifact_ref_context(
    *,
    is_home_mode: bool,
) -> ArtifactRefContext:
    """Build the same local resolution context used for prompt launches."""

    from sase.artifact_ref_launch_context import build_launch_artifact_ref_context

    return build_launch_artifact_ref_context(
        artifact_ref_context_fn=artifact_ref_context,
        is_home_mode=is_home_mode,
        workspace_project_ref_fn=_workspace_project_ref,
    )


def _repository_checkout_path(record: object, workspace_num: int) -> Path | None:
    paths = _repository_checkout_paths(record, workspace_num)
    return paths[0] if paths else None


def _repository_checkout_paths(
    record: object,
    workspace_num: int,
) -> tuple[Path, ...]:
    candidates: list[object] = []
    clone_for_workspace = getattr(record, "clone_for_workspace", None)
    clone = (
        clone_for_workspace(workspace_num) if callable(clone_for_workspace) else None
    )
    if clone is not None and bool(getattr(clone, "exists", False)):
        candidates.append(getattr(clone, "path", None))
    candidates.extend(
        getattr(candidate, "path", None)
        for candidate in getattr(record, "clones", ())
        if candidate is not clone and bool(getattr(candidate, "exists", False))
    )
    if bool(getattr(record, "exists", False)):
        candidates.append(getattr(record, "path", None))

    paths: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(str(candidate)).expanduser().resolve(strict=False)
        if path in seen:
            continue
        seen.add(path)
        paths.append(path)
    return tuple(paths)


def _append_document_root(
    roots: list[ArtifactRefDocumentRoot],
    seen: set[tuple[str, Path]],
    kind: str,
    root: str | Path,
    *,
    path_globs: tuple[str, ...] | None = None,
) -> None:
    normalized = Path(root).expanduser().resolve(strict=False)
    key = (kind, normalized)
    if key in seen:
        return
    seen.add(key)
    roots.append(ArtifactRefDocumentRoot(kind, normalized, path_globs=path_globs))


def _sidecar_ref_policies(
    workspace: Path,
    roles: tuple[str, ...],
) -> dict[str, SidecarRefPolicy]:
    try:
        config = resolution_config(str(workspace), None)
    except Exception:
        config = {}
    try:
        source_path = resolve_project_config_read_path(workspace)
    except Exception:
        source_path = None
    return effective_sidecar_ref_policies(
        config,
        primary_workspace_dir=workspace,
        roles=roles,
        source_path=source_path,
    )


def _file_ref_context() -> tuple[tuple[ArtifactRefFileRoot, ...], int | None]:
    try:
        from sase.config import (
            get_artifact_capture_max_file_size_bytes,
            get_artifact_file_roots,
        )

        roots = tuple(
            ArtifactRefFileRoot(
                name=root.name,
                root=root.path,
                path_globs=root.path_globs,
            )
            for root in get_artifact_file_roots()
        )
        return roots, get_artifact_capture_max_file_size_bytes()
    except Exception:
        log.debug(
            "Unable to collect artifact-reference file roots from config",
            exc_info=True,
        )
        return (), None


def _workspace_project_ref(workspace: Path) -> str | None:
    try:
        from sase.workspace_provider import find_marker_from_cwd

        found = find_marker_from_cwd(str(workspace))
    except Exception:
        return None
    if found is None:
        return None
    marker = found[1]
    return marker.project_name or marker.project_key or None


def _selected_project_name(
    project_ref: str | None,
    projects: tuple[ArtifactRefProject, ...],
) -> str | None:
    if project_ref is None:
        return projects[0].name if len(projects) == 1 else None
    folded = project_ref.casefold()
    for project in projects:
        if folded in {
            project.name.casefold(),
            project.key.casefold(),
            _project_provider_slug(project.key).casefold(),
            *(alias.casefold() for alias in project.aliases),
        }:
            return project.name
    return None


def _project_provider_slug(project_key: str) -> str:
    if not project_key.startswith("gh_") or "__" not in project_key:
        return project_key
    owner, repository = project_key.removeprefix("gh_").split("__", 1)
    return f"{owner}/{repository}"


__all__ = [
    "ARTIFACT_REF_LSP_CATALOG_SCHEMA_VERSION",
    "artifact_ref_context",
    "artifact_ref_lsp_catalog_payload",
    "artifact_ref_repositories",
    "launch_artifact_ref_context",
]
