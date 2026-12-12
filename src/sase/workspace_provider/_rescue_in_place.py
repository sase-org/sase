"""Preserve-then-settle rescue for checkouts that stay in place.

An in-place checkout or reset rarely drops a commit, but that is only known
afterwards. So preservation bundles first and stays silent, and settlement asks
Git whether the protected commits are still reachable: if so the bundle was
redundant and is deleted, otherwise the entry is kept and announced.

Callers that delete or replace the whole checkout use
``preserve_local_commits`` directly. There every local ref really goes away.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from sase.workspace_provider._rescue_git import preserve_local_commits
from sase.workspace_provider._rescue_git_commands import run_git
from sase.workspace_provider._rescue_store import (
    RescueRecord,
    notify_rescue,
    sanitize_label,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class InPlacePreservation:
    """A silent rescue entry waiting for its checkout to finish or fail."""

    repo_root: Path
    workspace_dir: Path
    label: str
    reason: str
    record: RescueRecord


def preserve_before_in_place_move(
    repo_root: str | Path,
    *,
    workspace_dir: str | Path,
    workspace_num: int,
    label: str,
    reason: str,
    target_branch: str,
) -> InPlacePreservation | None:
    """Bundle the local-only commits that checking out *target_branch* can drop.

    That is a detached HEAD, the checked-out branch, and *target_branch*.
    Returns ``None`` when they hold nothing unpublished. Raises when that cannot
    be proved or the bundle fails; the caller must then leave the checkout
    alone. Pass the result to :func:`settle_in_place_move` once the checkout has
    finished or failed.
    """
    record = preserve_local_commits(
        repo_root,
        workspace_dir=workspace_dir,
        workspace_num=workspace_num,
        label=label,
        reason=reason,
        in_place_target=target_branch,
        require_git_repo=True,
    )
    if record is None:
        return None
    return InPlacePreservation(
        repo_root=Path(repo_root),
        workspace_dir=Path(workspace_dir),
        label=sanitize_label(label),
        reason=reason,
        record=record,
    )


def settle_in_place_move(preserved: InPlacePreservation | None) -> None:
    """Delete a redundant in-place rescue entry, or announce a real loss.

    Never raises, so it is safe in a ``finally`` around the checkout. Anything
    short of proof that the commits survived keeps the entry and announces it.
    """
    if preserved is None:
        return
    record = preserved.record
    try:
        survived = _protected_commits_survived(preserved)
    except Exception:  # noqa: BLE001 - an unproven survival counts as a loss.
        logger.warning(
            "Could not settle workspace rescue %s", record.rescue_dir, exc_info=True
        )
        survived = False
    if survived:
        shutil.rmtree(record.rescue_dir, ignore_errors=True)
        print(
            "Local commits are still in the checkout; "
            f"removed redundant rescue entry {record.rescue_dir}"
        )
        return
    notify_rescue(
        record,
        label=preserved.label,
        reason=preserved.reason,
        workspace_dir=preserved.workspace_dir,
    )


def _protected_commits_survived(preserved: InPlacePreservation) -> bool:
    """Whether a ref in the checkout still reaches every protected commit."""
    protected = preserved.record.protected_shas
    if not protected:
        return False
    # ``--all`` includes HEAD. Rescue temp refs are normally gone by now, but
    # one that outlived a failed delete must not pass for a surviving ref.
    dropped = run_git(
        preserved.repo_root,
        "rev-list",
        "-1",
        *protected,
        "--not",
        "--exclude=refs/sase/rescue-tmp/*",
        "--all",
    )
    if dropped.returncode != 0:
        logger.warning(
            "Could not check which local commits left %s: %s",
            preserved.repo_root,
            (dropped.stderr or dropped.stdout or "unknown Git error").strip(),
        )
        return False
    return not (dropped.stdout or "").strip()
