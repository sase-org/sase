"""Git checks for read-only artifact-document evidence resolution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sase._git_remote import github_blob_url
from sase.sdd.evidence_resolution_git import EvidenceGitRunner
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
) -> DocumentCheck:
    """Verify one document at a remote-tracking default-branch tip."""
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
        fetched_clones.add(clone)
        fetched = git_runner(
            clone,
            ["fetch", "--no-tags", "origin", branch],
            network=True,
            op="artifact.resolve.document_fetch",
            remaining_timeout=remaining_timeout,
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
    symbolic = git_runner(
        repo,
        ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
        op="artifact.resolve.default_branch",
        remaining_timeout=remaining_timeout,
    )
    ref = symbolic.stdout.strip()
    prefix = "refs/remotes/origin/"
    if symbolic.returncode != 0 or not ref.startswith(prefix):
        return None
    branch = ref.removeprefix(prefix)
    if not branch:
        return None
    result = git_runner(
        repo,
        ["rev-parse", "--verify", f"{ref}^{{commit}}"],
        op="artifact.resolve.document_tip",
        remaining_timeout=remaining_timeout,
    )
    if result.returncode != 0:
        return None
    return branch, result.stdout.strip().lower()


def _path_at_tip(
    repo: Path,
    tip: str,
    path: str,
    git_runner: EvidenceGitRunner,
    *,
    remaining_timeout: Callable[[], float],
) -> bool:
    result = git_runner(
        repo,
        ["cat-file", "-e", f"{tip}:{path}"],
        op="artifact.resolve.document_path",
        remaining_timeout=remaining_timeout,
    )
    return result.returncode == 0


__all__ = ["DocumentCheck", "check_document", "document_store_for_kind"]
