"""Local Git persistence for bead stores.

This module is the stable import path. The implementation lives in private sibling
modules and its public names are re-exported here:

- :mod:`sase.bead._sync_git_repo` — Git root lookup, ``HEAD``, and the store write lock.
- :mod:`sase.bead._sync_git_changes` — uncommitted bead-state enumeration.
- :mod:`sase.bead._sync_git_write` — locked staging and the shared commit transaction.
- :mod:`sase.bead._sync_git_commits` — the commit for each bead lifecycle event.
"""

from __future__ import annotations

from sase.bead._sync_git_changes import (
    BeadWorkLaunchCommitError,
    bead_state_is_clean,
)
from sase.bead._sync_git_commits import (
    commit_bead_claim,
    commit_bead_claim_reconciliation,
    commit_bead_claim_release,
    commit_commit_expectation_note,
    commit_epic_creation_rollback,
    commit_epic_graph_checkpoint,
    commit_external_issue_mirror,
    commit_failed_close_recovery,
    commit_failed_work_launch_recovery,
    commit_saved_work_note,
    commit_recovery_records,
    commit_task_work_launch,
)
from sase.bead._sync_git_repo import (
    bead_store_head_sha,
    bead_store_write_lock,
    find_git_root,
    relative_pathspec,
)
from sase.bead._sync_git_write import git_sync

__all__ = [
    "BeadWorkLaunchCommitError",
    "bead_state_is_clean",
    "bead_store_head_sha",
    "bead_store_write_lock",
    "commit_bead_claim",
    "commit_bead_claim_reconciliation",
    "commit_bead_claim_release",
    "commit_commit_expectation_note",
    "commit_epic_creation_rollback",
    "commit_epic_graph_checkpoint",
    "commit_external_issue_mirror",
    "commit_failed_close_recovery",
    "commit_failed_work_launch_recovery",
    "commit_saved_work_note",
    "commit_recovery_records",
    "commit_task_work_launch",
    "find_git_root",
    "git_sync",
    "relative_pathspec",
]
