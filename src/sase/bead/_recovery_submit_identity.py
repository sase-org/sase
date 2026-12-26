"""The deterministic identity of one recovery or re-arm event.

The proc id and request fingerprint are pure functions of the claim key, so a
crash replay finds the proc it already submitted instead of minting another.
"""

from __future__ import annotations

import socket

from sase.bead._recovery_submit_types import REARM_CLOSE_TOKEN_PREFIX
from sase.core.recovery_facade import RecoveryClaim, recovery_claim_key


def default_owner_machine() -> str:
    """Return this host's stable recovery-claim owner identity."""
    try:
        from sase.config.core import get_machine_name
    except Exception:  # noqa: BLE001 - config must never block a guard read.
        get_machine_name = None  # type: ignore[assignment]
    if get_machine_name is not None:
        try:
            configured = get_machine_name()
        except Exception:  # noqa: BLE001 - fall back to the hostname.
            configured = None
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
    return socket.gethostname().split(".", 1)[0].strip() or "local"


def recovery_proc_id(project_id: str, epic_id: str, close_token: str) -> str:
    """Return the deterministic proc id for one recovery event."""
    return f"epic-recovery-{recovery_claim_key(project_id, epic_id, close_token)}"


def recovery_request_fingerprint(
    project_id: str, epic_id: str, close_token: str
) -> str:
    """Return the deterministic request fingerprint for one recovery event."""
    return f"epic-recovery:{recovery_claim_key(project_id, epic_id, close_token)}"


def rearm_close_token(boot_id: str) -> str:
    """Return the claim close token for re-arming an epic in *boot_id*."""
    return f"{REARM_CLOSE_TOKEN_PREFIX}{boot_id}"


def rearm_proc_id(project_id: str, epic_id: str, boot_id: str) -> str:
    """Return the deterministic proc id for one (epic, boot) re-arm."""
    key = recovery_claim_key(project_id, epic_id, rearm_close_token(boot_id))
    return f"epic-rearm-{key}"


def rearm_request_fingerprint(project_id: str, epic_id: str, boot_id: str) -> str:
    """Return the deterministic request fingerprint for one re-arm."""
    key = recovery_claim_key(project_id, epic_id, rearm_close_token(boot_id))
    return f"epic-rearm:{key}"


def claim_replays_under(project: str, claim: RecoveryClaim) -> bool:
    """Return whether *project*'s own request for this event matches *claim*.

    A claim moved to *project* must not match. If it did, the owner would
    count as the winner again and could launch the consumed recovery twice.
    """
    epic_id, token = claim.epic_id, claim.close_token
    if token.startswith(REARM_CLOSE_TOKEN_PREFIX):
        boot_id = token.removeprefix(REARM_CLOSE_TOKEN_PREFIX)
        own = (
            rearm_proc_id(project, epic_id, boot_id),
            rearm_request_fingerprint(project, epic_id, boot_id),
        )
    else:
        own = (
            recovery_proc_id(project, epic_id, token),
            recovery_request_fingerprint(project, epic_id, token),
        )
    return (claim.proc_id, claim.request_fingerprint) == own
