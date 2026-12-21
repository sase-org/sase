"""Workspace cleanup and materialization for linked repositories."""

from __future__ import annotations

from collections.abc import Sequence
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
import uuid

from sase._git_remote import git_remotes_match
from sase._git_worktree import is_worktree_root, require_worktree_root, worktree_origin
from sase.core.clone_admission import CloneAdmission
from sase.detach_scope import detach_scope
from sase._linked_repo_config import normalize_path
from sase._linked_repo_paths import (
    LINKED_REPO_CLONES_SUBDIR,
    SIDECAR_REPO_CLONES_SUBDIR,
    linked_repo_clone_dir,
    sidecar_repo_clone_dir,
)
from sase.git_lock_retry import run_with_git_lock_retry

# Only numbered research sidecars use the Git mirror cache (sase-21s.5).
_RESEARCH_SIDECAR_ROLE = "research"


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


_DELETE_PATHS_SCRIPT = """
from pathlib import Path
import shutil
import sys

for raw_path in sys.argv[1:]:
    path = Path(raw_path)
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass
"""


def _delete_paths_in_background(paths: Sequence[Path]) -> None:
    """Best-effort delete *paths* outside the workspace-prep critical path."""

    if not paths:
        return
    argv = [
        sys.executable,
        "-c",
        _DELETE_PATHS_SCRIPT,
        *(str(path) for path in paths),
    ]
    try:
        kwargs: dict[str, Any]
        if os.name == "nt":
            kwargs = {
                "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            }
        else:
            # Escape the agent scope so a scope sweep never kills the delete
            # mid-run and leaks ``*.sase-reclone-trash-*`` clones.
            launch = detach_scope(
                argv,
                description="SASE trash background delete",
                unit_prefix="sase-trash-delete",
            )
            argv = launch.argv
            kwargs = {"start_new_session": launch.start_new_session}
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            **kwargs,
        )
    except OSError:
        for path in paths:
            _remove_path(path)


def move_aside_for_background_delete(
    path: str | Path, *, tag: str = "sase-trash"
) -> Path | None:
    """Rename *path* to a unique sibling and delete it in the background.

    The same-parent rename keeps the move O(1) on one filesystem; the trash
    sibling is removed outside the caller's critical path. Returns the trash
    path, or ``None`` when *path* does not exist. Raises ``OSError`` when the
    rename fails so the caller can fall back to a synchronous delete or fail.
    """
    target = Path(path)
    if not os.path.lexists(target):
        return None
    trashed = target.parent / f"{target.name}.{tag}-{uuid.uuid4().hex[:12]}"
    os.rename(target, trashed)
    _delete_paths_in_background([trashed])
    return trashed


def clear_workspace_repos(
    workspace_dir: str | Path,
    workspace_num: int,
    *,
    nested_already_preserved: bool = False,
) -> None:
    """Remove launch-scoped repositories from a numbered host workspace."""

    if workspace_num <= 1:
        return

    workspace = Path(workspace_dir)
    repos_root = workspace.joinpath(*SIDECAR_REPO_CLONES_SUBDIR)
    trash_root = workspace / ".sase" / "trash"
    stale_trash = (
        list(trash_root.iterdir())
        if trash_root.is_dir() and not trash_root.is_symlink()
        else []
    )

    if not os.path.lexists(repos_root):
        _delete_paths_in_background(stale_trash)
        return

    if not repos_root.is_dir() or repos_root.is_symlink():
        _remove_path(repos_root)
        _delete_paths_in_background(stale_trash)
        return

    if not nested_already_preserved:
        # The normal launch path captures nested repos before reaching this
        # boundary. Keep direct callers safe too; a clean parent tree says
        # nothing about work stored in one of its linked clones.
        from sase.workspace_provider.snapshot import (
            NestedPreservationError,
            PreservationError,
            format_preservation_locations,
            preserve_nested_repositories,
        )

        try:
            nested = preserve_nested_repositories(
                workspace,
                workspace_dir=workspace,
                workspace_num=workspace_num,
                reason="linked repository cleanup: nested repository preservation",
            )
        except NestedPreservationError as exc:
            locations = format_preservation_locations(exc.locations)
            raise RuntimeError(
                "refusing to remove linked repository clones without complete "
                f"verified preservation: {exc}{locations}"
            ) from exc
        except PreservationError as exc:
            raise RuntimeError(
                "refusing to remove linked repository clones without complete "
                f"verified preservation: {exc}"
            ) from exc
        if nested.locations:
            print(f"Verified nested preservation: {', '.join(nested.locations)}")

    trash_root.mkdir(parents=True, exist_ok=True)
    trashed_repos = trash_root / f"repos-{uuid.uuid4().hex}"
    os.rename(repos_root, trashed_repos)
    _delete_paths_in_background([*stale_trash, trashed_repos])


def _linked_repo_clone_location(
    workspace_dir: str | Path,
) -> tuple[Path, str, bool] | None:
    """Return ``(host_checkout, name, is_sidecar)`` for a known layout."""

    path = Path(workspace_dir).expanduser().resolve(strict=False)
    layouts = (
        (LINKED_REPO_CLONES_SUBDIR, False),
        (SIDECAR_REPO_CLONES_SUBDIR, True),
    )
    for subdir, is_sidecar in layouts:
        parent_parts = path.parent.parts
        if len(parent_parts) < len(subdir):
            continue
        if tuple(parent_parts[-len(subdir) :]) != subdir:
            continue
        host_checkout = path.parent
        for _ in subdir:
            host_checkout = host_checkout.parent
        return host_checkout, path.name, is_sidecar
    return None


def _sase_repos_root(workspace_dir: str | Path) -> Path | None:
    """Return the ``sase/repos`` ancestor of *workspace_dir*, if any."""

    parts = Path(workspace_dir).expanduser().resolve(strict=False).parts
    for index, part in enumerate(parts[:-1]):
        if part == "sase" and parts[index + 1] == "repos":
            return Path(*parts[: index + 2])
    return None


def _require_under_sase_repos(target: str | Path, root: str | Path) -> None:
    """Refuse *target* unless it resolves strictly under *root*."""

    resolved_target = Path(target).expanduser().resolve(strict=False)
    resolved_root = Path(root).expanduser().resolve(strict=False)
    if resolved_target == resolved_root or not resolved_target.is_relative_to(
        resolved_root
    ):
        raise RuntimeError(
            "refusing to materialize a linked or sidecar clone outside "
            f"{str(resolved_root)!r}: {str(resolved_target)!r}"
        )


def linked_checkout_reusable(
    target: Path,
    expected_remote_url: str | None,
    workspace_num: int,
    *,
    primary_dir: str | None = None,
) -> bool:
    """Match the clone branches without refreshing, repairing or updating the index."""
    if target.is_symlink():
        raise RuntimeError(f"Refusing redirected linked checkout at {target}")
    if not target.is_dir():
        return False
    if workspace_num > 1 and _sase_repos_root(target) is None:
        raise RuntimeError(
            f"Refusing to reuse a numbered checkout outside sase/repos/: {target}"
        )
    if expected_remote_url or workspace_num > 1:
        expected = expected_remote_url or (
            worktree_origin(primary_dir) if primary_dir else None
        )
        origin = worktree_origin(target)
        if not expected or not origin or not git_remotes_match(origin, expected):
            return False
        if expected_remote_url:
            return True
    elif not is_worktree_root(target):
        return False
    try:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "status",
                "--porcelain",
                "--untracked-files=no",
            ],
            cwd=target,
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def materialize_linked_repo_workspace(
    *,
    primary_dir: str,
    workspace_dir: str,
    workspace_num: int,
    expected_remote_url: str | None = None,
    admission: CloneAdmission | None = None,
) -> str:
    """Clone a host-scoped linked workspace and initialize its SDD sidecar."""

    from sase.workspace_provider.utils import ensure_git_clone_at

    location = _linked_repo_clone_location(workspace_dir)
    require_under: str | None = None
    if location is not None:
        host_checkout, name, is_sidecar = location
        if is_sidecar:
            workspace_dir = sidecar_repo_clone_dir(host_checkout, name)
        else:
            workspace_dir = linked_repo_clone_dir(host_checkout, name)
        require_under = str(Path(host_checkout).joinpath(*SIDECAR_REPO_CLONES_SUBDIR))
    elif workspace_num > 1:
        inferred = _sase_repos_root(workspace_dir)
        if inferred is None:
            raise RuntimeError(
                "refusing to materialize a linked or sidecar clone that is "
                f"not under sase/repos/: {workspace_dir!r}"
            )
        require_under = str(inferred)
        _require_under_sase_repos(workspace_dir, inferred)

    if admission is not None and linked_checkout_reusable(
        Path(workspace_dir), expected_remote_url, workspace_num, primary_dir=primary_dir
    ):
        # A seed or a concurrent winner may already be ready.
        return workspace_dir

    if expected_remote_url:
        if require_under is not None:
            _require_under_sase_repos(workspace_dir, require_under)
        checkout_dir = _materialize_remote_identified_sidecar(
            primary_dir=primary_dir,
            workspace_dir=workspace_dir,
            workspace_num=workspace_num,
            expected_remote_url=expected_remote_url,
            admission=admission,
            git_mirror=location is not None
            and location[2]
            and location[1] == _RESEARCH_SIDECAR_ROLE,
        )
    else:
        checkout_dir = ensure_git_clone_at(
            primary_dir,
            workspace_num,
            workspace_dir,
            require_under=require_under,
            disable_auto_gc=admission is not None,
            admission=admission,
        )
    from sase.workspace_provider.git_exclude import ensure_sase_git_info_excludes

    require_worktree_root(checkout_dir)
    ensure_sase_git_info_excludes(checkout_dir)
    refreshed = refresh_clean_linked_checkout(checkout_dir)
    if refreshed:
        print(f"[linked-repos] {refreshed}", file=sys.stderr)
    require_worktree_root(checkout_dir)
    try:
        from sase.sdd.store import ensure_workspace_sdd_clone

        ensure_workspace_sdd_clone(checkout_dir, workspace_num)
    except Exception:
        pass
    return normalize_path(checkout_dir)


def refresh_clean_linked_checkout(checkout_dir: str) -> str | None:
    """Fetch origin and fast-forward a clean checkout that is strictly behind.

    Linked-repo workspace clones, sidecar auto-sync, and newly created
    external project clones use this helper after ``ensure_git_clone_at``.
    Existing auto-clone workspaces and a valid ``sase repo open`` reopen reuse
    the checkout without updating HEAD, so a clean ``master``/``main`` can sit
    behind ``origin`` while ``just install-venv`` rebuilds from that stale
    source. This only fast-forwards; dirty, detached, diverged, or
    fetch/merge failures leave the tree unchanged.
    """

    from sase.version._git import (
        classify_git_upstream,
        fetch_git_upstream,
        merge_git_ff_only,
    )

    path = Path(checkout_dir).expanduser()
    if not is_worktree_root(path):
        return None
    try:
        status = classify_git_upstream(path)
    except (
        FileNotFoundError,
        OSError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ):
        return None
    if status.dirty or status.detached or not status.has_upstream:
        return None
    try:
        fetch_git_upstream(status)
        status = classify_git_upstream(path)
    except (
        FileNotFoundError,
        OSError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ):
        return None
    if (
        status.dirty
        or status.detached
        or not status.strictly_behind
        or status.upstream is None
    ):
        return None
    try:
        merge_git_ff_only(path, status.upstream)
    except (
        FileNotFoundError,
        OSError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ):
        return None
    return f"fast-forwarded {path} to {status.upstream}"


def _materialize_remote_identified_sidecar(
    *,
    primary_dir: str,
    workspace_dir: str,
    workspace_num: int,
    expected_remote_url: str,
    admission: CloneAdmission | None = None,
    git_mirror: bool = False,
) -> str:
    """Materialize a sidecar, replacing stale clones of another remote.

    ``git_mirror`` marks a numbered research sidecar. Its new clone may come
    from the per-host Git mirror cache; the durable primary never does.
    """

    target = Path(workspace_dir).expanduser()
    if admission is not None and not linked_checkout_reusable(
        target, expected_remote_url, workspace_num
    ):
        from sase.sdd._store_clone_transaction import CLONE_STAGE_CONTAINER_NAME

        admission.check(target, target.parent / CLONE_STAGE_CONTAINER_NAME)
    if os.path.lexists(target) and not is_worktree_root(target):
        if target.is_dir() and not target.is_symlink() and not any(target.iterdir()):
            target.rmdir()
        else:
            require_worktree_root(target)
    if target.is_dir():
        origin = worktree_origin(target)
        if origin is not None and git_remotes_match(origin, expected_remote_url):
            _set_clone_origin(target, origin, expected_remote_url)
            return str(target)
        if origin is None:
            from sase.workspace_provider._utils_git import (
                add_origin_remote,
                is_origin_missing,
                non_interactive_git_env,
            )

            if is_origin_missing(str(target)):
                result = add_origin_remote(str(target), expected_remote_url)
                if result.returncode != 0:
                    detail = result.stderr.strip() or result.stdout.strip()
                    raise RuntimeError(
                        f"could not restore missing sidecar origin at {target}: "
                        f"{detail or 'unknown error'}"
                    )
                try:
                    fetched, _outcome = run_with_git_lock_retry(
                        lambda: subprocess.run(
                            ["git", "fetch", "origin"],
                            cwd=target,
                            capture_output=True,
                            text=True,
                            check=False,
                            env=non_interactive_git_env(),
                            stdin=subprocess.DEVNULL,
                        ),
                        cwd=target,
                    )
                except Exception:
                    fetched = None
                if fetched is not None and fetched.returncode != 0:
                    detail = fetched.stderr.strip() or fetched.stdout.strip()
                    print(
                        f"[linked-repos] restored sidecar origin at {target}, "
                        f"but fetch failed: {detail or 'unknown error'}",
                        file=sys.stderr,
                    )
                return str(target)
            raise RuntimeError(
                f"could not verify whether sidecar origin is missing at {target}; "
                "refusing to replace the checkout"
            )

    if os.path.lexists(target):
        if not (target / ".git").is_dir():
            raise RuntimeError(
                f"Sidecar path at {target} is not a Git clone; refusing to "
                "replace it during remote cutover"
            )
        clean = _git_worktree_is_clean(target)
        if clean is not True:
            detail = "has local changes" if clean is False else "could not be inspected"
            raise RuntimeError(
                f"Sidecar clone at {target} {detail}; refusing to replace "
                "it during remote cutover"
            )

    if workspace_num <= 1:
        from sase.sdd._store_link import ensure_sidecar_sdd_clone

        ensure_sidecar_sdd_clone(
            target, expected_remote_url, strict=True, admission=admission
        )
        return str(target)

    if os.path.lexists(target):
        if admission is not None:
            # Stage first: even a refusal on the last network retry must
            # leave the old checkout in place and its local work intact.
            from sase.sdd._store_clone_ops import staged_sdd_clone_replacement

            with staged_sdd_clone_replacement(
                target,
                None,
                expected_remote_url,
                reference_repo=Path(primary_dir),
                admission=admission,
                git_mirror=git_mirror,
            ) as staged:
                if linked_checkout_reusable(target, expected_remote_url, workspace_num):
                    return str(target)
                if _git_worktree_is_clean(target) is not True:
                    raise RuntimeError(
                        f"Sidecar changed during remote cutover at {target}. Retry the open."
                    )
                admission.check(target)
                _preserve_replaced_sidecar(target, workspace_num)
                staged.replace(target)
            return str(target)
        _preserve_replaced_sidecar(target, workspace_num)

    from sase.sdd._store_link import ensure_sidecar_sdd_clone

    ensure_sidecar_sdd_clone(
        target,
        expected_remote_url,
        reference_repo=Path(primary_dir),
        strict=True,
        admission=admission,
        git_mirror=git_mirror,
    )
    return str(target)


def _preserve_replaced_sidecar(target: Path, workspace_num: int) -> None:
    from sase.workspace_provider.snapshot import (
        NestedPreservationError,
        PreservationError,
        format_preservation_locations,
        preserve_nested_repositories,
    )
    from sase.workspace_provider.rescue import (
        preserve_local_commits,
        quarantine_directory,
    )

    quarantined = False
    local_commits = None
    try:
        local_commits = preserve_local_commits(
            target,
            workspace_dir=target,
            workspace_num=workspace_num,
            label=f"sidecar-{target.name}",
            reason=("sidecar remote replacement: preserving local-only commits"),
            require_git_repo=True,
        )
    except Exception as exc:
        record = quarantine_directory(
            target,
            workspace_dir=target,
            workspace_num=workspace_num,
            label=f"sidecar-{target.name}",
            reason=(
                "sidecar clone could not be bundled; preserving the complete "
                "clone instead of deleting it"
            ),
        )
        if record is None:
            raise RuntimeError(
                "refusing to replace sidecar without verified local-commit "
                f"preservation ({target}): {exc}"
            ) from exc
        location = record.quarantined_path or record.rescue_dir
        print(f"Preserved complete sidecar clone after bundle failure: {location}")
        quarantined = True
    if local_commits is not None and local_commits.bundle_path is not None:
        print(f"Verified local commit preservation: {local_commits.bundle_path}")
    if not quarantined:
        try:
            nested = preserve_nested_repositories(
                target,
                workspace_dir=target,
                workspace_num=workspace_num,
                reason="sidecar remote replacement: nested repository preservation",
            )
        except NestedPreservationError as exc:
            locations = format_preservation_locations(exc.locations)
            raise RuntimeError(
                "refusing to replace sidecar without complete verified nested "
                f"preservation ({target}): {exc}{locations}"
            ) from exc
        except PreservationError as exc:
            raise RuntimeError(
                "refusing to replace sidecar without complete verified nested "
                f"preservation ({target}): {exc}"
            ) from exc
        if nested.locations:
            print(f"Verified nested preservation: {', '.join(nested.locations)}")
        try:
            move_aside_for_background_delete(target, tag="sase-sidecar-replaced")
        except OSError as exc:
            raise RuntimeError(
                f"could not move replaced sidecar aside for materialization: {exc}"
            ) from exc


def _set_clone_origin(path: Path, current: str, expected: str) -> None:
    require_worktree_root(path)
    if current.strip() == expected.strip():
        return
    try:
        result, _outcome = run_with_git_lock_retry(
            lambda: subprocess.run(
                ["git", "remote", "set-url", "origin", expected],
                cwd=path,
                capture_output=True,
                text=True,
                check=False,
            ),
            cwd=path,
        )
        if result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode,
                result.args,
                output=result.stdout,
                stderr=result.stderr,
            )
    except (FileNotFoundError, OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(
            f"could not normalize sidecar origin at {path} to {expected}"
        ) from exc


def _git_worktree_is_clean(path: Path) -> bool | None:
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=path,
            capture_output=True,
            text=True,
            check=False,
        )
    except (FileNotFoundError, OSError):
        return None
    if result.returncode != 0:
        return None
    return not result.stdout.strip()
