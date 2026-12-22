"""Git checks for read-only artifact-document evidence resolution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sase._git_remote import github_blob_url
from sase.sdd.evidence_resolution_git import (
    EvidenceGitRunner,
    UncertainGitProbe,
    run_checked_git,
)
from sase.sdd._store_types import SddStore


@dataclass(frozen=True, slots=True)
class DocumentCheck:
    status: str
    revision: str | None = None
    url: str | None = None
    reason: str | None = None


def document_store_for_kind(
    store: SddStore,
    kind: str,
) -> tuple[str, Path, str] | None:
    """Return the recorded remote, clone, and repo-relative kind prefix."""
    role = "plans" if kind == "plan" else kind
    try:
        remote = store.remote_url_for_kind(role)
        clone = store.repo_root_for_kind(role)
    except Exception:
        return None
    if not remote:
        return None
    if (
        github_blob_url(remote, provider=store.provider, branch="HEAD", path="x")
        is None
    ):
        return None
    return remote, clone, "" if store.is_sidecar_storage else role


def check_document(
    store: SddStore | None,
    kind: str,
    path: str,
    *,
    current_url: str | None,
    git_runner: EvidenceGitRunner,
    remaining_timeout: Callable[[], float],
    fetched_clones: set[Path],
    failed_clones: set[Path],
    defer: list | None = None,
    project_key: str | None = None,
) -> DocumentCheck:
    """Verify one document at a remote-tracking default-branch tip."""
    try:
        return _check_document_inner(
            store,
            kind,
            path,
            current_url=current_url,
            git_runner=git_runner,
            remaining_timeout=remaining_timeout,
            fetched_clones=fetched_clones,
            failed_clones=failed_clones,
            defer=defer,
            project_key=project_key,
        )
    except UncertainGitProbe:
        return DocumentCheck("unverified", url=current_url, reason="remote_unavailable")


def _check_document_inner(
    store: SddStore | None,
    kind: str,
    path: str,
    *,
    current_url: str | None,
    git_runner: EvidenceGitRunner,
    remaining_timeout: Callable[[], float],
    fetched_clones: set[Path],
    failed_clones: set[Path],
    defer: list | None,
    project_key: str | None,
) -> DocumentCheck:
    if store is None:
        return DocumentCheck("unverified", reason="no_clone")
    remote_info = document_store_for_kind(store, kind)
    if remote_info is None:
        return DocumentCheck("unverified", reason="no_hosted_remote")
    remote, clone, prefix = remote_info
    repository_path = f"{prefix}/{path}" if prefix else path
    if not clone.is_dir():
        return DocumentCheck("unverified", url=current_url, reason="no_clone")
    tip = _default_tracking_tip(clone, git_runner, remaining_timeout=remaining_timeout)
    if tip is None:
        return DocumentCheck("unverified", url=current_url, reason="no_remote_tip")
    branch, revision = tip
    if _path_at_tip(
        clone,
        revision,
        repository_path,
        git_runner,
        remaining_timeout=remaining_timeout,
    ):
        url = github_blob_url(
            remote, provider=store.provider, branch=revision, path=repository_path
        )
        if url is not None:
            return DocumentCheck("found", revision=revision, url=url)
        return DocumentCheck("unverified", url=current_url, reason="unsupported_remote")
    if clone in failed_clones:
        return DocumentCheck("unverified", url=current_url, reason="fetch_failed")
    if clone not in fetched_clones:
        if defer is not None:
            defer.append(
                ("doc", clone, ("fetch", "--no-tags", "origin", branch), project_key)
            )
            return DocumentCheck("unverified", url=current_url, reason="stale_tip")
        fetched_clones.add(clone)
        try:
            fetched = run_checked_git(
                git_runner,
                clone,
                ["fetch", "--no-tags", "origin", branch],
                network=True,
                op="artifact.resolve.document_fetch",
                remaining_timeout=remaining_timeout,
            )
        except UncertainGitProbe:
            failed_clones.add(clone)
            return DocumentCheck(
                "unverified", url=current_url, reason="remote_unavailable"
            )
        if fetched.returncode != 0:
            failed_clones.add(clone)
            return DocumentCheck("unverified", url=current_url, reason="fetch_failed")
        tip = _default_tracking_tip(
            clone, git_runner, remaining_timeout=remaining_timeout
        )
    if tip is None:
        return DocumentCheck("unverified", url=current_url, reason="no_remote_tip")
    _branch, revision = tip
    if _path_at_tip(
        clone,
        revision,
        repository_path,
        git_runner,
        remaining_timeout=remaining_timeout,
    ):
        url = github_blob_url(
            remote, provider=store.provider, branch=revision, path=repository_path
        )
        if url is not None:
            return DocumentCheck("found", revision=revision, url=url)
        return DocumentCheck("unverified", url=current_url, reason="unsupported_remote")
    return DocumentCheck("absent", reason="absent")


def _default_tracking_tip(
    repo: Path,
    git_runner: EvidenceGitRunner,
    *,
    remaining_timeout: Callable[[], float],
) -> tuple[str, str] | None:
    prefix = "refs/remotes/origin/"
    symbolic = run_checked_git(
        git_runner,
        repo,
        ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
        op="artifact.resolve.default_branch",
        remaining_timeout=remaining_timeout,
    )
    if symbolic.returncode == 0:
        ref = symbolic.stdout.strip()
        if ref.startswith(prefix):
            branch = ref.removeprefix(prefix)
            if branch:
                result = run_checked_git(
                    git_runner,
                    repo,
                    ["rev-parse", "--verify", f"{ref}^{{commit}}"],
                    op="artifact.resolve.document_tip",
                    remaining_timeout=remaining_timeout,
                )
                if result.returncode == 0:
                    sha = result.stdout.strip().lower()
                    if sha:
                        return branch, sha
    for branch in ("main", "master"):
        ref = f"{prefix}{branch}"
        result = run_checked_git(
            git_runner,
            repo,
            ["rev-parse", "--verify", f"{ref}^{{commit}}"],
            op="artifact.resolve.document_tip",
            remaining_timeout=remaining_timeout,
        )
        if result.returncode == 0:
            sha = result.stdout.strip().lower()
            if sha:
                return branch, sha
    listing = run_checked_git(
        git_runner,
        repo,
        ["for-each-ref", "--format=%(refname:short)", "refs/remotes/origin"],
        op="artifact.resolve.default_branch_list",
        remaining_timeout=remaining_timeout,
    )
    if listing.returncode != 0:
        return None
    branches: list[str] = []
    for line in listing.stdout.splitlines():
        name = line.strip()
        if not name or name == "origin/HEAD" or "->" in name:
            continue
        if not name.startswith("origin/"):
            continue
        short = name.removeprefix("origin/")
        if short and short not in branches:
            branches.append(short)
    if len(branches) != 1:
        return None
    branch = branches[0]
    ref = f"{prefix}{branch}"
    result = run_checked_git(
        git_runner,
        repo,
        ["rev-parse", "--verify", f"{ref}^{{commit}}"],
        op="artifact.resolve.document_tip",
        remaining_timeout=remaining_timeout,
    )
    if result.returncode != 0:
        return None
    sha = result.stdout.strip().lower()
    if not sha:
        return None
    return branch, sha


def _path_at_tip(
    repo: Path,
    tip: str,
    path: str,
    git_runner: EvidenceGitRunner,
    *,
    remaining_timeout: Callable[[], float],
) -> bool:
    result = run_checked_git(
        git_runner,
        repo,
        ["cat-file", "-e", f"{tip}:{path}"],
        op="artifact.resolve.document_path",
        remaining_timeout=remaining_timeout,
    )
    return result.returncode == 0


__all__ = ["DocumentCheck", "check_document", "document_store_for_kind"]
