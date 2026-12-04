"""Git state helpers for machine-managed SDD repository recovery."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
import os
from pathlib import Path
import re

from sase.sdd._git import SddGitCommandTimeout
from sase.sdd._repository_transaction import (
    GitRunner,
    SddIntegrationOutcome,
    SddIntegrationStatus,
    SddRepositoryState,
    format_git_error,
    inspect_sdd_repository,
    safe_git_error_text,
    sdd_state_blockers,
)

_DEFAULT_RECOVERY_COOLDOWN_SECONDS = 300.0


def managed_recovery_branch(
    state: SddRepositoryState,
) -> tuple[str | None, str | None]:
    if not state.valid_worktree:
        return None, "the checkout is not a valid Git worktree"
    operations = set(state.operation_markers)
    if operations - {"rebase"}:
        return None, (
            "automatic recovery refuses unrelated Git operations: "
            + ", ".join(sorted(operations))
        )
    if state.unmerged_error is not None:
        # An undetermined probe is not a clean index; recovery is destructive
        # enough that it must not run on an unproven premise.
        return None, (
            "automatic recovery could not determine unmerged entries: "
            + state.unmerged_error
        )
    if state.unmerged_paths and operations != {"rebase"}:
        return None, "automatic recovery refuses unmerged entries outside a rebase"
    if not operations:
        if state.branch is None:
            return None, "automatic recovery refuses a detached HEAD"
        return state.branch, None

    head_names: set[str] = set()
    for directory in ("rebase-merge", "rebase-apply"):
        try:
            raw = (state.git_dir / directory / "head-name").read_text(encoding="utf-8")
        except OSError:
            continue
        name = raw.strip()
        if name.startswith("refs/heads/"):
            head_names.add(name.removeprefix("refs/heads/"))
    if len(head_names) != 1:
        return None, "could not prove the original branch for the stale rebase"
    return next(iter(head_names)), None


def reattach_clean_detached_head(
    repo_root: Path,
    state: SddRepositoryState,
    *,
    expected_branch: str | None,
    runner: GitRunner,
    op_prefix: str,
) -> tuple[str | None, str | None]:
    """Reattach a clean detached HEAD only when a unique branch contains it.

    A ``(None, None)`` result means the checkout did not meet the narrow
    reattachment proof and should continue through the ordinary refusal path.
    A non-empty error means a switch was attempted but could not be verified.
    """
    if (
        not state.valid_worktree
        or state.branch is not None
        or state.operation_markers
        or state.unmerged_error is not None
        or state.unmerged_paths
        or state.status_porcelain
        or state.head is None
    ):
        return None, None

    candidates = _detached_head_candidates(
        repo_root,
        expected_branch=expected_branch,
        runner=runner,
        op_prefix=op_prefix,
    )
    if len(candidates) != 1:
        return None, None
    branch = candidates[0]

    contained = _head_contained_by(
        repo_root,
        state.head,
        branch,
        runner=runner,
        op_prefix=op_prefix,
    )
    if not contained:
        upstream = runner(
            repo_root,
            [
                "rev-parse",
                "--abbrev-ref",
                "--symbolic-full-name",
                f"{branch}@{{upstream}}",
            ],
            op=f"{op_prefix}.recovery.reattach.upstream",
        )
        _raise_reattach_timeout(upstream, "resolve candidate upstream")
        if upstream.returncode != 0 or not upstream.stdout.strip():
            return None, None
        contained = _head_contained_by(
            repo_root,
            state.head,
            upstream.stdout.strip(),
            runner=runner,
            op_prefix=op_prefix,
        )
    if not contained:
        return None, None

    switched = runner(
        repo_root,
        ["switch", branch],
        op=f"{op_prefix}.recovery.reattach",
    )
    _raise_reattach_timeout(switched, "reattach detached HEAD")
    if switched.returncode != 0:
        return None, format_git_error(
            f"could not reattach detached HEAD to {branch!r}", switched
        )

    try:
        attached = inspect_sdd_repository(repo_root, runner)
    except Exception as exc:  # noqa: BLE001 - attempted reattach must fail closed
        return (
            None,
            f"could not inspect the reattached checkout: {safe_git_error_text(exc)}",
        )
    branch_tip = runner(
        repo_root,
        ["rev-parse", "--verify", f"refs/heads/{branch}"],
        op=f"{op_prefix}.recovery.reattach.branch_tip",
    )
    _raise_reattach_timeout(branch_tip, "verify reattached branch tip")
    if branch_tip.returncode != 0 or not branch_tip.stdout.strip():
        return None, format_git_error(
            f"could not verify the tip of reattached branch {branch!r}", branch_tip
        )
    problems: list[str] = []
    if not attached.valid_worktree:
        problems.append("checkout is not a valid Git worktree")
    if attached.branch != branch:
        problems.append(f"attached branch is {attached.branch!r}, expected {branch!r}")
    if attached.operation_markers:
        problems.append("Git operation markers remain after reattachment")
    if attached.unmerged_error is not None:
        problems.append("could not determine unmerged entries after reattachment")
    elif attached.unmerged_paths:
        problems.append("unmerged entries remain after reattachment")
    if attached.status_porcelain:
        problems.append("worktree or index is not clean after reattachment")
    if attached.head != branch_tip.stdout.strip():
        problems.append(
            f"HEAD is {attached.head!r}, expected branch tip {branch_tip.stdout.strip()!r}"
        )
    if problems:
        return None, "reattached checkout could not be verified: " + "; ".join(problems)
    return branch, None


def _detached_head_candidates(
    repo_root: Path,
    *,
    expected_branch: str | None,
    runner: GitRunner,
    op_prefix: str,
) -> list[str]:
    if expected_branch is not None:
        branch_ref = runner(
            repo_root,
            ["show-ref", "--verify", "--quiet", f"refs/heads/{expected_branch}"],
            op=f"{op_prefix}.recovery.reattach.candidate",
        )
        _raise_reattach_timeout(branch_ref, "resolve expected branch")
        return [expected_branch] if branch_ref.returncode == 0 else []

    branches = runner(
        repo_root,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads/"],
        op=f"{op_prefix}.recovery.reattach.branches",
    )
    _raise_reattach_timeout(branches, "list local branches")
    if branches.returncode != 0:
        return []

    candidates: list[str] = []
    for branch_name in (line.strip() for line in branches.stdout.splitlines()):
        if not branch_name:
            continue
        remote = runner(
            repo_root,
            ["config", "--get", f"branch.{branch_name}.remote"],
            op=f"{op_prefix}.recovery.reattach.branch_remote",
        )
        _raise_reattach_timeout(remote, f"resolve upstream remote for {branch_name!r}")
        merge = runner(
            repo_root,
            ["config", "--get", f"branch.{branch_name}.merge"],
            op=f"{op_prefix}.recovery.reattach.branch_merge",
        )
        _raise_reattach_timeout(merge, f"resolve upstream merge for {branch_name!r}")
        if (
            remote.returncode == 0
            and remote.stdout.strip()
            and merge.returncode == 0
            and merge.stdout.strip()
        ):
            candidates.append(branch_name)
    return candidates


def _head_contained_by(
    repo_root: Path,
    head: str,
    revision: str,
    *,
    runner: GitRunner,
    op_prefix: str,
) -> bool:
    result = runner(
        repo_root,
        ["merge-base", "--is-ancestor", head, revision],
        op=f"{op_prefix}.recovery.reattach.containment",
    )
    _raise_reattach_timeout(result, "check detached HEAD containment")
    return result.returncode == 0


def _raise_reattach_timeout(result: object, detail: str) -> None:
    from sase.sdd._repository_types import is_git_timeout

    if is_git_timeout(result):
        text = ""
        if hasattr(result, "stderr"):
            text = (
                getattr(result, "stderr", "") or getattr(result, "stdout", "")
            ).strip()
        raise SddGitCommandTimeout(
            f"git timed out while trying to {detail}" + (f": {text}" if text else "")
        )


def configured_upstream(
    repo_root: Path,
    branch: str,
    runner: GitRunner,
    op_prefix: str,
) -> tuple[str | None, str | None, str | None]:
    from sase.sdd._repository_types import is_git_timeout

    upstream = runner(
        repo_root,
        [
            "rev-parse",
            "--abbrev-ref",
            "--symbolic-full-name",
            f"{branch}@{{upstream}}",
        ],
        op=f"{op_prefix}.recovery.upstream_name",
    )
    if is_git_timeout(upstream):
        detail = (upstream.stderr or upstream.stdout or "").strip()
        raise SddGitCommandTimeout(
            f"git timed out: {detail}" if detail else "git timed out"
        )
    if upstream.returncode != 0 or not upstream.stdout.strip():
        return (
            None,
            None,
            format_git_error(
                f"branch {branch!r} has no configured upstream",
                upstream,
            ),
        )
    remote = runner(
        repo_root,
        ["config", "--get", f"branch.{branch}.remote"],
        op=f"{op_prefix}.recovery.remote",
    )
    if is_git_timeout(remote):
        detail = (remote.stderr or remote.stdout or "").strip()
        raise SddGitCommandTimeout(
            f"git timed out: {detail}" if detail else "git timed out"
        )
    if remote.returncode != 0 or not remote.stdout.strip():
        return (
            None,
            None,
            format_git_error(
                f"branch {branch!r} has no configured upstream remote",
                remote,
            ),
        )
    return upstream.stdout.strip(), remote.stdout.strip(), None


def recovery_ref(repo_root: Path, branch: str, head: str, now: float) -> str:
    stamp = datetime.fromtimestamp(now, tz=UTC).strftime("%Y%m%dT%H%M%SZ")
    safe_branch = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip(".-") or "branch"
    identity = f"{repo_root}\0{branch}\0{head}\0{now}\0{os.getpid()}"
    suffix = hashlib.sha256(identity.encode()).hexdigest()[:10]
    return f"refs/sase/recovery/{stamp}-{safe_branch}-{suffix}"


def update_and_verify_ref(
    repo_root: Path,
    recovery_ref: str,
    target: str,
    runner: GitRunner,
    op_prefix: str,
) -> str | None:
    from sase.sdd._repository_types import is_git_timeout

    updated = runner(
        repo_root,
        ["update-ref", recovery_ref, target],
        op=f"{op_prefix}.recovery.snapshot_ref",
    )
    if is_git_timeout(updated):
        detail = (updated.stderr or updated.stdout or "").strip()
        raise SddGitCommandTimeout(
            f"git timed out: {detail}" if detail else "git timed out"
        )
    if updated.returncode != 0:
        return format_git_error("could not create the recovery ref", updated)
    verified = runner(
        repo_root,
        ["rev-parse", "--verify", recovery_ref],
        op=f"{op_prefix}.recovery.verify_ref",
    )
    if is_git_timeout(verified):
        detail = (verified.stderr or verified.stdout or "").strip()
        raise SddGitCommandTimeout(
            f"git timed out: {detail}" if detail else "git timed out"
        )
    if verified.returncode != 0 or verified.stdout.strip() != target:
        return "could not verify the recovery ref; the managed branch was not reset"
    return None


def verify_rebase_cleared(
    repo_root: Path,
    branch: str,
    runner: GitRunner,
) -> str | None:
    try:
        state = inspect_sdd_repository(repo_root, runner)
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"could not inspect the aborted rebase: {safe_git_error_text(exc)}"
    problems = sdd_state_blockers(state, branch)
    if state.operation_markers:
        problems.append("rebase markers remain after abort")
    if state.unmerged_error is not None:
        problems.append(
            "could not determine unmerged entries after abort: " + state.unmerged_error
        )
    elif state.unmerged_paths:
        problems.append("unmerged entries remain after abort")
    if problems:
        return "stale rebase cleanup could not be verified: " + "; ".join(problems)
    return None


def verify_managed_reset(
    repo_root: Path,
    *,
    branch: str,
    upstream_sha: str,
    runner: GitRunner,
) -> str | None:
    try:
        state = inspect_sdd_repository(repo_root, runner)
    except Exception as exc:  # noqa: BLE001 - fail closed
        return f"could not inspect the reset checkout: {safe_git_error_text(exc)}"
    problems = sdd_state_blockers(state, branch)
    if state.status_porcelain:
        problems.append("worktree or index is not clean after reset")
    if state.head != upstream_sha:
        problems.append(f"HEAD is {state.head!r}, expected upstream {upstream_sha!r}")
    if problems:
        return "managed reset could not be verified: " + "; ".join(problems)
    return None


def managed_recovery_failure(
    repo_root: Path,
    *,
    original: SddIntegrationOutcome,
    detail: str,
    runner: GitRunner,
    expected_branch: str | None,
    recovery_ref: str | None = None,
    force_unsafe: bool = False,
) -> SddIntegrationOutcome:
    try:
        state = inspect_sdd_repository(repo_root, runner)
    except Exception:
        healthy = False
    else:
        healthy = not force_unsafe and not sdd_state_blockers(state, expected_branch)
    return SddIntegrationOutcome(
        (
            SddIntegrationStatus.RECOVERY_FAILED
            if healthy
            else SddIntegrationStatus.UNRECOVERABLE
        ),
        upstream_present=original.upstream_present,
        error=recovery_error(original, detail),
        recovery_ref=recovery_ref,
    )


def recovery_error(original: SddIntegrationOutcome, detail: str) -> str:
    original_detail = original.error or original.status.value
    return f"{original_detail}; machine-managed recovery failed: {detail}"


def machine_recovery_cooldown_seconds() -> float:
    try:
        from sase.sdd._integration_marker import bead_refresh_ttl_seconds

        refresh_ttl = bead_refresh_ttl_seconds()
    except Exception:
        refresh_ttl = 0.0
    return max(_DEFAULT_RECOVERY_COOLDOWN_SECONDS, refresh_ttl)


@contextmanager
def already_locked(_repo_root: Path) -> Iterator[bool]:
    yield True
