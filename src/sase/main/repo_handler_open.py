"""Implementation and resolution helpers for ``sase repo open``."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import replace
import os
from pathlib import Path
import shlex
import sys
from typing import TYPE_CHECKING, Protocol

from sase.repo_inventory import (
    RepoInventory,
    RepoInventoryProjectNotFoundError,
    RepoKind,
    RepoRecord,
)
from sase.repo_open_log import append_repo_open_event, build_repo_open_event
from sase.workspace_provider.store import WorkspaceStore

from ._repo_open_markers import is_observed_checkout
from .repo_handler_common import (
    InventoryCollector,
    MarkerFinder,
    ProjectContextResolver,
    RepoMatchResolution,
    RepoOpenResolutionError,
    admit_configured_repo,
    clone_for_workspace,
)
from .workspace_handler_context import ConfigLoader, ProjectContext

if TYPE_CHECKING:
    from .repo_open_external import ExternalProjectReference


class _CheckoutResolver(Protocol):
    def __call__(
        self,
        ctx: ProjectContext,
        workspace_num: int,
        *,
        materialize: bool,
    ) -> str: ...


MatchRepo = Callable[..., RepoMatchResolution]
RecordRepoOpen = Callable[..., None]
ResolveWorkspaceNum = Callable[[ProjectContext, int | None], int]
TargetContext = Callable[[ProjectContext, RepoRecord], ProjectContext]

_LINKED_REDIRECT_REASONS = {
    "remote_identity",
    "external_project_path",
    "external_project_remote",
}


def handle_open_command(
    args: argparse.Namespace,
    *,
    collect_inventory: InventoryCollector,
    resolve_project_context: ProjectContextResolver,
    resolve_checkout: _CheckoutResolver,
    resolve_workspace_num: ResolveWorkspaceNum,
    match_repo: MatchRepo,
    target_context: TargetContext,
    record_repo_open: RecordRepoOpen,
) -> int:
    from .repo_open_external import (
        ExternalProjectReference,
        ExternalRepoOpenError,
        open_external_repo,
        resolve_external_project_reference,
    )
    from .workspace_handler_list import (
        normalize_repo_open_reason,
        prepare_opened_checkout,
    )

    try:
        reason = normalize_repo_open_reason(getattr(args, "reason", None))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    host_ctx = resolve_project_context(getattr(args, "project", None))
    try:
        workspace_num = resolve_workspace_num(
            host_ctx,
            getattr(args, "workspace", None),
        )
        inventory = collect_inventory(project=host_ctx.project_name)
        requested_repo = getattr(args, "repo", "")
        resolution = match_repo(
            requested_repo,
            host_ctx=host_ctx,
            inventory=inventory,
            workspace_num=workspace_num,
        )
    except (RepoInventoryProjectNotFoundError, RepoOpenResolutionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    project_reference: ExternalProjectReference | None = None
    repo = resolution.record
    if repo is None:
        try:
            project_reference = resolve_external_project_reference(
                requested_repo,
                host_ctx=host_ctx,
            )
        except ExternalRepoOpenError as exc:
            print(str(exc), file=sys.stderr)
            return 2

        if project_reference is not None:
            try:
                resolution = match_repo(
                    requested_repo,
                    host_ctx=host_ctx,
                    inventory=inventory,
                    workspace_num=workspace_num,
                    external_project=_external_project_payload(project_reference),
                )
            except RepoOpenResolutionError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            repo = resolution.record

    if repo is None:
        try:
            external = open_external_repo(
                requested_repo,
                host_ctx=host_ctx,
                workspace_num=workspace_num,
                inventory=inventory,
                reason=reason,
                resolve_checkout=resolve_checkout,
                project_reference=project_reference,
            )
        except ExternalRepoOpenError as exc:
            print(str(exc), file=sys.stderr)
            return 2

        record_repo_open(
            host_ctx=host_ctx,
            repo_name=external.canonical_name,
            repo_kind="external",
            workspace_num=workspace_num,
            path=external.path,
            reason=reason,
        )
        _maybe_print_agents_hint(
            external.path,
            repo_name=external.canonical_name,
            repo_kind="external",
            host_ctx=host_ctx,
        )
        print(external.path)
        return 0

    target_ctx = target_context(host_ctx, repo)
    if target_ctx.is_machine_scoped_repo:
        try:
            clone_for_workspace(repo, workspace_num)
        except RepoOpenResolutionError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    try:
        admission = admit_configured_repo(
            host_ctx,
            repo,
            workspace_num,
            lambda: resolve_checkout(target_ctx, workspace_num, materialize=False),
            inventory=inventory,
        )
        path = prepare_opened_checkout(
            replace(target_ctx, clone_admission=admission)
            if admission is not None
            else target_ctx,
            workspace_num,
            reason=reason,
            resolve_checkout=resolve_checkout,
            preparation="none",
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if path is None:
        return 1

    record_repo_open(
        host_ctx=host_ctx,
        repo_name=repo.name,
        repo_kind=repo.kind,
        workspace_num=workspace_num,
        path=path,
        reason=reason,
    )
    _print_linked_redirect_notice(
        resolution,
        repo=repo,
        host_ctx=host_ctx,
        path=path,
        observed=is_observed_checkout(
            target_ctx, kind="linked", path=path, workspace_num=workspace_num
        ),
    )
    _maybe_print_agents_hint(
        path,
        repo_name=repo.name,
        repo_kind=repo.kind,
        host_ctx=host_ctx,
    )
    print(path)
    return 0


def _external_project_payload(
    reference: ExternalProjectReference,
) -> dict[str, object]:
    return {
        "canonical_name": reference.canonical_name,
        "primary_path": reference.source_dir,
        "remote_urls": list(reference.remote_urls),
    }


def _print_linked_redirect_notice(
    resolution: RepoMatchResolution,
    *,
    repo: RepoRecord,
    host_ctx: ProjectContext,
    path: str,
    observed: bool,
) -> None:
    """Explain an automatic redirect to the configured linked checkout.

    An observed checkout already has its own note, which owns the advice about
    edits and about what to open instead.
    """
    if repo.kind != "linked" or resolution.match_reason not in _LINKED_REDIRECT_REASONS:
        return
    reason = _linked_redirect_reason_text(resolution.match_reason)
    purpose = " so edits and repo tracking use the project's linked repo"
    suggestion = f'sase repo open {shlex.quote(repo.name)} -r "<reason>"'
    advice = f" Next time, use `{suggestion}`."
    print(
        f"Info: {resolution.requested!r} matches linked repo {repo.name!r} "
        f"in project {host_ctx.project_name!r}. Opened its configured checkout "
        f"at {path}{'' if observed else purpose}; "
        f"{reason}.{'' if observed else advice}",
        file=sys.stderr,
    )
    if resolution.external_collision_paths:
        collision_paths = ", ".join(resolution.external_collision_paths)
        print(
            "Warning: An external checkout of this repo also exists at "
            f"{collision_paths}. It was left untouched. "
            f"{'Read from' if observed else 'Continue in'} the linked "
            "checkout printed on stdout; any work in the external copy remains there.",
            file=sys.stderr,
        )


def _maybe_print_agents_hint(
    path: str,
    *,
    repo_name: str,
    repo_kind: RepoKind,
    host_ctx: ProjectContext,
) -> None:
    """Name an opened repo's AGENTS.md, and how to read its reference memory.

    Stdout stays exactly the path; the hint goes to stderr so scripts that
    capture stdout keep working. The caller's own checkout gets no hint: its
    instructions already arrived at launch.
    """
    root = Path(path)
    try:
        if _is_own_checkout(root, repo_kind=repo_kind, host_ctx=host_ctx):
            return
        if not (root / "AGENTS.md").is_file():
            return
        has_memory = _has_project_memory(root)
    except OSError:
        return

    print(
        f"Read {path}/AGENTS.md now, before reading or editing other files. "
        "It may not be loaded automatically.",
        file=sys.stderr,
    )
    if not has_memory:
        return
    project_name = _verified_memory_project(repo_name, root)
    if project_name is not None:
        label = project_name
        command = f'sase memory read -p {shlex.quote(project_name)} <note> -r "<why>"'
    else:
        label = repo_name
        command = f'(cd {shlex.quote(path)} && sase memory read <note> -r "<why>")'
    print(f"For {label}'s reference notes, run `{command}`.", file=sys.stderr)


def _is_own_checkout(
    root: Path, *, repo_kind: RepoKind, host_ctx: ProjectContext
) -> bool:
    """Whether *root* is the host's primary checkout or the caller's own clone.

    The working-directory test applies only to ``primary`` opens, so a linked
    checkout keeps its hint even when the command runs from inside it.
    """
    resolved = root.resolve(strict=False)
    if resolved == Path(host_ctx.primary_workspace_dir).resolve(strict=False):
        return True
    return repo_kind == "primary" and Path.cwd().resolve(strict=False).is_relative_to(
        resolved
    )


def _has_project_memory(root: Path) -> bool:
    """Whether *root* has canonical memory, ignoring a legacy ``memory/``.

    Unrelated repos can have a top-level ``memory/`` that SASE does not own.
    """
    from sase.memory.paths import CANONICAL_MEMORY_RELATIVE_ROOT

    return (root / CANONICAL_MEMORY_RELATIVE_ROOT).is_dir()


def _verified_memory_project(repo_name: str, opened_root: Path) -> str | None:
    """Return the ``sase memory read -p`` name for *opened_root*, if verified.

    ``-p`` resolves only enabled registered projects and accepts an
    ``owner/repo`` ref by basename, so a resolved name counts only when its
    checkout has memory and shares the opened checkout's origin. Any failure
    means "not verified": a hint must never fail an open.
    """
    from sase._git_remote import git_remotes_match
    from sase._git_worktree import worktree_origin
    from sase.memory.cli_common import resolve_memory_cli_project

    try:
        project = resolve_memory_cli_project(repo_name)
        if project is None or not _has_project_memory(project.project_root):
            return None
        opened_origin = worktree_origin(opened_root)
        project_origin = worktree_origin(project.project_root)
        if opened_origin is None or project_origin is None:
            return None
        if not git_remotes_match(opened_origin, project_origin):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return project.project_name


def _linked_redirect_reason_text(match_reason: str | None) -> str:
    if match_reason == "external_project_path":
        return "the registered project's primary checkout is that linked repo"
    if match_reason == "external_project_remote":
        return "the registered project's primary checkout has the same supported remote identity"
    return "the requested reference has the same supported remote identity"


def resolve_open_workspace_num(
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

    cwd_path = (cwd or Path.cwd()).resolve(strict=False)
    found = find_marker(str(cwd_path))
    if found is not None:
        _, marker = found
        marker_primary = Path(marker.primary_workspace_dir).resolve(strict=False)
        host_primary = Path(host_ctx.primary_workspace_dir).resolve(strict=False)
        if marker_primary != host_primary:
            raise RepoOpenResolutionError(
                "Current directory belongs to a different project's workspace; "
                "pass -w/--workspace."
            )
        if marker.workspace_num < 0:
            raise RepoOpenResolutionError(
                f"workspace marker has invalid number {marker.workspace_num}"
            )
        return marker.workspace_num

    host_primary = Path(host_ctx.primary_workspace_dir).resolve(strict=False)
    if cwd_path.is_relative_to(host_primary):
        return 0
    raise RepoOpenResolutionError(
        "Unable to infer workspace from current directory; pass -w/--workspace."
    )


def repo_target_context(
    host_ctx: ProjectContext,
    repo: RepoRecord,
    *,
    load_config: ConfigLoader,
) -> ProjectContext:
    from sase._linked_repo_config import HIDDEN_SIDECAR_ROLES

    if repo.kind == "primary":
        return host_ctx
    primary_clone = repo.clone_for_workspace(0)
    primary_dir = primary_clone.path if primary_clone is not None else repo.path
    return ProjectContext(
        project_name=repo.name,
        project_file=host_ctx.project_file,
        primary_workspace_dir=primary_dir,
        store=WorkspaceStore(primary_dir, config=load_config()),
        is_sibling=True,
        is_configured_linked_repo=True,
        is_machine_scoped_repo=(
            repo.kind == "sidecar" and repo.name in HIDDEN_SIDECAR_ROLES
        ),
        linked_host_primary_workspace_dir=host_ctx.primary_workspace_dir,
        linked_repo_remote_url=repo.remote_url,
    )


def record_repo_open(
    *,
    host_ctx: ProjectContext,
    repo_name: str,
    repo_kind: RepoKind,
    workspace_num: int,
    path: str,
    reason: str,
) -> None:
    try:
        event = build_repo_open_event(
            project=host_ctx.project_name,
            repo=repo_name,
            repo_kind=repo_kind,
            workspace_num=workspace_num,
            path=path,
            reason=reason,
            cwd=Path(os.getcwd()),
        )
        append_repo_open_event(event)
    except Exception as exc:
        print(f"Warning: unable to record repo open: {exc}", file=sys.stderr)
