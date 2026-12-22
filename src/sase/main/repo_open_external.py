"""Resolution and atomic materialization for external repository opens."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sys
from typing import Protocol
import uuid

from sase._git_worktree import is_worktree_root, worktree_origin
from sase.core.clone_admission import CloneAdmission, admit_repo_clone
from sase.core.paths import sase_projects_dir
from sase.core.project_lifecycle_facade import list_project_records
from sase.core.project_lifecycle_wire import ProjectRecordWire, effective_project_name
from sase.external_repos import (
    ExternalRepoRef,
    ExternalRepoRefError,
    external_repo_clone_parts_from_name,
    parse_external_repo_ref,
)
from sase.linked_repos import external_repo_clone_dir
from sase.main._repo_open_markers import record_opened_checkout
from sase.main.repo_handler_common import (
    external_checkout_matches,
    record_belongs_to_host_project,
)
from sase.main.workspace_handler_context import ProjectContext
from sase.repo_inventory import RepoInventory
from sase.workspace_provider import clone_external_repo, get_external_repo_schemes


class ExternalRepoOpenError(ValueError):
    """Raised when an external repo cannot be resolved or materialized."""


class _CheckoutResolver(Protocol):
    """Resolve or materialize one host workspace checkout."""

    def __call__(
        self,
        ctx: ProjectContext,
        workspace_num: int,
        *,
        materialize: bool,
    ) -> str: ...


@dataclass(frozen=True)
class _ExternalRepoOpenResult:
    """Canonical identity and path for one successful external open."""

    canonical_name: str
    path: str


@dataclass(frozen=True)
class ExternalProjectReference:
    """Resolved registered-project source facts for external repo decisions."""

    canonical_name: str
    source_dir: str
    remote_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ExternalRepoTarget:
    canonical_name: str
    dest_dir: str
    project_source_dir: str | None = None
    provider_ref: ExternalRepoRef | None = None
    remote_urls: tuple[str, ...] = ()

    def matches(self, path: Path) -> bool:
        return external_checkout_matches(
            path, self.canonical_name, remote_urls=self.remote_urls
        )

    def require_contained(self) -> None:
        dest = Path(self.dest_dir)
        if dest.resolve() != dest:
            raise ExternalRepoOpenError(
                f"Refusing redirected external repo destination: {dest}"
            )


def open_external_repo(
    name: str,
    *,
    host_ctx: ProjectContext,
    workspace_num: int,
    inventory: RepoInventory,
    reason: str,
    resolve_checkout: _CheckoutResolver,
    project_reference: ExternalProjectReference | None = None,
) -> _ExternalRepoOpenResult:
    """Resolve, materialize, and marker-record an external repository."""

    host_checkout = _resolve_host_checkout(
        host_ctx,
        workspace_num,
        resolve_checkout=resolve_checkout,
        materialize=False,
    )
    target = _resolve_external_repo_target(
        name,
        host_ctx=host_ctx,
        host_checkout=host_checkout,
        inventory=inventory,
        project_reference=project_reference,
    )
    dest = Path(target.dest_dir)
    role = "registered" if target.project_source_dir is not None else "external"
    if target.provider_ref is not None and target.provider_ref.scheme == "gh":
        role = "github"
    try:
        target.require_contained()
        admission = admit_repo_clone(
            host_primary_dir=host_ctx.primary_workspace_dir,
            workspace_num=workspace_num,
            repo_role=role,
            auto_clone=False,
            resolve_target=lambda: dest,
            reusable=target.matches,
        )
        if admission is None or not admission.reuse:
            if (
                admission is not None
                and workspace_num > 1
                and not is_worktree_root(host_checkout)
            ):
                admission.check(Path(host_checkout))
            actual_host = _resolve_host_checkout(
                host_ctx,
                workspace_num,
                resolve_checkout=resolve_checkout,
                materialize=True,
            )
            if actual_host != host_checkout:
                target = _resolve_external_repo_target(
                    name,
                    host_ctx=host_ctx,
                    host_checkout=actual_host,
                    inventory=inventory,
                    project_reference=project_reference,
                )
        path = _materialize_external_repo(target, admission=admission)
    except (RuntimeError, ValueError, OSError) as exc:
        raise ExternalRepoOpenError(str(exc)) from exc
    if target.project_source_dir is not None:
        from sase.main._repo_open_external_sdd import provision_external_plans_sidecar

        provision_external_plans_sidecar(
            canonical_name=target.canonical_name,
            dest_dir=path,
            project_source_dir=target.project_source_dir,
        )
    record_opened_checkout(
        host_ctx,
        name=target.canonical_name,
        kind="external",
        path=path,
        workspace_num=workspace_num,
        reason=reason,
    )
    return _ExternalRepoOpenResult(target.canonical_name, path)


def _resolve_host_checkout(
    host_ctx: ProjectContext,
    workspace_num: int,
    *,
    resolve_checkout: _CheckoutResolver,
    materialize: bool,
) -> str:
    """Resolve the host checkout that owns the workspace-local clone tree."""

    try:
        with contextlib.redirect_stdout(sys.stderr):
            path = resolve_checkout(host_ctx, workspace_num, materialize=materialize)
    except (RuntimeError, ValueError) as exc:
        raise ExternalRepoOpenError(str(exc)) from exc
    return str(Path(path).expanduser().resolve(strict=False))


def _resolve_external_repo_target(
    name: str,
    *,
    host_ctx: ProjectContext,
    host_checkout: str,
    inventory: RepoInventory,
    project_reference: ExternalProjectReference | None = None,
) -> _ExternalRepoTarget:
    """Resolve tier 2 (registered project) then tier 3 (provider ref)."""

    requested = name.strip()
    if project_reference is None:
        project_reference = resolve_external_project_reference(
            requested,
            host_ctx=host_ctx,
        )
    if project_reference is not None:
        canonical_name = project_reference.canonical_name
        try:
            clone_parts = external_repo_clone_parts_from_name(canonical_name)
            dest_dir = external_repo_clone_dir(
                host_checkout,
                clone_parts[0],
                *clone_parts[1:],
            )
        except (ExternalRepoRefError, ValueError) as exc:
            raise ExternalRepoOpenError(
                f"Project '{canonical_name}' cannot be used as an external repo: {exc}"
            ) from exc
        return _ExternalRepoTarget(
            canonical_name=canonical_name,
            dest_dir=dest_dir,
            project_source_dir=project_reference.source_dir,
            remote_urls=project_reference.remote_urls,
        )

    try:
        provider_ref = parse_external_repo_ref(requested)
    except ExternalRepoRefError as exc:
        raise _unknown_repo_error(
            requested,
            host_ctx=host_ctx,
            inventory=inventory,
        ) from exc

    dest_dir = external_repo_clone_dir(
        host_checkout,
        *provider_ref.clone_parts,
    )
    return _ExternalRepoTarget(
        canonical_name=provider_ref.canonical_name,
        dest_dir=dest_dir,
        provider_ref=provider_ref,
    )


def resolve_external_project_reference(
    requested: str,
    *,
    host_ctx: ProjectContext,
) -> ExternalProjectReference | None:
    """Resolve one registered external project without preparing a clone."""

    project_record = _resolve_external_project_record(requested, host_ctx=host_ctx)
    if project_record is None:
        return None

    canonical_name = effective_project_name(project_record)
    source = (project_record.workspace_dir or "").strip()
    if not source or not Path(source).expanduser().is_dir():
        raise ExternalRepoOpenError(
            f"Project '{canonical_name}' has no available primary checkout."
        )
    source_dir = str(Path(source).expanduser().resolve(strict=False))
    origin = worktree_origin(source_dir)
    return ExternalProjectReference(
        canonical_name=canonical_name,
        source_dir=source_dir,
        remote_urls=(origin,) if origin else (),
    )


def _resolve_external_project_record(
    requested: str,
    *,
    host_ctx: ProjectContext,
) -> ProjectRecordWire | None:
    """Return one exact registered project match, excluding the host project."""

    try:
        records = list_project_records(
            sase_projects_dir(),
            "all",
            include_home=False,
            projects_only=True,
        )
    except Exception as exc:
        raise ExternalRepoOpenError(
            f"Unable to inspect registered SASE projects: {exc}"
        ) from exc
    matches = [
        record
        for record in records
        if requested
        in {
            record.project_name,
            effective_project_name(record),
            *record.aliases,
        }
        and not _project_record_is_host(record, host_ctx)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        candidates = ", ".join(
            sorted(effective_project_name(record) for record in matches)
        )
        raise ExternalRepoOpenError(
            f"Project name '{requested}' is ambiguous: {candidates}"
        )
    return None


def _project_record_is_host(
    record: ProjectRecordWire,
    host_ctx: ProjectContext,
) -> bool:
    source = (record.workspace_dir or "").strip()
    if source:
        record_path = Path(source).expanduser().resolve(strict=False)
        host_path = (
            Path(host_ctx.primary_workspace_dir).expanduser().resolve(strict=False)
        )
        if record_path == host_path:
            return True
    return host_ctx.project_name in {
        record.project_name,
        effective_project_name(record),
        *record.aliases,
    }


def _unknown_repo_error(
    requested: str,
    *,
    host_ctx: ProjectContext,
    inventory: RepoInventory,
) -> ExternalRepoOpenError:
    valid_names = sorted(
        {
            candidate
            for record in inventory.records
            if record_belongs_to_host_project(record, host_ctx)
            and record.kind != "external"
            for candidate in (record.name, record.slug)
            if candidate is not None
        }
        | {host_ctx.project_name}
    )
    candidates = ", ".join(valid_names) or "none"
    return ExternalRepoOpenError(
        f"Unknown repo '{requested}' for project '{host_ctx.project_name}'. "
        f"Valid repos: {candidates}. To open an external repo, use "
        "gh:owner/repo (or owner/repo)."
    )


def _materialize_external_repo(
    target: _ExternalRepoTarget, *, admission: CloneAdmission | None
) -> str:
    """Idempotently materialize *target* without cleaning a valid reopen."""

    dest = Path(target.dest_dir)
    target.require_contained()
    if target.matches(dest):
        path = str(dest.resolve(strict=False))
    else:
        if os.path.lexists(dest):
            raise ExternalRepoOpenError(
                "External repo destination is not a worktree with the expected origin: "
                f"{dest}"
            )

        if admission is not None:
            admission.check(dest)
        project_source_dir = target.project_source_dir
        if project_source_dir is not None:
            path = _atomic_external_clone(
                target,
                lambda temp: _clone_external_project(
                    project_source_dir, temp, admission
                ),
            )
        else:
            provider_ref = target.provider_ref
            if provider_ref is None:
                raise ExternalRepoOpenError("External repo target has no clone source.")
            path = _atomic_external_clone(
                target,
                lambda temp: _clone_provider_external(provider_ref, temp, admission),
            )

    from sase.workspace_provider.git_exclude import ensure_sase_git_info_excludes

    ensure_sase_git_info_excludes(path)
    return path


def _clone_external_project(
    source_dir: str, temp_dir: Path, admission: CloneAdmission | None
) -> None:
    """Clone a registered project's primary checkout into a staging path."""

    from sase._linked_repo_workspaces import refresh_clean_linked_checkout
    from sase.workspace_provider.utils import ensure_git_clone_at

    try:
        # A value above the primary range asks the shared helper to clone into
        # the caller-supplied path; the external identity remains host-scoped.
        ensure_git_clone_at(
            source_dir, 2, str(temp_dir), admission=admission, disable_auto_gc=True
        )
    except (OSError, RuntimeError) as exc:
        raise ExternalRepoOpenError(
            f"Unable to clone external project from {source_dir}: {exc}"
        ) from exc
    refresh_clean_linked_checkout(str(temp_dir))


def _clone_provider_external(
    provider_ref: ExternalRepoRef, temp_dir: Path, admission: CloneAdmission | None
) -> None:
    """Dispatch one provider-owned clone into a core-owned staging path."""

    try:
        schemes = get_external_repo_schemes()
    except Exception as exc:
        raise ExternalRepoOpenError(
            "Unable to load external repo providers. Install or upgrade the "
            f"matching provider plugin: {exc}"
        ) from exc
    if provider_ref.scheme not in schemes:
        raise _missing_external_provider_error(provider_ref.scheme, schemes)
    result = None
    if admission is not None:
        admission.check(temp_dir)
        from sase.workspace_provider.git_mirror import try_clone_provider_mirror

        result = try_clone_provider_mirror(provider_ref, temp_dir, admission)
    if result is None:
        try:
            result = clone_external_repo(
                provider_ref.scheme,
                provider_ref.ref,
                str(temp_dir),
            )
        except Exception as exc:
            raise ExternalRepoOpenError(str(exc)) from exc
    if result is None:
        raise _missing_external_provider_error(provider_ref.scheme, schemes)
    if result.canonical_name != provider_ref.canonical_name:
        raise ExternalRepoOpenError(
            "External repo provider returned canonical name "
            f"'{result.canonical_name}', expected '{provider_ref.canonical_name}'."
        )
    returned_dest = Path(result.dest_dir).expanduser().resolve(strict=False)
    if returned_dest != temp_dir.resolve(strict=False):
        raise ExternalRepoOpenError(
            "External repo provider cloned to an unexpected destination: "
            f"{returned_dest}"
        )


def _missing_external_provider_error(
    scheme: str,
    registered_schemes: set[str],
) -> ExternalRepoOpenError:
    registered = ", ".join(sorted(registered_schemes)) or "none"
    plugin_hint = "sase-github" if scheme == "gh" else "the matching provider plugin"
    return ExternalRepoOpenError(
        f"No workspace provider is registered for external repo scheme '{scheme}'. "
        f"Install or upgrade {plugin_hint}. Registered external schemes: {registered}."
    )


def _atomic_external_clone(
    target: _ExternalRepoTarget,
    clone_into: Callable[[Path], None],
) -> str:
    """Clone beside *dest* and atomically install a validated repository."""

    dest = Path(target.dest_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.parent / (f".{dest.name}.clone-tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        clone_into(temp)
        if not target.matches(temp):
            raise ExternalRepoOpenError(
                "External repo provider did not produce a worktree with the expected origin."
            )
        target.require_contained()
        if os.path.lexists(dest):
            if target.matches(dest):
                return str(dest)
            raise ExternalRepoOpenError(
                f"External repo destination appeared without the expected checkout: {dest}"
            )
        try:
            os.replace(temp, dest)
        except OSError:
            # A competing open can publish between the initial probe and rename.
            if target.matches(dest):
                return str(dest)
            raise
        return str(dest.resolve(strict=False))
    except ExternalRepoOpenError:
        raise
    except OSError as exc:
        raise ExternalRepoOpenError(
            f"Unable to install external repo at {dest}: {exc}"
        ) from exc
    finally:
        _remove_clone_staging_path(temp)


def _remove_clone_staging_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


__all__ = [
    "ExternalRepoOpenError",
    "ExternalProjectReference",
    "open_external_repo",
    "resolve_external_project_reference",
]
