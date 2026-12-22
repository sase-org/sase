"""Opened checkouts whose dirty-path baseline could not be captured."""

from __future__ import annotations

from pathlib import Path

from sase._linked_repo_markers import opened_repo_records
from sase.llm_provider.commit_finalizer_baseline import DirtyBaseline
from sase.llm_provider.commit_finalizer_git import normalize_path


def baseline_capture_failures(
    root: Path | None, baseline: DirtyBaseline | None
) -> dict[str, str]:
    """Map each checkout with no usable baseline to its recorded capture error.

    A capture can fail when the run opens a repository, for example on a file
    write error. The host then has no evidence of what was dirty beforehand, so
    readers must report unknown ownership instead of citing a baseline that does
    not exist. A record covering the checkout wins over the stored error, even
    when its fingerprints are empty: nothing was dirty is valid evidence.
    """
    covered = {normalize_path(path) for path in baseline or ()}
    failures: dict[str, str] = {}
    for record in opened_repo_records(root).values():
        error = record.get("baseline_error")
        workspace_dir = record.get("workspace_dir")
        if not error or not workspace_dir:
            continue
        path = normalize_path(workspace_dir)
        if path not in covered:
            failures[path] = error
    return failures


__all__ = ["baseline_capture_failures"]
