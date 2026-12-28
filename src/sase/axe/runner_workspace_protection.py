"""Sidecar protection, agents-sync guard, and launch-time repo setup."""

import contextlib
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING

from sase.axe.runner_workspace_beads import protect_workspace_bead_stores
from sase.axe.runner_workspace_sidecar import protect_sidecar_repos

if TYPE_CHECKING:
    from sase.axe.runner_workspace_errors import WorkspacePreparationError


def _agents_sidecar_clone_root(workspace_dir: str | Path) -> Path | None:
    """Return *workspace_dir* when it is the machine-shared agents sidecar clone.

    The agents sidecar lives at one stable machine-level path per project
    (``~/.sase/projects/<key>/repos/agents``) that every numbered workspace
    shares, unlike the per-workspace sidecar clones under ``sase/repos/``.
    """

    from sase.core.paths import sase_projects_dir
    from sase.sdd.store import AGENTS_SIDECAR_ROLE

    path = Path(workspace_dir).expanduser().resolve(strict=False)
    if path.name != AGENTS_SIDECAR_ROLE or path.parent.name != "repos":
        return None
    try:
        projects_root = Path(sase_projects_dir()).expanduser().resolve(strict=False)
    except Exception:  # noqa: BLE001 - path resolution must not break preparation.
        return None
    if path.parent.parent.parent != projects_root:
        return None
    return path if (path / ".git").exists() else None


@contextlib.contextmanager
def agents_sidecar_sync_guard(workspace_dir: str) -> Generator[bool, None, None]:
    """Hold the agents sync lock while preparing the shared agents sidecar.

    ``prepare_workspace`` runs ``git reset --hard HEAD``, ``git clean -fd``, and
    a checkout. Against the shared agents clone those steps race agents sync,
    which stages a whole regenerated payload in the worktree before committing
    it: a reset that rewrites a dirty tracked file unlinks it before recreating
    it, and a publication pass reading the owner manifest inside that window
    sees no file and republishes from an empty manifest, silently truncating it.
    Every agents-sync mutator already serializes on ``sase-agents-sync.lock``,
    so preparation takes the same lock instead of cleaning underneath one.

    Yields ``True`` for any other workspace, which needs no coordination.
    """

    repo = _agents_sidecar_clone_root(workspace_dir)
    if repo is None:
        yield True
        return

    from sase.agents_sync.git import run_git
    from sase.agents_sync.git_sync_ops import (
        agents_git_dir,
        bounded_agents_lock,
        configured_agents_lock_timeout,
    )

    lock_path = agents_git_dir(repo, run_git) / "sase-agents-sync.lock"
    with bounded_agents_lock(lock_path, configured_agents_lock_timeout()) as acquired:
        yield acquired


def protect_unpushed_sidecar_commits(
    workspace_dir: str,
    *,
    evicting: bool = False,
    workspace_num: int = 1,
) -> bool:
    """Publish or rescue local sidecar commits before workspace preparation resets.

    Every direct sidecar clone under ``sase/repos/<role>`` is checked. Bead
    stores keep the specialized semantic-sync path, while other sidecar roles
    use a cheap upstream-ahead probe and direct push. When *evicting*, the
    caller is about to destroy the clones that hold the only copies, so
    unpublishable state is rescued to the durable rescue store outside the
    workspace and eviction always proceeds instead of failing the launch.
    """
    workspace_root = Path(workspace_dir).expanduser().resolve()
    beads_ok, handled_bead_roots = protect_workspace_bead_stores(
        workspace_root,
        evicting=evicting,
        workspace_num=workspace_num,
    )
    sidecar_ok = protect_sidecar_repos(
        workspace_root,
        evicting=evicting,
        workspace_num=workspace_num,
        skip_roots=handled_bead_roots,
    )
    return beads_ok and sidecar_ok


def rescue_sidecars_before_eviction(
    workspace_dir: str, *, workspace_num: int = 1
) -> bool:
    """Publish-or-rescue every sidecar clone before its checkout is destroyed.

    Eviction-mode protection: unpublishable state is rescued to the durable
    rescue store outside the workspace (or loudly warned about) and eviction
    always proceeds instead of failing the launch. Used by last-resort
    workspace re-creation, which is about to move the whole checkout aside.
    """
    return protect_unpushed_sidecar_commits(
        workspace_dir, evicting=True, workspace_num=workspace_num
    )


def rescue_repo_clones_before_eviction(
    workspace_dir: str | Path,
    workspace_num: int,
    *,
    reason: str = "launch-time eviction of linked or external repo clone",
) -> None:
    """Best-effort rescue of linked and external clones before eviction.

    These clones are deliberately excluded from sidecar publication. Their
    local-only commits and worktree changes must be copied to the durable
    rescue store before the launch or checkout lifecycle removes them.
    """
    import logging

    from sase._linked_repo_paths import (
        EXTERNAL_REPO_CLONES_SUBDIR,
        LINKED_REPO_CLONES_SUBDIR,
    )
    from sase.workspace_provider.rescue import rescue_git_repo

    logger = logging.getLogger(__name__)
    workspace_root = Path(workspace_dir).expanduser().resolve(strict=False)
    linked_root = workspace_root.joinpath(*LINKED_REPO_CLONES_SUBDIR)
    external_root = workspace_root.joinpath(*EXTERNAL_REPO_CLONES_SUBDIR)

    clones: list[tuple[Path, str]] = []
    if linked_root.is_dir():
        try:
            for clone in sorted(linked_root.iterdir(), key=lambda path: path.name):
                if (
                    clone.is_dir()
                    and not clone.is_symlink()
                    and (clone / ".git").exists()
                ):
                    clones.append((clone, f"linked-{clone.name}"))
        except OSError:
            logger.warning(
                "Unable to enumerate linked repo clones under %s",
                linked_root,
                exc_info=True,
            )

    # External clone layouts have varying depth. Stop at the checkout so
    # nested repositories inside a clone are never treated as separate
    # eviction targets.
    pending = [external_root] if external_root.is_dir() else []
    while pending:
        parent = pending.pop()
        try:
            children = sorted(
                (
                    child
                    for child in parent.iterdir()
                    if child.is_dir() and not child.is_symlink()
                ),
                key=lambda path: path.name,
                reverse=True,
            )
        except OSError:
            logger.warning(
                "Unable to enumerate external repo clones under %s",
                parent,
                exc_info=True,
            )
            continue
        for child in children:
            if (child / ".git").exists():
                relative = child.relative_to(external_root).as_posix()
                clones.append((child, f"external-{relative}"))
            else:
                pending.append(child)

    for clone, label in sorted(clones, key=lambda item: str(item[0])):
        try:
            rescue_git_repo(
                clone,
                workspace_dir=workspace_root,
                workspace_num=workspace_num,
                label=label,
                reason=reason,
                include_worktree=True,
            )
        except Exception:  # noqa: BLE001 - rescue never blocks eviction.
            logger.warning(
                "Workspace rescue failed for linked or external clone %s; "
                "proceeding with eviction",
                clone,
                exc_info=True,
            )


def prepare_launch_workspace_repos(
    workspace_dir: str,
    workspace_num: int,
    *,
    project: str | None = None,
) -> frozenset[str]:
    """Evict launch-scoped repos and strictly recreate required sidecars.

    The returned paths identify sidecars proven to have been freshly cloned by
    this launch, so later linked-repo setup can reuse them without another
    materialization or synchronization pass.

    Launch-time sidecar protection publishes once, rescues unpublishable
    state to the durable rescue store outside the workspace, and always
    proceeds with eviction: leftover state from an earlier run never fails a
    new launch.
    """
    from sase.axe.runner_workspace_errors import WorkspacePreparationError
    from sase.linked_repos import clear_workspace_repos
    from sase.workspace_provider.snapshot import (
        NestedPreservationError,
        PreservationError,
        format_preservation_locations,
        preserve_nested_repositories,
    )

    project_name = _project_name_for_workspace(workspace_dir, project)

    # Only numbered workspaces evict sidecars; the primary checkout's clones
    # survive ``clear_workspace_repos`` untouched.
    if workspace_num > 1:
        try:
            nested = preserve_nested_repositories(
                workspace_dir,
                workspace_dir=workspace_dir,
                workspace_num=workspace_num,
                reason="launch-time eviction: nested repository preservation",
            )
        except NestedPreservationError as exc:
            loc = format_preservation_locations(exc.locations)
            detail = (
                "verified nested preservation failed before launch eviction: "
                f"{exc}{loc}"
            )
            raise quarantine_preparation_error(
                detail,
                workspace_dir=workspace_dir,
                workspace_num=workspace_num,
                project=project_name,
                affected_repo=exc.nested_root or _workspace_repos_dir(workspace_dir),
                dirty_paths=exc.dirty_paths,
            ) from exc
        except PreservationError as exc:
            detail = (
                f"verified nested preservation failed before launch eviction: {exc}"
            )
            raise quarantine_preparation_error(
                detail,
                workspace_dir=workspace_dir,
                workspace_num=workspace_num,
                project=project_name,
                affected_repo=_workspace_repos_dir(workspace_dir),
                dirty_paths=(),
            ) from exc
        if nested.locations:
            print(f"Verified nested preservation: {', '.join(nested.locations)}")
        _clear_slot_refusal(project_name, workspace_num)
        protect_unpushed_sidecar_commits(
            workspace_dir, evicting=True, workspace_num=workspace_num
        )
        rescue_repo_clones_before_eviction(
            workspace_dir,
            workspace_num,
            reason="launch-time eviction of linked or external repo clone",
        )

    clear_workspace_repos(
        workspace_dir,
        workspace_num,
        nested_already_preserved=workspace_num > 1,
    )

    from sase.sdd._paths import get_primary_workspace_dir
    from sase.sdd._store_records import is_materialized_record, read_sdd_store_record
    from sase.sdd.store import auto_connect_sdd_store, ensure_workspace_sdd_clone

    primary = Path(get_primary_workspace_dir(workspace_dir, workspace_num))
    already_connected = is_materialized_record(read_sdd_store_record(primary))
    if auto_connect_sdd_store(workspace_dir, workspace_num) and not already_connected:
        print("Connected existing SDD sidecars for first use on this machine")

    ensure_workspace_sdd_clone(
        workspace_dir,
        workspace_num,
        strict=workspace_num > 1,
    )

    if workspace_num <= 1:
        return frozenset()
    plans = Path(workspace_dir).expanduser() / "sase" / "repos" / "plans"
    if not (plans / ".git").is_dir():
        return frozenset()
    return frozenset({str(plans.resolve())})


def _project_name_for_workspace(
    workspace_dir: str,
    project: str | None,
) -> str:
    if project and project.strip():
        return project.strip()
    try:
        from sase.workspace_provider.marker import find_marker_from_cwd, read_marker

        marker = read_marker(str(Path(workspace_dir).expanduser()))
        if marker is None:
            found = find_marker_from_cwd(str(Path(workspace_dir).expanduser()))
            marker = found[1] if found is not None else None
    except Exception:  # noqa: BLE001 - identity is best-effort for quarantine.
        marker = None
    if marker is not None and marker.project_name:
        return marker.project_name
    return Path(workspace_dir).name or "workspace"


def _clear_slot_refusal(project: str, workspace_num: int) -> None:
    try:
        from sase.workspace_provider.slot_refusal import clear_refusal

        clear_refusal(project, workspace_num)
    except Exception:  # noqa: BLE001 - clearing must not fail a successful launch.
        pass


def _workspace_repos_dir(workspace_dir: str) -> str:
    return str(Path(workspace_dir).expanduser() / "sase" / "repos")


def quarantine_preparation_error(
    detail: str,
    *,
    workspace_dir: str,
    workspace_num: int,
    project: str,
    affected_repo: str,
    dirty_paths: tuple[str, ...] | None = None,
    step: str = "sidecar-protection",
) -> "WorkspacePreparationError":
    """Record a standing refusal for the slot and return the error to raise.

    *project* is the storage key the allocator uses. *affected_repo* is the
    checkout whose contents could not be saved; the refusal stands while it is
    dirty. Its dirty paths are read when *dirty_paths* is ``None``.
    """
    from sase.axe.runner_workspace_errors import WorkspacePreparationError
    from sase.workspace_provider.slot_refusal import (
        format_actionable_message,
        record_slot_refusal,
    )

    try:
        record = record_slot_refusal(
            project=project,
            workspace_num=workspace_num,
            nested_repo=affected_repo,
            reason=detail,
            dirty_paths=dirty_paths,
        )
        message = f"{format_actionable_message(record)} ({detail})"
    except Exception:  # noqa: BLE001 - recording must not hide the refusal.
        message = detail
    return WorkspacePreparationError(
        message,
        step=step,
        workspace_dir=str(workspace_dir),
        reclone_eligible=False,
    )


__all__ = [
    "agents_sidecar_sync_guard",
    "protect_unpushed_sidecar_commits",
    "prepare_launch_workspace_repos",
    "quarantine_preparation_error",
    "rescue_repo_clones_before_eviction",
    "rescue_sidecars_before_eviction",
]
