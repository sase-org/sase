"""Host-stamped queue weight, weight role, and runner claim of one turn.

The precedence itself is a Rust rule
(:func:`sase.core.runner_slots.resolve_turn_queue_weight`). This module decides
which role a turn starts and writes the result into its ``agent_meta.json``:

- ``queue_weight`` / ``queue_weight_explicit``: what the turn claims.
- ``queue_weight_role``: the role that set the session's weight. Later turns
  carry it, and with it an explicit weight, so that core does not fall back to
  the weight of the session's first turn.
- ``queue_weight_role_candidate``: the role a turn started while it had no
  weight. :func:`late_role_weight_fields` settles it at admission.
- ``runner_claim_owner_key``: the claim before it, or the turn's own when its
  weight changed.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping
from typing import Any

from sase.axe.agent_meta import read_live_agent_meta
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    coerce_commit_expectation,
)
from sase.core.runner_slots import (
    CODER_WEIGHT_ROLE,
    EPIC_LAND_WEIGHT_ROLE,
    EPIC_PHASE_WEIGHT_ROLE,
    QUEUE_WEIGHT_ROLE_CANDIDATE_KEY,
    QUEUE_WEIGHT_ROLE_KEY,
    TurnQueueWeight,
    queue_weight_role,
    resolve_turn_queue_weight,
)
from sase.plan_chain import agent_session_role_value

#: Host-only launch value naming the role of a child that nothing else
#: identifies, such as a coder that could not join its planner's session.
SASE_QUEUE_WEIGHT_ROLE_ENV = "SASE_QUEUE_WEIGHT_ROLE"
RUNNER_CLAIM_OWNER_KEY = "runner_claim_owner_key"

_CODER_AGENT_SESSION_ROLE = "code"


def queue_weight_role_env(role: str) -> dict[str, str]:
    """Return the launch value that starts *role* in the child."""
    if queue_weight_role(role) is None:
        raise ValueError(f"invalid queue weight role: {role!r}")
    return {SASE_QUEUE_WEIGHT_ROLE_ENV: role}


def relaunch_queue_weight_role_env(meta: Mapping[str, Any]) -> dict[str, str]:
    """Return the launch value for a new attempt at *meta*'s work.

    A restart or retry replays the prompt, but not the epic launch values or the
    session that told the first attempt its role. An epic worker launched before
    roles existed recorded none, so its first turn is judged by what it was
    launched with.
    """
    role = (
        queue_weight_role(meta.get(QUEUE_WEIGHT_ROLE_KEY))
        or queue_weight_role(meta.get(QUEUE_WEIGHT_ROLE_CANDIDATE_KEY))
        or session_weight_role(agent_session_role_value(meta))
        or (None if meta.get("parent_timestamp") else epic_weight_role(meta))
    )
    return queue_weight_role_env(role) if role is not None else {}


def consume_queue_weight_role_env(
    environ: MutableMapping[str, str] | None = None,
) -> str | None:
    """Pop the launch value, so that no launch of this agent inherits it."""
    env = os.environ if environ is None else environ
    return queue_weight_role(env.pop(SASE_QUEUE_WEIGHT_ROLE_ENV, None))


def session_weight_role(agent_session_role: object) -> str | None:
    """Return the weight role that an agent-session role stands for."""
    if agent_session_role == _CODER_AGENT_SESSION_ROLE:
        return CODER_WEIGHT_ROLE
    return None


def epic_weight_role(meta: Mapping[str, Any]) -> str | None:
    """Return the weight role of the epic worker that *meta* describes.

    A large phase plans first, so it has no role: it weighs what any planner
    does, and its coder starts the ``coder`` role. The launch stamps a commit
    expectation on every phase that implements directly and never on a planner.
    """
    if meta.get("phase_bead_id"):
        stamp = coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD))
        return EPIC_PHASE_WEIGHT_ROLE if stamp is not None else None
    if meta.get("epic_bead_id"):
        return EPIC_LAND_WEIGHT_ROLE
    return None


def current_turn_record(
    artifacts_dir: str, launch_meta: Mapping[str, Any]
) -> Mapping[str, Any]:
    """Return the metadata whose weight the turn in *artifacts_dir* holds.

    An execution loop keeps the launch metadata of its first turn, which can
    describe the planner while a coder runs. *launch_meta* is the fallback.
    """
    live = read_live_agent_meta(artifacts_dir)
    return live if "queue_weight" in live else launch_meta


def stamp_turn_queue_weight(
    meta: dict[str, Any],
    resolved: TurnQueueWeight,
    *,
    turn_role: str | None,
    predecessor: Mapping[str, Any] | None,
    own_claim_key: str | None,
) -> None:
    """Write *resolved* into *meta*.

    The weight, the role, and the claim come from the same predecessor record.
    *own_claim_key* is set when this turn may take a claim of its own.
    """
    if resolved.source != "default":
        meta["queue_weight"] = resolved.weight
        meta["queue_weight_explicit"] = resolved.explicit
    meta.pop(QUEUE_WEIGHT_ROLE_KEY, None)
    meta.pop(QUEUE_WEIGHT_ROLE_CANDIDATE_KEY, None)
    if resolved.role is not None:
        meta[QUEUE_WEIGHT_ROLE_KEY] = resolved.role
    elif resolved.starts_role:
        meta[QUEUE_WEIGHT_ROLE_CANDIDATE_KEY] = turn_role
    if predecessor is None:
        return
    claim_key = predecessor.get(RUNNER_CLAIM_OWNER_KEY)
    if resolved.acquires_claim and own_claim_key:
        claim_key = own_claim_key
    if isinstance(claim_key, str) and claim_key:
        meta[RUNNER_CLAIM_OWNER_KEY] = claim_key


def late_role_weight_fields(
    meta: Mapping[str, Any], *, own_claim_key: str
) -> dict[str, Any] | None:
    """Return the fields a turn takes when its role has a weight by now.

    A phase can wait for days between its launch and its first slot request, so
    the setting may be newer than the launch. Returns ``None`` when the turn
    already has a weight of its own or the setting is still unset.
    """
    role = queue_weight_role(meta.get(QUEUE_WEIGHT_ROLE_CANDIDATE_KEY))
    if role is None or meta.get("queue_weight_explicit") is True:
        return None
    continues = bool(meta.get("parent_timestamp") or meta.get(RUNNER_CLAIM_OWNER_KEY))
    predecessor = (
        {
            key: meta[key]
            for key in ("queue_weight", RUNNER_CLAIM_OWNER_KEY)
            if key in meta
        }
        if continues
        else None
    )
    resolved = resolve_turn_queue_weight(predecessor=predecessor, turn_role=role)
    if resolved.source != "role":
        return None
    fields: dict[str, Any] = {}
    stamp_turn_queue_weight(
        fields,
        resolved,
        turn_role=role,
        predecessor=predecessor,
        own_claim_key=own_claim_key,
    )
    return fields


__all__ = [
    "RUNNER_CLAIM_OWNER_KEY",
    "SASE_QUEUE_WEIGHT_ROLE_ENV",
    "consume_queue_weight_role_env",
    "current_turn_record",
    "epic_weight_role",
    "late_role_weight_fields",
    "queue_weight_role_env",
    "relaunch_queue_weight_role_env",
    "session_weight_role",
    "stamp_turn_queue_weight",
]
