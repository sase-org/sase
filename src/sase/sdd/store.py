"""Public facade for provider-owned SDD storage."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.workspace_provider import SddSidecarPreflight

from sase.sdd._auto_init import auto_connect_sdd_store
from sase.sdd._paths import get_primary_workspace_dir
from sase.sdd._store_materialization import (
    SddInitOutcome,
    create_and_materialize_sdd_store as _create_and_materialize_sdd_store,
    materialize_sdd_store as _materialize_store,
    preflight_sdd_sidecar as _preflight_sdd_sidecar,
)
from sase.sdd._store_records import (
    delete_sdd_store_record,
    is_materialized_record,
    normalize_sdd_store_record,
    read_sdd_store_record,
    write_sdd_store_record,
)
from sase.sdd._store_resolution import (
    materialized_sdd_clone as _materialized_sdd_clone,
    resolve_sdd_store as _resolve_sdd_store,
)
from sase.sdd._store_types import (
    AGENTS_SIDECAR_ROLE,
    ATTACHMENTS_PRIVATE_SIDECAR_ROLE,
    BEADS_SIDECAR_ROLE,
    PLANS_SIDECAR_ROLE,
    RESERVED_SIDECAR_ROLES,
    SDD_STORAGE_IN_TREE,
    SDD_STORAGE_LOCAL,
    SDD_STORAGE_SEPARATE_REPO,
    SDD_STORAGE_SIDECAR_REPOS,
    SDD_STORE_RECORD_FILENAME,
    SddMaterializationError,
    SddSidecar,
    SddSidecarRepoMissingError,
    SddStorage,
    SddStore,
    SddStoreRecord,
    SddTransientMaterializationError,
    document_sidecar_roles,
)
from sase.sdd._store_workspace import (
    ensure_beads_sidecar_clone as _ensure_beads_sidecar_clone,
    ensure_sdd_kind_clone as _ensure_sdd_kind_clone,
    ensure_workspace_sdd_clone as _ensure_workspace_sdd_clone,
)

PrimaryWorkspaceResolver = Callable[[str, int], str]

__all__ = [
    "SDD_STORAGE_IN_TREE",
    "SDD_STORAGE_LOCAL",
    "SDD_STORAGE_SIDECAR_REPOS",
    "SDD_STORAGE_SEPARATE_REPO",
    "SDD_STORE_RECORD_FILENAME",
    "AGENTS_SIDECAR_ROLE",
    "ATTACHMENTS_PRIVATE_SIDECAR_ROLE",
    "BEADS_SIDECAR_ROLE",
    "PLANS_SIDECAR_ROLE",
    "RESERVED_SIDECAR_ROLES",
    "SddInitOutcome",
    "SddSidecar",
    "SddMaterializationError",
    "SddSidecarRepoMissingError",
    "SddTransientMaterializationError",
    "SddStorage",
    "SddStore",
    "SddStoreRecord",
    "auto_connect_sdd_store",
    "create_and_materialize_sdd_store",
    "delete_sdd_store_record",
    "document_sidecar_roles",
    "ensure_beads_sidecar_clone",
    "ensure_workspace_sdd_clone",
    "ensure_sdd_kind_clone",
    "materialized_sdd_clone",
    "materialize_sdd_store",
    "preflight_sdd_sidecar",
    "normalize_sdd_store_record",
    "read_sdd_store_record",
    "resolve_sdd_dir",
    "resolve_sdd_kind_dir",
    "resolve_sdd_store",
    "sdd_store_connected",
    "sdd_store_not_applicable",
    "write_sdd_store_record",
]


def resolve_sdd_dir(workspace_dir: str | Path, workspace_num: int) -> Path:
    """Resolve the effective SDD root without network or filesystem writes."""

    return resolve_sdd_store(workspace_dir, workspace_num).sdd_dir


def resolve_sdd_kind_dir(
    workspace_dir: str | Path, workspace_num: int, kind: str
) -> Path:
    """Resolve one logical SDD kind without materializing its backing clone."""

    return resolve_sdd_store(workspace_dir, workspace_num).kind_root(kind)


def resolve_sdd_store(
    workspace_dir: str | Path,
    workspace_num: int,
    *,
    primary_workspace_resolver: PrimaryWorkspaceResolver | None = None,
) -> SddStore:
    """Resolve provider-owned storage policy and concrete filesystem paths."""

    resolver = (
        get_primary_workspace_dir
        if primary_workspace_resolver is None
        else primary_workspace_resolver
    )
    return _resolve_sdd_store(
        workspace_dir,
        workspace_num,
        primary_workspace_resolver=resolver,
    )


def sdd_store_connected(primary_workspace_dir: str | Path) -> bool | None:
    """Return whether this machine is connected to the project's SDD store.

    True when the primary checkout carries a materialized store record (a
    first launch, ``sase repo init``, or the ``sidecar_auto_sync`` connect leg
    wrote it), False when it carries none, and None when a record exists but
    this process cannot read it. Costs one cached stat; never touches the
    network.
    """

    try:
        record = read_sdd_store_record(primary_workspace_dir)
    except (OSError, SddMaterializationError):
        return None
    return is_materialized_record(record)


def _management_is_definitively_unmanaged(management: object) -> bool:
    """Return whether a management status is cleanly unmanaged.

    Shared by :func:`sdd_store_not_applicable` and the
    ``sidecar_auto_sync`` connect leg so the two cannot drift apart. Only a
    readable status with ``error is None`` and ``is_sase_managed is False``
    qualifies; invalid YAML, a non-bool marker, or a layout collision fails
    closed. A missing ``sase.yml`` is a valid unmanaged status.
    """

    error = getattr(management, "error", None)
    managed = getattr(management, "is_sase_managed", None)
    return error is None and managed is False


def sdd_store_not_applicable(primary_workspace_dir: str | Path) -> bool:
    """Return whether the project definitively has no SDD sidecar sources.

    True only when the primary checkout carries no materialized store record
    (:func:`sdd_store_connected` is False) and the repository is cleanly
    unmanaged (readable ``sase.yml`` status with ``is_sase_managed`` False).
    A record that is present but unreadable (``None``) never qualifies, nor
    does an unreadable ``sase.yml``, an invalid marker, or a layout
    collision. Costs local reads only; never touches the network.
    """

    if sdd_store_connected(primary_workspace_dir) is not False:
        return False
    from sase.main._repo_init_config import repo_project_management

    try:
        _, management = repo_project_management(primary_workspace_dir)
    except Exception:
        return False
    return _management_is_definitively_unmanaged(management)


def materialized_sdd_clone(primary_workspace_dir: str | Path) -> Path | None:
    """Return the primary sidecar clone when its store was materialized."""

    return _materialized_sdd_clone(
        primary_workspace_dir,
        primary_workspace_resolver=get_primary_workspace_dir,
    )


def materialize_sdd_store(
    workspace_dir: str | Path,
    workspace_num: int,
    *,
    sdd_creation_authorized: bool | None = None,
    primary_workspace_resolver: PrimaryWorkspaceResolver | None = None,
) -> SddStore:
    """Materialize the provider-selected store or fail without a local fallback.

    Remote-backed stores require ``is_sase_managed: true`` in the target
    repository's ``sase.yml``. ``sdd_creation_authorized`` is the additional
    explicit-init guard: omitting it authorizes creation for a managed repo,
    while ``False`` still permits discovery but must prevent remote creation.
    """

    resolver = (
        get_primary_workspace_dir
        if primary_workspace_resolver is None
        else primary_workspace_resolver
    )
    return _materialize_store(
        workspace_dir,
        workspace_num,
        sdd_creation_authorized=sdd_creation_authorized,
        primary_workspace_resolver=resolver,
    )


def preflight_sdd_sidecar(
    workspace_dir: str | Path,
    workspace_num: int,
) -> SddSidecarPreflight:
    """Return authoritative, read-only provider discovery for explicit init."""

    return _preflight_sdd_sidecar(workspace_dir, workspace_num)


def create_and_materialize_sdd_store(
    workspace_dir: str | Path,
    workspace_num: int,
) -> SddInitOutcome:
    """Compatibility name for the unified provider-owned materialization path."""

    return _create_and_materialize_sdd_store(workspace_dir, workspace_num)


def ensure_workspace_sdd_clone(
    workspace_dir: str | Path,
    workspace_num: int,
    *,
    strict: bool = False,
) -> None:
    """Ensure a workspace-local clone, optionally failing the setup transaction."""

    _ensure_workspace_sdd_clone(
        workspace_dir,
        workspace_num,
        strict=strict,
        resolve_store=resolve_sdd_store,
        primary_workspace_resolver=get_primary_workspace_dir,
    )


def ensure_beads_sidecar_clone(
    workspace_dir: str | Path,
    workspace_num: int,
    *,
    fresh: bool = False,
) -> Path | None:
    """Materialize the recorded beads sidecar for one workspace, if present.

    ``fresh`` forces a remote integration even within the configured TTL.
    """

    return _ensure_beads_sidecar_clone(
        workspace_dir,
        workspace_num,
        fresh=fresh,
        primary_workspace_resolver=get_primary_workspace_dir,
    )


def ensure_sdd_kind_clone(
    workspace_dir: str | Path,
    workspace_num: int,
    kind: str,
    *,
    strict: bool = False,
    fresh: bool = False,
    on_demand: bool = False,
) -> Path:
    """Materialize and synchronize the sidecar clone backing *kind*.

    ``fresh`` forces a remote integration even within the configured TTL.
    """

    return _ensure_sdd_kind_clone(
        workspace_dir,
        workspace_num,
        kind,
        strict=strict,
        fresh=fresh,
        on_demand=on_demand,
        resolve_store=resolve_sdd_store,
        primary_workspace_resolver=get_primary_workspace_dir,
    )
