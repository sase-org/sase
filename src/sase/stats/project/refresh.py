"""Check code repos against origin, then confirm the commits core counted.

The check fetches only a default branch whose tip is missing locally. It never
touches files, local branches, tags, the checkout, or ``FETCH_HEAD``. A repo is
confirmed by the commit core measured, not by any git exit code or ref name.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any

from sase.noninteractive_subprocess import run_noninteractive
from sase.vcs_log.fetch_cache import record_successful_fetches
from sase.workspace_provider.utils import non_interactive_git_env

from .models import (
    TIMED_OUT_REASON,
    ProjectStatsFreshness,
    ProjectStatsFreshnessStatus,
    ProjectStatsRefreshMode,
    ProjectStatsRepo,
    ProjectStatsRepoFreshness,
    ProjectStatsRepoFreshnessStatus,
)
from .request import ProjectStatsRequest
from .view import ProjectStatsView

_RefreshProgress = Callable[[int, int], None]

_UNREACHABLE = "unreachable"
_ACCESS_DENIED = "access denied"
_FETCH_TIMED_OUT = "fetch timed out"
_FETCH_FAILED = "fetch failed"
_NO_DEFAULT_BRANCH = "no default branch"
_CHECK_FAILED = "check failed"

_MAX_PARALLEL = 24
_CHECK_ASK_SECONDS = 5.0
_FETCH_ASK_SECONDS = 30.0
_FETCH_SECONDS = 30.0
_LOCAL_SECONDS = 30.0
_UNKNOWN_OPTION_EXIT = 129

_GIT_SCRUB_KEYS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
)
_HEADS_PREFIX = "refs/heads/"
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
# Characters git forbids in a ref name; in a refspec they would mean more.
_BRANCH_FORBIDDEN = re.compile(r"[\s~^:?*\[\\]")
# Git 2.29 and newer. Older versions reject the first two with a usage error.
_MODERN_FETCH_OPTIONS = (
    "--no-write-fetch-head",
    "--no-auto-maintenance",
    "--no-recurse-submodules",
)
# SSH prints "correct access rights" for every failure, so test these in order.
_UNREACHABLE_TEXT = (
    "could not resolve",
    "temporary failure in name resolution",
    "connection refused",
    "connection timed out",
    "connection reset",
    "connection closed",
    "operation timed out",
    "network is unreachable",
    "no route to host",
    "failed to connect",
    "couldn't connect",
    "kex_exchange_identification",
    "does not appear to be a git repository",
)
_ACCESS_DENIED_TEXT = (
    "permission denied",
    "authentication failed",
    "could not read username",
    "could not read password",
    "terminal prompts disabled",
    "host key verification failed",
    "access denied",
    "repository not found",
    "returned error: 401",
    "returned error: 403",
)


@dataclass(frozen=True, slots=True)
class _CloneCheck:
    """What origin said about one clone, and whether the clone caught up."""

    branch: str | None = None
    remote_commit: str | None = None
    answered_at: float | None = None
    was_behind: bool = False
    no_origin: bool = False
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _Clone:
    """One distinct clone path and every project row it backs."""

    path: str
    name: str
    members: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class _ProjectStatsRefresh:
    """A request pinned to the checked branches, plus the raw check results."""

    request: ProjectStatsRequest
    mode: ProjectStatsRefreshMode
    clones: tuple[_Clone, ...] = ()
    checks: Mapping[str, _CloneCheck] = field(default_factory=dict)


def refresh_project_repos(
    request: ProjectStatsRequest,
    mode: ProjectStatsRefreshMode,
    *,
    on_progress: _RefreshProgress | None = None,
) -> _ProjectStatsRefresh:
    """Bring each distinct code-repo clone level with origin's default branch.

    ``check`` fetches only what is missing, ``fetch`` always fetches and waits
    longer for an answer, and ``skip`` runs no command at all.
    """
    clones = _distinct_clones(request.data)
    if mode == "skip" or not clones:
        return _ProjectStatsRefresh(request=request, mode=mode, clones=clones)
    checks = _run_checks([clone.path for clone in clones], mode, on_progress)
    return _ProjectStatsRefresh(
        request=replace(request, data=_pin_branches(request.data, checks)),
        mode=mode,
        clones=clones,
        checks=checks,
    )


def confirm_project_refresh(
    view: ProjectStatsView, refresh: _ProjectStatsRefresh
) -> ProjectStatsView:
    """Attach freshness by comparing each counted commit with origin's answer."""
    measured = {
        (project.key, repo.id): repo
        for project in view.projects
        for repo in project.repos
    }
    known = {(row.project, row.repo_id): row.checked_at for row in view.repo_checks}
    shown = {project.key for project in view.projects}
    rows: list[ProjectStatsRepoFreshness] = []
    confirmed: dict[tuple[str, str], float] = {}
    for clone in refresh.clones:
        members = tuple(item for item in clone.members if item[0] in shown)
        if not members:
            continue
        check = refresh.checks.get(clone.path)
        repos = [measured.get(member) for member in members]
        status, reason = _repo_status(clone.path, check, repos)
        stamps = [known[member] for member in members if member in known]
        if (
            status in {"current", "updated"}
            and check is not None
            and check.answered_at is not None
        ):
            stamps.append(int(check.answered_at))
            for ref in ("origin/HEAD", f"origin/{check.branch}"):
                confirmed[(clone.path, ref)] = check.answered_at
        rows.append(
            ProjectStatsRepoFreshness(
                repo=clone.name,
                status=status,
                members=members,
                branch=None if check is None else check.branch,
                remote_commit=None if check is None else check.remote_commit,
                counted_commit=_counted_commit(repos),
                last_checked_at=max(stamps) if stamps else None,
                reason=reason,
            )
        )
    record_successful_fetches(confirmed)
    return replace(
        view,
        freshness=ProjectStatsFreshness(
            status=_overall_status(refresh, rows), mode=refresh.mode, repos=tuple(rows)
        ),
    )


def _distinct_clones(data: Mapping[str, Any]) -> tuple[_Clone, ...]:
    clones: dict[str, _Clone] = {}
    for project in data["projects"]:
        for repo in project.get("code_repos") or ():
            # A missing directory is already reported as ``not_cloned``.
            if not repo["path"] or not Path(repo["path"]).is_dir():
                continue
            member = (project["key"], repo["id"])
            key = os.path.realpath(repo["path"])
            current = clones.get(key)
            clones[key] = (
                _Clone(path=key, name=repo["name"], members=(member,))
                if current is None
                else replace(current, members=(*current.members, member))
            )
    return tuple(clones.values())


def _pin_branches(
    data: dict[str, Any], checks: Mapping[str, _CloneCheck]
) -> dict[str, Any]:
    """Prefer the branch origin named, keeping the default order as fallback.

    Core rejects some legal branch names, and a failed first fetch leaves the
    ref absent. Either would lose the count if this were the only candidate.
    """
    pinned = deepcopy(data)
    for project in pinned["projects"]:
        for repo in project.get("code_repos") or ():
            check = checks.get(os.path.realpath(repo["path"]))
            if check is None or check.branch is None:
                continue
            ref = _tracking_ref(check.branch)
            repo["ref_candidates"] = [
                ref,
                *(item for item in repo["ref_candidates"] if item != ref),
            ]
    return pinned


def _run_checks(
    paths: Sequence[str],
    mode: ProjectStatsRefreshMode,
    on_progress: _RefreshProgress | None,
) -> dict[str, _CloneCheck]:
    """Check every path in parallel, returning as soon as the last one ends.

    Git runs in its own session, so Ctrl-C reaches only this thread. Daemon
    threads let the process exit then; an executor's exit hook would wait.
    """
    todo: SimpleQueue[str] = SimpleQueue()
    done: SimpleQueue[tuple[str, _CloneCheck]] = SimpleQueue()
    for path in paths:
        todo.put(path)

    def work() -> None:
        while True:
            try:
                path = todo.get_nowait()
            except Empty:
                return
            done.put((path, _check_clone(path, mode)))

    if on_progress is not None:
        on_progress(len(paths), 0)
    for _ in range(min(_MAX_PARALLEL, len(paths))):
        threading.Thread(target=work, name="stats-origin-check", daemon=True).start()
    checks: dict[str, _CloneCheck] = {}
    while len(checks) < len(paths):
        path, check = done.get()
        checks[path] = check
        if on_progress is not None:
            on_progress(len(paths), len(checks))
    return checks


def _check_clone(path: str, mode: ProjectStatsRefreshMode) -> _CloneCheck:
    try:
        return _ask_and_fetch(path, mode)
    except Exception:
        # A dead worker would leave the caller waiting for this path forever.
        return _CloneCheck(reason=_CHECK_FAILED)


def _ask_and_fetch(path: str, mode: ProjectStatsRefreshMode) -> _CloneCheck:
    try:
        answer = _git(
            path,
            ("ls-remote", "--symref", "origin", "HEAD"),
            _FETCH_ASK_SECONDS if mode == "fetch" else _CHECK_ASK_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return _CloneCheck(reason=TIMED_OUT_REASON)
    if answer.returncode != 0:
        if _lacks_origin(path):
            return _CloneCheck(no_origin=True)
        return _CloneCheck(reason=_failure_reason(answer.stderr))
    answered_at = time.time()
    branch, commit = _parse_answer(answer.stdout)
    if branch is None or commit is None:
        return _CloneCheck(reason=_NO_DEFAULT_BRANCH)
    was_behind = not _contains(path, _tracking_ref(branch), commit)
    check = _CloneCheck(
        branch=branch,
        remote_commit=commit,
        answered_at=answered_at,
        was_behind=was_behind,
    )
    if mode == "fetch" or was_behind:
        return replace(check, reason=_fetch_branch(path, branch, commit))
    return check


def _fetch_branch(path: str, branch: str, commit: str) -> str | None:
    """Fetch one branch, returning a reason only if ``commit`` is still absent.

    Background jobs fetch these clones all day, so a fetch can lose a lock race
    while the branch is already right. The exit code is never the verdict.
    """
    deadline = time.monotonic() + _FETCH_SECONDS
    ref = _tracking_ref(branch)
    refspec = f"+{_HEADS_PREFIX}{branch}:{ref}"
    options: tuple[str, ...] = _MODERN_FETCH_OPTIONS
    retried = False
    while True:
        try:
            result = _git(
                path,
                ("fetch", "--quiet", "--no-tags", *options, "origin", refspec),
                max(0.0, deadline - time.monotonic()),
            )
        except subprocess.TimeoutExpired:
            return None if _contains(path, ref, commit) else _FETCH_TIMED_OUT
        if result.returncode == _UNKNOWN_OPTION_EXIT and options:
            options = ()
            continue
        if _contains(path, ref, commit):
            return None
        if result.returncode == 0 or retried:
            return _FETCH_FAILED
        retried = True


def _repo_status(
    path: str,
    check: _CloneCheck | None,
    repos: Sequence[ProjectStatsRepo | None],
) -> tuple[ProjectStatsRepoFreshnessStatus, str | None]:
    if check is None:
        return "skipped", None
    if check.no_origin:
        return "no_origin", None
    if check.remote_commit is not None and all(
        _counts(path, repo, check.remote_commit) for repo in repos
    ):
        return ("updated" if check.was_behind else "current"), None
    return "unconfirmed", check.reason or _CHECK_FAILED


def _counts(path: str, repo: ProjectStatsRepo | None, commit: str) -> bool:
    """Whether core measured this repo at ``commit`` or something newer."""
    if repo is None or repo.ref is None or repo.status not in {"ok", "partial"}:
        return False
    if repo.ref.commit == commit:
        return True
    try:
        return bool(repo.ref.commit) and _contains(path, repo.ref.commit, commit)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def _counted_commit(repos: Sequence[ProjectStatsRepo | None]) -> str | None:
    return next(
        (
            repo.ref.commit
            for repo in repos
            if repo is not None and repo.ref is not None and repo.ref.commit
        ),
        None,
    )


def _overall_status(
    refresh: _ProjectStatsRefresh, rows: Sequence[ProjectStatsRepoFreshness]
) -> ProjectStatsFreshnessStatus:
    if refresh.mode == "skip":
        return "skipped"
    if not any(row.status == "unconfirmed" for row in rows):
        return "confirmed"
    # Hidden repos count here: one answer from any of them proves a network.
    asked = [check for check in refresh.checks.values() if not check.no_origin]
    offline = all(check.reason in {TIMED_OUT_REASON, _UNREACHABLE} for check in asked)
    if offline and [check.reason for check in asked] != [TIMED_OUT_REASON]:
        return "offline"
    return "partial"


def _parse_answer(output: str) -> tuple[str | None, str | None]:
    """Read ``ref: refs/heads/<branch>\\tHEAD`` and ``<commit>\\tHEAD``."""
    branch: str | None = None
    commit: str | None = None
    for line in output.splitlines():
        value, _, name = line.partition("\t")
        if name != "HEAD":
            continue
        if value.startswith("ref: "):
            target = value.removeprefix("ref: ").strip()
            short = target.removeprefix(_HEADS_PREFIX)
            if short != target and short and not _BRANCH_FORBIDDEN.search(short):
                branch = short
        elif _COMMIT.fullmatch(value):
            commit = value
    return branch, commit


def _failure_reason(stderr: str) -> str:
    text = stderr.casefold()
    if any(marker in text for marker in _UNREACHABLE_TEXT):
        return _UNREACHABLE
    if any(marker in text for marker in _ACCESS_DENIED_TEXT):
        return _ACCESS_DENIED
    return _CHECK_FAILED


def _lacks_origin(path: str) -> bool:
    remotes = _git(path, ("remote",), _LOCAL_SECONDS)
    return remotes.returncode == 0 and "origin" not in remotes.stdout.split()


def _contains(path: str, tip: str, commit: str) -> bool:
    """Whether ``tip`` is ``commit`` or a descendant; false if either is absent."""
    result = _git(path, ("merge-base", "--is-ancestor", commit, tip), _LOCAL_SECONDS)
    return result.returncode == 0


def _tracking_ref(branch: str) -> str:
    return f"refs/remotes/origin/{branch}"


def _git(
    path: str, args: Sequence[str], timeout: float
) -> subprocess.CompletedProcess[str]:
    return run_noninteractive(("git", *args), cwd=path, env=_git_env(), timeout=timeout)


def _git_env() -> dict[str, str]:
    env = non_interactive_git_env()
    for key in _GIT_SCRUB_KEYS:
        env.pop(key, None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["LC_ALL"] = "C"
    return env


__all__ = [
    "confirm_project_refresh",
    "refresh_project_repos",
]
