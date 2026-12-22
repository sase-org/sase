"""Git checks for read-only commit evidence resolution."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from sase._git_remote import github_commit_url
from sase.repo_inventory import RepoRecord
from sase.sdd.evidence_resolution_git import (
    EvidenceGitRunner,
    UncertainGitProbe,
    run_checked_git,
)


@dataclass(frozen=True, slots=True)
class CommitCheck:
    status: str
    revision: str | None = None
    url: str | None = None
    reason: str | None = None


def check_project_commit(
    project_key: str,
    sha: str,
    repo_name: str | None,
    *,
    records: Iterable[RepoRecord] | None,
    inventory_error: bool,
    git_runner: EvidenceGitRunner,
    remaining_timeout: Callable[[], float],
    fetched_repos: set[Path],
    failed_fetches: set[Path],
    defer: list | None = None,
) -> CommitCheck:
    """Find one locally present commit and determine whether origin contains it."""
    if inventory_error:
        return CommitCheck("unverified", reason="inventory_unavailable")
    if records is None:
        return CommitCheck("unverified", reason="inventory_unavailable")
    records = tuple(
        record for record in records if record.kind in {"primary", "linked"}
    )
    if repo_name:
        wanted = repo_name.casefold()
        records = tuple(
            record
            for record in records
            if wanted in {record.name.casefold(), (record.slug or "").casefold()}
        )

    hits: list[CommitCheck] = []
    uncertain = False
    deferred = False
    for record in records:
        root = Path(record.path)
        remote = record.remote_url
        if not record.exists or not root.is_dir():
            if github_commit_url(remote or "", provider=None, sha=sha):
                uncertain = True
            continue
        try:
            if not remote:
                origin = run_checked_git(
                    git_runner,
                    root,
                    ["remote", "get-url", "origin"],
                    op="artifact.resolve.commit_remote",
                    remaining_timeout=remaining_timeout,
                )
                remote = origin.stdout.strip() if origin.returncode == 0 else None
            local = _local_commit(root, sha, git_runner, remaining_timeout)
        except UncertainGitProbe:
            uncertain = True
            continue
        if local is None and remote:
            if root in failed_fetches:
                uncertain = True
                continue
            if root not in fetched_repos:
                if defer is not None:
                    defer.append(
                        ("commit", root, ("fetch", "--no-tags", "origin"), project_key)
                    )
                    deferred = True
                    continue
                fetched_repos.add(root)
                try:
                    fetched = run_checked_git(
                        git_runner,
                        root,
                        ["fetch", "--no-tags", "origin"],
                        network=True,
                        op="artifact.resolve.commit_fetch",
                        remaining_timeout=remaining_timeout,
                    )
                except UncertainGitProbe:
                    failed_fetches.add(root)
                    uncertain = True
                    continue
                if fetched.returncode != 0:
                    failed_fetches.add(root)
                    uncertain = True
                    continue
                try:
                    local = _local_commit(root, sha, git_runner, remaining_timeout)
                except UncertainGitProbe:
                    uncertain = True
                    continue
        if local is None:
            continue

        try:
            url = github_commit_url(remote or "", provider=None, sha=local)
            contained = _remote_contains(root, local, git_runner, remaining_timeout)
        except UncertainGitProbe:
            uncertain = True
            continue
        if not contained and remote and root not in fetched_repos:
            if defer is not None:
                defer.append(
                    ("commit", root, ("fetch", "--no-tags", "origin"), project_key)
                )
                deferred = True
                continue
            fetched_repos.add(root)
            try:
                fetched = run_checked_git(
                    git_runner,
                    root,
                    ["fetch", "--no-tags", "origin"],
                    network=True,
                    op="artifact.resolve.commit_fetch",
                    remaining_timeout=remaining_timeout,
                )
            except UncertainGitProbe:
                failed_fetches.add(root)
                uncertain = True
                continue
            if fetched.returncode != 0:
                failed_fetches.add(root)
                uncertain = True
                if url is not None:
                    hits.append(CommitCheck("unverified", local, url, "fetch_failed"))
                continue
            try:
                contained = _remote_contains(root, local, git_runner, remaining_timeout)
            except UncertainGitProbe:
                uncertain = True
                continue
        if not contained:
            # A locally present commit that origin does not contain is a real
            # negative for this repo, but only when the repo was checked at a
            # fresh tip. Inline fetches above already refreshed stale clones;
            # deferred runs re-check after the parallel fetch.
            if url is not None:
                hits.append(CommitCheck("unverified", local, url, "not_remote"))
            continue
        if url is None:
            uncertain = True
            continue
        hits.append(CommitCheck("linked", local, url))

    if len(hits) > 1:
        return CommitCheck("ambiguous", reason="ambiguous")
    if hits:
        return hits[0]
    if deferred:
        return CommitCheck("unverified", reason="stale_tip")
    return CommitCheck(
        "unverified" if uncertain else "missing",
        reason="remote_unavailable" if uncertain else "absent",
    )


def _local_commit(
    repo: Path,
    sha: str,
    git_runner: EvidenceGitRunner,
    remaining_timeout: Callable[[], float],
) -> str | None:
    result = run_checked_git(
        git_runner,
        repo,
        ["rev-parse", "--verify", f"{sha}^{{commit}}"],
        op="artifact.resolve.commit_local",
        remaining_timeout=remaining_timeout,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip().lower()


def _remote_contains(
    repo: Path,
    sha: str,
    git_runner: EvidenceGitRunner,
    remaining_timeout: Callable[[], float],
) -> bool:
    result = run_checked_git(
        git_runner,
        repo,
        [
            "for-each-ref",
            "--contains",
            sha,
            "--format=%(refname)",
            "refs/remotes/origin",
        ],
        op="artifact.resolve.commit_remote_refs",
        remaining_timeout=remaining_timeout,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


__all__ = ["CommitCheck", "check_project_commit"]
