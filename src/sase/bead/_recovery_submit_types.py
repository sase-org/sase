"""The vocabulary of recovery submission: env carriers, outcomes, and records.

Every other recovery-submit module builds on these names, so this one imports
none of its siblings.
"""

from __future__ import annotations

from dataclasses import dataclass

from sase.core.recovery_facade import RecoveryClaim
from sase.procs.models import Proc

SASE_RECOVERY_CLOSE_TOKEN_ENV = "SASE_RECOVERY_CLOSE_TOKEN"
"""Env carrier for the recovery-only expected-close-token guard.

The recovery proc sets this; the ``sase bead work`` entry point converts it
into a :class:`RecoveryLaunchGuard`. Manual runs never set it, so normal
bead-work behavior is unchanged.
"""

SASE_RECOVERY_REARM_BOOT_ID_ENV = "SASE_RECOVERY_REARM_BOOT_ID"
"""Env carrier for the re-arm guard: the boot ID the re-arm was claimed for.

The re-arm proc sets this instead of :data:`SASE_RECOVERY_CLOSE_TOKEN_ENV`.
A run that carries both refuses to launch.
"""

SASE_RECOVERY_PROJECT_ENV = "SASE_RECOVERY_PROJECT"
"""Env carrier for the project key the claim was published under.

Both proc kinds set it beside their guard. The proc runs in a leased checkout
of the epic's own project, where bead routing finds the epic locally and never
names a project, so the guard would otherwise not know which one to verify.
"""

RECOVERY_GUARD_KIND_ZOMBIE = "zombie"
RECOVERY_GUARD_KIND_REARM = "rearm"

RECOVERY_PROC_ORIGIN = "axe"
RECOVERY_LEASE_WORKFLOW = "epic-recovery"
RECOVERY_LEASE_HOLDER = "epic-recovery"
RECOVERY_PROC_TAGS = ("epic-recovery",)
REARM_PROC_TAGS = ("epic-recovery", "epic-rearm")
REARM_CLOSE_TOKEN_PREFIX = "rearm:"

OUTCOME_SUBMITTED = "submitted"
OUTCOME_REPLAYED = "replayed"
OUTCOME_CONSUMED = "consumed"
OUTCOME_ABORTED = "aborted"

REASON_PROC_ACTIVE = "proc_already_active"
REASON_PROC_TERMINAL = "proc_already_terminal"
REASON_SUBMIT_CONFLICT = "submit_conflict"
REASON_UNSUPPORTED_CORE = "unsupported_core_binding"
REASON_PROC_LOOKUP_FAILED = "proc_lookup_failed"
REASON_NO_BOOT_ID = "no_boot_id"


class RecoveryGuardError(RuntimeError):
    """A recovery or re-arm guard refused submission or launch."""


@dataclass(frozen=True, slots=True)
class RecoveryLaunchGuard:
    """Execution-time guard for one recovery or re-arm launch.

    ``project`` is the durable project identity. ``kind`` picks the check:

    - ``zombie``: ``expected_close_token`` is the close event the recovery
      claim was published for. The guard passes only while the shared zombie
      predicate still reports the epic as an eligible zombie with that exact
      token.
    - ``rearm``: ``rearm_boot_id`` is the boot the re-arm was claimed for. The
      guard passes only while that is still the current boot and the re-arm
      reducer, in guard mode, still returns ``rearm`` for the epic.
    """

    project: str
    expected_close_token: str = ""
    kind: str = RECOVERY_GUARD_KIND_ZOMBIE
    rearm_boot_id: str = ""


@dataclass(frozen=True, slots=True)
class RecoverySubmission:
    """Outcome of one recovery submission attempt.

    ``outcome`` is ``submitted`` (fresh proc), ``replayed`` (the existing
    active proc for this token), ``consumed`` (the token already has a
    terminal proc; never relaunched), or ``aborted`` (no proc touched).
    ``proc`` is the submitted, replayed, or consumed row when known.
    """

    outcome: str
    reason: str
    proc_id: str
    proc: Proc | None = None
    claim: RecoveryClaim | None = None
    diagnostic: str | None = None


def aborted_submission(
    *,
    proc_id: str,
    reason: str,
    claim: RecoveryClaim | None = None,
    diagnostic: str | None = None,
) -> RecoverySubmission:
    """Return an ``aborted`` submission outcome."""
    return RecoverySubmission(
        outcome=OUTCOME_ABORTED,
        reason=reason,
        proc_id=proc_id,
        claim=claim,
        diagnostic=diagnostic,
    )
