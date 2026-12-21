"""Git operations for the per-host bare mirror cache."""

from __future__ import annotations

from collections.abc import Sequence
import logging
import os
from pathlib import Path
import shutil
import subprocess
import uuid

from sase.workspace_provider._git_mirror_store import (
    MirrorRootError,
    hardlink_copy_detected,
    record_hardlink_copy,
    touch_last_used,
)
from sase.workspace_provider.utils import get_default_branch, non_interactive_git_env

_LOGGER = logging.getLogger(__name__)

HEAD_REFSPEC = "+refs/heads/*:refs/heads/*"
TAG_REFSPEC = "+refs/tags/*:refs/tags/*"
REPACK_PACK_COUNT_THRESHOLD = 3
_HEAD_REF_PREFIXES = ("refs/heads/", "refs/tags/")


class MirrorGitError(RuntimeError):
    """A mirror Git command failed."""


def run_git(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout: float,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a non-interactive git command with *timeout*."""

    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=non_interactive_git_env(),
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        raise MirrorGitError("git command not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise MirrorGitError(
            f"git {' '.join(args)} timed out after {timeout:g}s"
        ) from exc
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        message = f"git {' '.join(args)} failed (exit code {result.returncode})"
        if detail:
            message = f"{message}: {detail}"
        raise MirrorGitError(message)
    return result


def _configure_bare_mirror(mirror: Path, timeout: float) -> None:
    run_git(["config", "gc.auto", "0"], cwd=mirror, timeout=timeout)
    run_git(["config", "maintenance.auto", "false"], cwd=mirror, timeout=timeout)
    run_git(["config", "transfer.unpackLimit", "1"], cwd=mirror, timeout=timeout)
    run_git(["config", "core.hooksPath", "/dev/null"], cwd=mirror, timeout=timeout)


def _configure_clone_maintenance(clone: Path, timeout: float) -> None:
    run_git(["config", "gc.auto", "0"], cwd=clone, timeout=timeout)
    run_git(["config", "maintenance.auto", "false"], cwd=clone, timeout=timeout)


def _init_bare_mirror(staging: Path, timeout: float) -> None:
    run_git(["init", "--bare", str(staging)], timeout=timeout)
    _configure_bare_mirror(staging, timeout)


def _set_origin_refspecs(mirror: Path, url: str, timeout: float) -> None:
    existing = run_git(
        ["remote"],
        cwd=mirror,
        timeout=timeout,
        check=False,
    )
    remotes = {line.strip() for line in existing.stdout.splitlines() if line.strip()}
    if "origin" in remotes:
        run_git(["remote", "set-url", "origin", url], cwd=mirror, timeout=timeout)
    else:
        run_git(["remote", "add", "origin", url], cwd=mirror, timeout=timeout)
    run_git(
        ["config", "--replace-all", "remote.origin.fetch", HEAD_REFSPEC],
        cwd=mirror,
        timeout=timeout,
    )
    run_git(
        ["config", "--add", "remote.origin.fetch", TAG_REFSPEC],
        cwd=mirror,
        timeout=timeout,
    )


def _fetch_from_url(mirror: Path, url: str, timeout: float) -> None:
    _set_origin_refspecs(mirror, url, timeout)
    run_git(
        ["fetch", "--prune", "--prune-tags", "origin"],
        cwd=mirror,
        timeout=timeout,
    )


def _read_remote_head_ref(url: str, timeout: float) -> str:
    result = run_git(["ls-remote", "--symref", url, "HEAD"], timeout=timeout)
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("ref:") and stripped.endswith("HEAD"):
            ref = stripped.removeprefix("ref:").strip().split()[0]
            if ref.startswith(_HEAD_REF_PREFIXES):
                return ref
            raise MirrorGitError(f"remote HEAD ref is not a branch or tag: {ref}")
    raise MirrorGitError(f"remote HEAD symref missing from {url}")


def _set_mirror_head(mirror: Path, head_ref: str, timeout: float) -> None:
    run_git(["symbolic-ref", "HEAD", head_ref], cwd=mirror, timeout=timeout)


def _maybe_repack(mirror: Path, timeout: float) -> None:
    packs = _pack_files(mirror)
    if len(packs) < REPACK_PACK_COUNT_THRESHOLD:
        return
    try:
        run_git(["repack", "--geometric=2", "-d"], cwd=mirror, timeout=timeout)
    except MirrorGitError as exc:
        _LOGGER.info("Skipping geometric repack of %s: %s", mirror, exc)


def _pack_files(repo: Path) -> list[Path]:
    git_dir = (
        repo / "objects" if (repo / "objects").is_dir() else repo / ".git" / "objects"
    )
    pack_dir = git_dir / "pack"
    if not pack_dir.is_dir():
        return []
    return sorted(path for path in pack_dir.glob("*.pack") if path.is_file())


def _packs_were_copied(clone: Path) -> bool:
    packs = _pack_files(clone)
    return bool(packs) and all(path.stat().st_nlink == 1 for path in packs)


def _has_alternates(repo: Path) -> bool:
    git_dir = repo if (repo / "objects").is_dir() else repo / ".git"
    alternates = git_dir / "objects" / "info" / "alternates"
    try:
        return alternates.is_file() and bool(alternates.read_text().strip())
    except OSError:
        return True


def _seed_bare_mirror(staging: Path, seed: Path, timeout: float) -> bool:
    """Hardlink *seed*'s objects into a new bare *staging* repo.

    A seed that borrows objects through alternates is rejected, because a
    local clone would copy that dependency into the mirror. A shallow seed is
    rejected too, so the mirror always holds complete history.
    """

    if _has_alternates(seed):
        _LOGGER.info("Not seeding Git mirror from %s: it uses alternates", seed)
        return False
    seed_git_dir = seed if (seed / "objects").is_dir() else seed / ".git"
    if (seed_git_dir / "shallow").exists():
        _LOGGER.info("Not seeding Git mirror from %s: it is shallow", seed)
        return False
    try:
        run_git(
            ["clone", "--bare", "--local", "--quiet", str(seed), str(staging)],
            timeout=timeout,
        )
    except MirrorGitError as exc:
        _LOGGER.info("Not seeding Git mirror from %s: %s", seed, exc)
        shutil.rmtree(staging, ignore_errors=True)
        return False
    if _has_alternates(staging):
        shutil.rmtree(staging, ignore_errors=True)
        return False
    _configure_bare_mirror(staging, timeout)
    return True


def create_bare_mirror(
    mirror: Path,
    urls: Sequence[str],
    timeout: float,
    *,
    seed: Path | None = None,
) -> str:
    """Create *mirror* from the first transport that fetches, then rename into place.

    With *seed*, the staging repo starts from the seed's hardlinked objects.
    The fetch from the real remote still replaces every branch and tag.
    """

    parent = mirror.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f".{mirror.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        if seed is None or not _seed_bare_mirror(staging, seed, timeout):
            _init_bare_mirror(staging, timeout)
        fetched_url = refresh_mirror(staging, urls, timeout)
        os.replace(staging, mirror)
        return fetched_url
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def refresh_mirror(mirror: Path, urls: Sequence[str], timeout: float) -> str:
    """Fetch --prune over ordered transports and sync HEAD. Return the URL that worked."""

    errors: list[str] = []
    for url in urls:
        try:
            _fetch_from_url(mirror, url, timeout)
            head_ref = _read_remote_head_ref(url, timeout)
            _set_mirror_head(mirror, head_ref, timeout)
            _maybe_repack(mirror, timeout)
            return url
        except MirrorGitError as exc:
            errors.append(f"{url}: {exc}")
    detail = "; ".join(errors) or "no transports"
    raise MirrorGitError(f"mirror fetch failed for every transport ({detail})")


def serve_clone(
    mirror: Path,
    dest: Path,
    origin_url: str,
    timeout: float,
    *,
    cache_root: Path,
) -> str:
    """Clone *mirror* with ``--local`` (hardlinks, no alternates) into *dest*."""

    if os.path.lexists(dest):
        raise MirrorGitError(f"git clone destination already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    run_git(
        [
            "clone",
            "--local",
            "-c",
            "gc.auto=0",
            "-c",
            "maintenance.auto=false",
            str(mirror),
            str(dest),
        ],
        timeout=timeout,
    )
    if (dest / ".git" / "objects" / "info" / "alternates").exists():
        shutil.rmtree(dest, ignore_errors=True)
        raise MirrorGitError(
            "git clone --local created alternates; refusing shared clone"
        )
    if _packs_were_copied(dest):
        record_hardlink_copy(cache_root)
    run_git(["remote", "set-url", "origin", origin_url], cwd=dest, timeout=timeout)
    _set_origin_head(mirror, dest, timeout)
    _configure_clone_maintenance(dest, timeout)
    touch_last_used(mirror)
    default_branch = get_default_branch(str(dest)).removeprefix("origin/")
    return default_branch


def _set_origin_head(mirror: Path, dest: Path, timeout: float) -> None:
    result = run_git(
        ["symbolic-ref", "--short", "HEAD"],
        cwd=mirror,
        timeout=timeout,
        check=False,
    )
    branch = result.stdout.strip()
    if result.returncode != 0 or not branch:
        return
    run_git(
        ["symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}"],
        cwd=dest,
        timeout=timeout,
        check=False,
    )


def assert_usable_mirror(mirror: Path, root: Path) -> None:
    if hardlink_copy_detected(root):
        raise MirrorRootError(
            f"Git mirror cache at {root} copied packs instead of hardlinking"
        )
    if not (mirror / "HEAD").exists() or not (mirror / "objects").is_dir():
        raise MirrorGitError(f"Git mirror is not a bare repository: {mirror}")
