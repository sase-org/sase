"""Idempotent recovery submission for zombie and reboot-killed epics.

This module consumes the published recovery-claim permit from
:mod:`sase.bead.recovery` without changing its identity or cutoff rules, and
submits one stable proc per ``(project, epic, close-token)`` event through an
operational lease with origin ``axe``. The proc executes the normal bead-work
launch path (``sase bead work <epic-id> --yes-to-all``) with an execution-time
guard, so an epic that stopped qualifying after scheduling aborts before any
cleanup or agent spawn.

Two kinds of event share the claim, replay, consumed, and conflict handling:

- **Zombie recovery** (:func:`submit_recovery_launch`) keys the claim by the
  zombie close token and guards with :func:`check_recovery_close_token`. A
  retry with all phases closed launches only the land agent.
- **Re-arm** (:func:`submit_rearm_launch`) keys the claim by
  ``rearm:<boot_id>``, so it fires at most once per epic per boot, and guards
  with :func:`sase.bead.epic_rearm.check_rearm_guard`. It relaunches the
  epic's waiters that a reboot killed, under their original names.

Crash replay never mints a new proc identity: the proc id, request
fingerprint, and concurrency keys are pure functions of the claim key, so a
repeated call after a completed or failed proc returns the consumed row, a
concurrent or restarted call replays the active row, and only a missing row
reaches the store. The bounded ``epic_liveness`` AXE job
(:mod:`sase.scripts.sase_chop_epic_liveness`) is the periodic caller.

This module is the front door: every consumer imports from here. The
implementation lives in focused siblings:

- :mod:`sase.bead._recovery_submit_types` — env carriers, outcomes, and records
- :mod:`sase.bead._recovery_submit_identity` — deterministic proc identity
- :mod:`sase.bead._recovery_submit_guard` — the execution-time guards
- :mod:`sase.bead._recovery_submit_permit` — publish, then submit or replay
- :mod:`sase.bead._recovery_submit_zombie` — the zombie recovery launch
- :mod:`sase.bead._recovery_submit_rearm` — the re-arm launch
"""

from __future__ import annotations

from sase.bead._recovery_submit_guard import (
    check_recovery_close_token,
    recovery_guard_from_env,
)
from sase.bead._recovery_submit_identity import (
    claim_replays_under,
    default_owner_machine,
)
from sase.bead._recovery_submit_rearm import submit_rearm_launch
from sase.bead._recovery_submit_types import (
    OUTCOME_ABORTED,
    OUTCOME_CONSUMED,
    OUTCOME_REPLAYED,
    OUTCOME_SUBMITTED,
    REARM_CLOSE_TOKEN_PREFIX,
    REARM_PROC_TAGS,
    REASON_NO_BOOT_ID,
    REASON_PROC_ACTIVE,
    REASON_PROC_LOOKUP_FAILED,
    REASON_PROC_TERMINAL,
    REASON_SUBMIT_CONFLICT,
    REASON_UNSUPPORTED_CORE,
    RECOVERY_GUARD_KIND_REARM,
    RECOVERY_GUARD_KIND_ZOMBIE,
    RECOVERY_LEASE_HOLDER,
    RECOVERY_LEASE_WORKFLOW,
    RECOVERY_PROC_ORIGIN,
    RECOVERY_PROC_TAGS,
    SASE_RECOVERY_CLOSE_TOKEN_ENV,
    SASE_RECOVERY_PROJECT_ENV,
    SASE_RECOVERY_REARM_BOOT_ID_ENV,
    RecoveryGuardError,
    RecoveryLaunchGuard,
    RecoverySubmission,
)
from sase.bead._recovery_submit_zombie import submit_recovery_launch

__all__ = [
    "OUTCOME_ABORTED",
    "OUTCOME_CONSUMED",
    "OUTCOME_REPLAYED",
    "OUTCOME_SUBMITTED",
    "REARM_CLOSE_TOKEN_PREFIX",
    "REARM_PROC_TAGS",
    "REASON_NO_BOOT_ID",
    "REASON_PROC_ACTIVE",
    "REASON_PROC_LOOKUP_FAILED",
    "REASON_PROC_TERMINAL",
    "REASON_SUBMIT_CONFLICT",
    "REASON_UNSUPPORTED_CORE",
    "RECOVERY_GUARD_KIND_REARM",
    "RECOVERY_GUARD_KIND_ZOMBIE",
    "RECOVERY_LEASE_HOLDER",
    "RECOVERY_LEASE_WORKFLOW",
    "RECOVERY_PROC_ORIGIN",
    "RECOVERY_PROC_TAGS",
    "SASE_RECOVERY_CLOSE_TOKEN_ENV",
    "SASE_RECOVERY_PROJECT_ENV",
    "SASE_RECOVERY_REARM_BOOT_ID_ENV",
    "RecoveryGuardError",
    "RecoveryLaunchGuard",
    "RecoverySubmission",
    "check_recovery_close_token",
    "claim_replays_under",
    "default_owner_machine",
    "recovery_guard_from_env",
    "submit_rearm_launch",
    "submit_recovery_launch",
]
