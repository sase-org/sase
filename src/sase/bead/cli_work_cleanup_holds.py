"""Keep agents that are held for recovery out of bead-work cleanup.

A hijack stops an agent but keeps its workspace, so its ``done.json`` reads as
finished while its work is not. Only the hijack ledger tells the two apart.
An agent that a restart is bringing back reads as dead until it runs again, and
only the restart record tells that it will. Relaunching such a slot would delete
the agent and run its phase twice.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead.cli_work_cleanup_types import BeadWorkSlot, CleanupTarget

if TYPE_CHECKING:
    from sase.core.agent_identity_facade import AgentIdentitySnapshot


def held_cleanup_target(
    slot: BeadWorkSlot,
    *,
    owner_name: str,
    identity: AgentIdentitySnapshot,
    held_name: str | None = None,
    artifacts_dir: str = "",
) -> CleanupTarget | None:
    """Return a ``PRESERVE`` target when an active hijack holds this owner.

    The hold may name the agent itself, any member of its session, or the turn
    in *artifacts_dir*. *held_name* looks up another agent, such as the retry a
    bead is assigned to, while the target keeps *owner_name*. The ledger is
    read on every call, so a hold that starts or ends during a launch counts.
    """
    record = _active_hijack(
        held_name or owner_name, artifacts_dir=artifacts_dir, identity=identity
    )
    if record is None:
        return None
    state = str(record["state"])
    agent_name = str(record.get("agent_name") or held_name or owner_name)
    return CleanupTarget(
        name=owner_name,
        action="PRESERVE",
        current_state=state.replace("_", " ").upper(),
        detail=_hold_detail(state, agent_name),
        expected_bead_id=slot.expected_bead_id,
        slot_id=slot.slot_id,
        artifacts_dir=str(record.get("artifacts_dir") or artifacts_dir),
        held=True,
    )


def returning_cleanup_target(
    slot: BeadWorkSlot,
    *,
    owner_name: str,
    artifacts_dir: str,
    process_identity: str,
    generation: str = "",
) -> CleanupTarget | None:
    """Return a ``PRESERVE`` target when a restart is bringing this owner back.

    Somebody who does not want to wait can stop the agent first. An agent that
    the restart left to the user is not kept, because replacing it is up to them.
    """
    from sase.agent.cut_off import turn_is_over
    from sase.reboot.claims import RestartClaims

    if not artifacts_dir:
        return None
    owner = RestartClaims().owner(artifacts_dir, process_identity)
    if owner != "restart" or turn_is_over(artifacts_dir):
        return None
    return CleanupTarget(
        name=owner_name,
        action="PRESERVE",
        current_state="RETURNING",
        detail=(
            "comes back by itself after the restart; to start over instead, stop "
            f"it first with `sase agent kill {shlex.quote(owner_name)}`"
        ),
        expected_bead_id=slot.expected_bead_id,
        slot_id=slot.slot_id,
        artifacts_dir=artifacts_dir,
        generation=generation,
        held=True,
    )


def _active_hijack(
    name: str, *, artifacts_dir: str, identity: AgentIdentitySnapshot
) -> dict[str, Any] | None:
    from sase.agent.hijack.custody import ACTIVE_CUSTODY_STATES
    from sase.agent.hijack.ledger import list_active_records
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    wanted_name = current_owner_agent_name_key(name, identity)
    wanted_dir = _resolved(artifacts_dir)
    for record in list_active_records():
        if record.get("state") not in ACTIVE_CUSTODY_STATES:
            continue
        if wanted_dir and _resolved(record.get("artifacts_dir")) == wanted_dir:
            return record
        for field in ("agent_name", "session"):
            value = record.get(field)
            if (
                isinstance(value, str)
                and value
                and current_owner_agent_name_key(value, identity) == wanted_name
            ):
                return record
    return None


def _resolved(value: object) -> str:
    if not isinstance(value, str) or not value:
        return ""
    return str(Path(value).expanduser().resolve(strict=False))


def _hold_detail(state: str, agent_name: str) -> str:
    """Say why the slot is kept and what the reader can do about it."""
    name = shlex.quote(agent_name)
    recover = (
        f"continue it with `sase agent recover -a continue {name}`, "
        f"or list every choice with `sase agent recover {name}`"
    )
    if state == "resolving":
        return f"held for recovery, and its recovery has started ({agent_name})"
    if state == "latched":
        return (
            "will be held for recovery at its next hand-off; "
            f"cancel that with `sase agent hijack -c {name}`"
        )
    if state == "stop_blocked":
        return (
            "held for recovery, but some of its processes are still running; "
            f"retry the stop with `sase agent hijack {name}`"
        )
    if state in {"requested", "stopping"}:
        return f"is being stopped and held for recovery; then {recover}"
    return f"held for recovery; {recover}"


__all__ = ["held_cleanup_target", "returning_cleanup_target"]
