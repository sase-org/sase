"""Parallel fetches of stale clones for batch evidence resolution."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sase.sdd.evidence_resolution_git import EvidenceGitRunner

# (kind, clone path, git fetch args, project key that asked for the fetch)
DeferredFetch = tuple[str, Path, tuple[str, ...], str | None]


class EvidenceFetches:
    """Track which clones one batch has fetched, so each is fetched at most once."""

    def __init__(self) -> None:
        self.fetched_documents: set[Path] = set()
        self.failed_documents: set[Path] = set()
        self.fetched_commits: set[Path] = set()
        self.failed_commits: set[Path] = set()

    def fetch_deferred(
        self,
        project_key: str,
        defer: list[DeferredFetch],
        *,
        git_runner: EvidenceGitRunner,
        remaining_timeout: Callable[[], float],
    ) -> None:
        """Fetch deferred clones in parallel, run project first, at most 8 at once."""
        by_path: dict[Path, tuple[tuple[str, ...], set[str], set[str | None]]] = {}
        for kind, path, args, owner in defer:
            key = Path(path)
            if key in by_path:
                prev_args, kinds, owners = by_path[key]
                kinds.add(kind)
                owners.add(owner)
                if len(args) < len(prev_args):
                    by_path[key] = (args, kinds, owners)
            else:
                by_path[key] = (args, {kind}, {owner})
        ordered = sorted(
            by_path.items(),
            key=lambda kv: (
                0 if project_key in kv[1][2] else 1,
                sorted(k or "" for k in kv[1][2])[0] if kv[1][2] else "",
                str(kv[0]),
            ),
        )
        if remaining_timeout() <= 0:
            for path, (_args, kinds, _owners) in ordered:
                if "doc" in kinds:
                    self.failed_documents.add(path)
                if "commit" in kinds:
                    self.failed_commits.add(path)
            return
        already = (
            set(self.fetched_documents)
            | set(self.fetched_commits)
            | set(self.failed_documents)
            | set(self.failed_commits)
        )
        todo = [
            (path, args, kinds)
            for path, (args, kinds, _o) in ordered
            if path not in already
        ]
        if not todo:
            return

        def op_for(args: tuple[str, ...]) -> str:
            return (
                "artifact.resolve.document_fetch"
                if len(args) == 4
                else "artifact.resolve.commit_fetch"
            )

        successes: set[Path] = set()
        failures: set[Path] = set()

        def _one(job: tuple[Path, tuple[str, ...], set[str]]) -> tuple[Path, bool]:
            path, args, _kinds = job
            try:
                result = git_runner(
                    path,
                    list(args),
                    network=True,
                    op=op_for(args),
                    remaining_timeout=remaining_timeout,
                )
            except Exception:
                return path, False
            if result.returncode != 0:
                return path, False
            stderr = str(result.stderr or "").lower()
            if result.returncode == 128 and "budget exhausted" in stderr:
                return path, False
            return path, result.returncode == 0

        with ThreadPoolExecutor(max_workers=8) as pool:
            for path, ok in pool.map(_one, todo):
                if ok:
                    successes.add(path)
                else:
                    failures.add(path)
        for path, (_args, kinds, _owners) in ordered:
            if path in successes:
                if "doc" in kinds:
                    self.fetched_documents.add(path)
                if "commit" in kinds:
                    self.fetched_commits.add(path)
            elif path in failures:
                if "doc" in kinds:
                    self.failed_documents.add(path)
                if "commit" in kinds:
                    self.failed_commits.add(path)


__all__ = ["DeferredFetch", "EvidenceFetches"]
