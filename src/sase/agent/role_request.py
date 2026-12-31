"""Answer a running turn that asks for a heavier role.

The units come at once when they are free. Otherwise this stages the turn's
successor, which waits in the queue as the role, so that the agent has no second
step to forget. The turn that asks gives its own units back when it ends: four
light turns that each waited for four units while holding one would wait forever.
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sase.agent.pending_handoff_write import PendingHandoffError, handoff_guard
from sase.agent.pipe_stage import (
    PipeStageError,
    build_pipe_payload,
    validate_pipe_name_token,
    write_pipe_stage,
)
from sase.axe.agent_meta import read_live_agent_meta
from sase.axe.role_grant import (
    GROWN,
    RoleGrantNotSavedError,
    format_units,
    grow_running_turn,
)
from sase.axe.run_agent_helpers_artifacts import update_meta_field
from sase.config import get_max_agent_pipe_chain
from sase.core.runner_slots import (
    notify_runner_slot_state_changed,
    project_roles,
)
from sase.core.runner_slots.role_grant import (
    GRANT_HANDED_ON,
    GRANT_QUEUED,
    ROLE_GRANT_KEY,
    new_role_grant,
    role_weight,
)

GRANTED = "granted"
STAGED = "staged"
ALREADY_ENOUGH = "already_enough"
REFUSED = "refused"

#: What each reply is called, and its color.
REPLY_TITLES = {
    GRANTED: ("Granted", "green"),
    STAGED: ("Staged", "yellow"),
    ALREADY_ENOUGH: ("Already enough", "green"),
    REFUSED: ("Refused", "red"),
}

_COMMAND = "sase role request"
#: A queued agent that can start now does so at its next poll.
_QUEUE_TURN_SECONDS = 5.0
_QUEUE_POLL_SECONDS = 0.5


@dataclass(frozen=True)
class _RoleReply:
    """One of the four replies, with the numbers behind it."""

    outcome: str
    message: str
    weight: float | None = None
    held_weight: float | None = None
    machine_limit: float | None = None


def request_role(role: str, reason: str) -> _RoleReply:
    """Ask for *role* on behalf of the turn that runs this process."""
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not os.environ.get("SASE_AGENT") or not artifacts_dir:
        return _refused(f"`{_COMMAND}` is only available inside a sase agent.")
    reason = reason.strip()
    if not reason:
        return _refused("Say what you will run and why.")

    from sase.turns.settlement import project_name_from_artifacts_dir

    project = project_name_from_artifacts_dir(artifacts_dir)
    roles = project_roles(project)
    if role not in roles:
        return _refused(
            f"There is no role {role!r}. Valid roles: {', '.join(sorted(roles))}."
        )
    weight = role_weight(role, project)
    try:
        return _request_units(artifacts_dir, role=role, weight=weight, reason=reason)
    except (RoleGrantNotSavedError, OSError, RuntimeError, ValueError) as exc:
        # Only a confirmed grant or a confirmed handoff may promise anything.
        return _refused(f"The request failed: {exc}.", weight=weight)


def _request_units(
    artifacts_dir: str, *, role: str, weight: float, reason: str
) -> _RoleReply:
    requested_at = datetime.now(UTC).isoformat()
    try:
        handoff_guard(command=_COMMAND)
        turn_is_ending = None
    except PendingHandoffError as exc:
        turn_is_ending = str(exc)

    deadline = time.monotonic() + _QUEUE_TURN_SECONDS
    while True:
        if turn_is_ending is not None and not _holds(artifacts_dir, weight):
            return _refused(turn_is_ending, weight=weight)
        decision = grow_running_turn(
            artifacts_dir,
            role=role,
            weight=weight,
            reason=reason,
            requested_at=requested_at,
        )
        codes = {blocker["code"] for blocker in decision["blockers"]}
        if codes != {"queue-order"} or time.monotonic() >= deadline:
            break
        # The units are free, and somebody queued for them first. Wake them up.
        notify_runner_slot_state_changed()
        time.sleep(_QUEUE_POLL_SECONDS)

    numbers: dict[str, float] = {
        "weight": weight,
        "held_weight": decision["held_weight"],
        "machine_limit": decision["effective_limit"],
    }
    outcome = decision["outcome"]
    if outcome == GROWN:
        return _RoleReply(
            GRANTED,
            f"You hold {format_units(weight)} until this turn ends. Keep going.",
            **{**numbers, "held_weight": weight},
        )
    if outcome == ALREADY_ENOUGH:
        return _RoleReply(
            ALREADY_ENOUGH,
            f"You already hold {format_units(decision['held_weight'])}. Keep going.",
            **numbers,
        )
    if outcome == REFUSED:
        return _refused(_never_fits(role, decision, codes), **numbers)
    _stage_next_turn(
        artifacts_dir,
        role=role,
        weight=weight,
        reason=reason,
        requested_at=requested_at,
    )
    return _RoleReply(
        STAGED,
        f"No room for {format_units(weight)} yet. Don't run the command. Finish "
        "your turn with `/sase_final`, and the next one starts by itself.",
        **numbers,
    )


def _holds(artifacts_dir: str, weight: float) -> bool:
    held = read_live_agent_meta(artifacts_dir).get("queue_weight")
    return isinstance(held, (int, float)) and held >= weight


def _refused(message: str, **numbers: float) -> _RoleReply:
    return _RoleReply(REFUSED, message, **numbers)


def _never_fits(role: str, decision: Mapping[str, Any], codes: set[str]) -> str:
    if "weight-exceeds-limit" in codes:
        return (
            f"{role} needs {decision['requested_weight']:g}, machine limit is "
            f"{decision['effective_limit']:g}. Carry on, and keep the command small."
        )
    return " ".join(blocker["message"] for blocker in decision["blockers"])


def _stage_next_turn(
    artifacts_dir: str, *, role: str, weight: float, reason: str, requested_at: str
) -> None:
    """Stage the turn that waits for *weight* units, and note it on this one."""
    from sase.agent.staged_handoff import (
        acquire_staging_reservation,
        release_staging_reservation,
    )

    meta = read_live_agent_meta(artifacts_dir)

    def grant(how: str) -> dict[str, Any]:
        return new_role_grant(
            meta,
            role=role,
            weight=weight,
            reason=reason,
            how=how,
            requested_at=requested_at,
        )

    payload = build_pipe_payload(
        meta,
        prompt=(
            f"You asked for the {role} role, and this turn has it. You hold "
            f"{format_units(weight)} until this turn ends. Go on with what you "
            f"asked for:\n\n{reason}"
        ),
        reason=reason,
        name_token=_name_token(role),
        max_chain=get_max_agent_pipe_chain(),
    )
    payload[ROLE_GRANT_KEY] = grant(GRANT_QUEUED)
    reservation_id = acquire_staging_reservation(
        artifacts_dir=artifacts_dir, command=_COMMAND
    )
    try:
        write_pipe_stage(
            payload,
            artifacts_dir=artifacts_dir,
            command=_COMMAND,
            reservation_id=reservation_id,
        )
    finally:
        release_staging_reservation(reservation_id, artifacts_dir=artifacts_dir)
    update_meta_field(artifacts_dir, ROLE_GRANT_KEY, grant(GRANT_HANDED_ON))


def _name_token(role: str) -> str | None:
    """Name the next turn after *role*, unless the host uses that name."""
    try:
        return validate_pipe_name_token(role)
    except PipeStageError:
        return None


__all__ = [
    "ALREADY_ENOUGH",
    "GRANTED",
    "REFUSED",
    "REPLY_TITLES",
    "STAGED",
    "request_role",
]
