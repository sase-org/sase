"""Git subprocess primitives and working-tree status queries.

Every read-only query here runs ``subprocess.run`` directly. Mutating
operations (add, commit, reset) funnel through :func:`run_git`, which retries
around a contended ``index.lock``.

Read-only status queries (:func:`git_changed_files`, :func:`git_status_records`)
must pass ``--no-optional-locks``. Without it, ``git status`` still takes
git's optional index lock so it can write back refreshed stat data, which
contends with writers for shared checkouts (the machine-wide agents prompt
archive, primary SDD sidecars) that many agents scan concurrently.
``git_status_records`` uses the same 10s bound as workspace-retention settle
probes so a loaded sidecar is not captured as an empty fingerprint.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from sase.git_lock_retry import run_with_git_lock_retry

from .commit_finalizer_git_paths import (
    is_sase_reserved_status_path,
    normalize_path,
    normalize_status_path,
)

_GIT_TIMEOUT_SECONDS = 5
# Match workspace-retention settle probes so a loaded agents sidecar is not
# captured as an empty fingerprint while settle later lists the same dirt.
_GIT_STATUS_TIMEOUT_SECONDS = 10

UNKNOWN_HEAD_SENTINEL = "<unknown-head>"


@dataclass(frozen=True)
class GitStatusRecord:
    """One ``git status --porcelain=v1`` entry: its ``XY`` code and path."""

    xy: str
    path: str


def run_git(
    repo_dir: str,
    args: list[str],
    *,
    timeout: int = _GIT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str] | None:
    """Run a mutating git command, retrying around a contended index lock."""

    try:
        result, _outcome = run_with_git_lock_retry(
            lambda: subprocess.run(
                ["git", "-C", repo_dir, *args],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            ),
            cwd=repo_dir,
        )
        return result
    except Exception:
        return None


def git_changed_files(repo_dir: str) -> list[str]:
    repo_dir = normalize_path(repo_dir)
    if not Path(repo_dir).is_dir():
        return []
    try:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                repo_dir,
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except Exception:
        return []
    if result.returncode != 0:
        return []
    return changed_files_from_git_status(result.stdout)


def changed_files_from_git_status(status_text: str) -> list[str]:
    """Parse porcelain status output, dropping SASE-reserved metadata paths."""

    changed: list[str] = []
    for raw_line in status_text.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        path = line[3:] if len(line) > 3 else line
        is_rename = len(line) >= 2 and bool({"R", "C"} & set(line[:2]))
        if is_sase_reserved_status_path(path, is_rename=is_rename):
            continue
        changed.append(path)
    return changed


def git_status_records(repo_dir: str) -> list[GitStatusRecord]:
    """Return every porcelain status entry, or ``[]`` when git is unusable."""

    try:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                repo_dir,
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_STATUS_TIMEOUT_SECONDS,
        )
    except Exception:
        return []
    if result.returncode != 0:
        return []

    records: list[GitStatusRecord] = []
    for raw_line in result.stdout.splitlines():
        line = raw_line.rstrip()
        if len(line) < 4:
            return []
        records.append(GitStatusRecord(xy=line[:2], path=line[3:]))
    return records


def dirty_path_fingerprints(repo_dir: str) -> dict[str, tuple[str, str | None]]:
    """Map each currently dirty path in *repo_dir* to an ``(xy, content_hash)`` pair.

    Used to compare a run-start baseline against the live worktree: a path is
    provably unchanged since the baseline only when both its git status code
    and its content hash still match.
    """
    repo_dir = normalize_path(repo_dir)
    fingerprints: dict[str, tuple[str, str | None]] = {}
    for record in git_status_records(repo_dir):
        key = normalize_status_path(record.path)
        fingerprints[key] = (record.xy, _git_hash_object(repo_dir, key))
    return fingerprints


def split_pre_existing_changed_files(
    repo_dir: str,
    changed_files: list[str],
    baseline_fingerprints: dict[str, tuple[str, str | None]] | None,
) -> tuple[list[str], list[str]]:
    """Split *changed_files* into (still relevant, unchanged-since-baseline).

    A path that was dirty at baseline and has since been edited again keeps
    its current status/hash and so stays on the "still relevant" side.
    """
    if not baseline_fingerprints:
        return list(changed_files), []

    current_fingerprints: dict[str, tuple[str, str | None]] | None = None
    still: list[str] = []
    pre_existing: list[str] = []
    for entry in changed_files:
        key = normalize_status_path(entry)
        baseline_fp = _baseline_fingerprint_for_path(key, baseline_fingerprints)
        if baseline_fp is None:
            still.append(entry)
            continue
        if current_fingerprints is None:
            current_fingerprints = dirty_path_fingerprints(repo_dir)
        if key in baseline_fingerprints:
            if current_fingerprints.get(key) == tuple(baseline_fp):
                pre_existing.append(entry)
            else:
                still.append(entry)
            continue
        current = current_fingerprints.get(key)
        if current is not None and "?" in current[0]:
            pre_existing.append(entry)
        else:
            still.append(entry)
    return still, pre_existing


def _baseline_fingerprint_for_path(
    key: str,
    baseline_fingerprints: dict[str, tuple[str, str | None]],
) -> tuple[str, str | None] | None:
    """Return the baseline fingerprint that covers *key*.

    ``git status --untracked-files=all`` lists files; a shorter listing can
    record only the untracked parent directory. A descendant of that
    directory is still the same pre-existing dirt.
    """

    direct = baseline_fingerprints.get(key)
    if direct is not None:
        return direct
    parts = key.strip("/").split("/")
    for index in range(len(parts) - 1, 0, -1):
        ancestor = "/".join(parts[:index])
        for candidate in (ancestor, f"{ancestor}/"):
            fingerprint = baseline_fingerprints.get(candidate)
            if fingerprint is None:
                continue
            xy = fingerprint[0]
            if "?" in xy:
                return fingerprint
    return None


def git_head_commit_id(repo_dir: str) -> str:
    """Return *repo_dir*'s HEAD commit id, or the unknown-head sentinel."""

    try:
        result = subprocess.run(
            ["git", "-C", repo_dir, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        return UNKNOWN_HEAD_SENTINEL
    if result.returncode != 0:
        return UNKNOWN_HEAD_SENTINEL
    return result.stdout.strip() or UNKNOWN_HEAD_SENTINEL


def git_upstream_ahead_count(repo_dir: str) -> int | None:
    """Return how many commits ``HEAD`` is ahead of its upstream.

    ``None`` means the repo has no configured upstream (or the lookup
    failed), distinguishing "no upstream to compare against" from "zero
    commits ahead."
    """
    try:
        result = subprocess.run(
            ["git", "-C", repo_dir, "rev-list", "--count", "@{upstream}..HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    text = result.stdout.strip()
    if not text.isdigit():
        return None
    return int(text)


def _git_fetch_origin(repo_dir: str, *, timeout: int = 60) -> bool:
    """Best-effort ``git fetch origin``; never raises."""

    try:
        result = subprocess.run(
            ["git", "-C", repo_dir, "fetch", "origin"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except Exception:
        return False
    return result.returncode == 0


def _git_ref_exists(repo_dir: str, ref: str) -> bool:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                repo_dir,
                "rev-parse",
                "--verify",
                "--quiet",
                f"{ref}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        return False
    return result.returncode == 0


def _git_remote_tracking_ref(repo_dir: str) -> str | None:
    """Resolve HEAD's upstream or the remote default branch, if any."""

    try:
        upstream = subprocess.run(
            [
                "git",
                "-C",
                repo_dir,
                "rev-parse",
                "--abbrev-ref",
                "--symbolic-full-name",
                "@{upstream}",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        upstream = None  # type: ignore[assignment]
    if upstream is not None and upstream.returncode == 0:
        ref = upstream.stdout.strip()
        if ref and ref != "@{upstream}" and _git_ref_exists(repo_dir, ref):
            return ref
    try:
        branch_out = subprocess.run(
            ["git", "-C", repo_dir, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        branch_out = None  # type: ignore[assignment]
    if branch_out is not None and branch_out.returncode == 0:
        branch = branch_out.stdout.strip()
        if branch and branch != "HEAD":
            candidate = f"origin/{branch}"
            if _git_ref_exists(repo_dir, candidate):
                return candidate
    try:
        head_ref = subprocess.run(
            ["git", "-C", repo_dir, "symbolic-ref", "refs/remotes/origin/HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        head_ref = None  # type: ignore[assignment]
    if head_ref is not None and head_ref.returncode == 0:
        ref = head_ref.stdout.strip()
        if ref.startswith("refs/remotes/"):
            candidate = ref[len("refs/remotes/") :]
            if candidate and _git_ref_exists(repo_dir, candidate):
                return candidate
    for candidate in ("origin/main", "origin/master"):
        if _git_ref_exists(repo_dir, candidate):
            return candidate
    return None


@dataclass(frozen=True)
class UnpushedCommitScan:
    """Unpushed commits plus whether a remote tracking ref resolved.

    ``records == ()`` is ambiguous on its own: it can mean HEAD is not
    ahead, or that no remote baseline exists to compare against. Check
    :attr:`remote_missing` to tell those apart.
    """

    records: tuple[tuple[str, str, str], ...]
    remote_tracking_ref: str | None

    @property
    def remote_missing(self) -> bool:
        return self.remote_tracking_ref is None


def git_remote_tracking_ref(repo_dir: str) -> str | None:
    """Public alias for :func:`_git_remote_tracking_ref`."""

    return _git_remote_tracking_ref(repo_dir)


def scan_unpushed_commits(repo_dir: str, *, fetch: bool = True) -> UnpushedCommitScan:
    """Scan commits in ``remote..HEAD``, distinguishing a missing remote.

    Fetches ``origin`` first when *fetch* is true (best-effort), then
    compares against the upstream or remote default branch.
    """

    if fetch:
        _git_fetch_origin(repo_dir)
    ref = _git_remote_tracking_ref(repo_dir)
    if ref is None:
        return UnpushedCommitScan(records=(), remote_tracking_ref=None)
    return UnpushedCommitScan(
        records=git_log_commit_records(repo_dir, f"{ref}..HEAD"),
        remote_tracking_ref=ref,
    )


def git_log_commit_records(
    repo_dir: str, revision: str
) -> tuple[tuple[str, str, str], ...]:
    """Return ``(sha, tree, message)`` triples for *revision*, oldest first.

    The tree id lets a caller content-match a commit against a run-owned
    ledger entry even when the recorded SHA no longer resolves (a rebase
    moved it after the ledger entry was written).
    """

    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                repo_dir,
                "log",
                "--reverse",
                "-z",
                "--format=%H%x1f%T%x1f%B",
                revision,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        return ()
    if result.returncode != 0:
        return ()
    records: list[tuple[str, str, str]] = []
    for raw in result.stdout.split("\0"):
        if "\x1f" not in raw:
            continue
        sha, _, rest = raw.partition("\x1f")
        tree, _, message = rest.partition("\x1f")
        if not message.strip():
            continue
        records.append((sha.strip(), tree.strip(), message))
    return tuple(records)


def git_show_head_file(repo_dir: str, path: str) -> str | None:
    """Return *path*'s content at HEAD, or ``None`` when it cannot be read."""

    try:
        result = subprocess.run(
            ["git", "-C", repo_dir, "show", f"HEAD:{path}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def _git_hash_object(repo_dir: str, rel_path: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", repo_dir, "hash-object", "--", rel_path],
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None
