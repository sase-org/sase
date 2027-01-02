"""Choose a host role and stamp the role, weight and claim on each turn."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, MutableMapping
from typing import TYPE_CHECKING, Any

from sase.axe.agent_meta import read_live_agent_meta
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    coerce_commit_expectation,
)
from sase.core.runner_slots import (
    AGENT_ROLE_KEY,
    WORKER_ROLE,
    TurnQueueWeight,
    agent_role_name,
    recorded_agent_role,
)
from sase.core.runner_slots.queue_roles import (
    QUEUE_ROLES_KEY,
    read_queue_roles,
)
from sase.core.runner_slots.role_capacity import (
    ROLE_CAPACITY_KEY,
    new_role_capacity,
)
from sase.core.runner_slots.urgency import read_urgency_level
from sase.core.runner_slots.role_grant import (
    ROLE_GRANT_KEY,
    queued_role_grant,
    role_grant_again,
    without_role_grant,
)
from sase.plan_chain import agent_session_role_value

if TYPE_CHECKING:
    from sase.macro.directives import PromptDirectives

#: Host-only launch value naming the role of a child that nothing else
#: identifies, such as a coder that could not join its planner's session.
SASE_QUEUE_WEIGHT_ROLE_ENV = "SASE_QUEUE_WEIGHT_ROLE"
#: Host-only launch value for a new attempt at a turn that waited for its role.
SASE_ROLE_GRANT_ENV = "SASE_ROLE_GRANT"
#: Host-only launch value with the role lines that the child's own prompt lacks.
SASE_QUEUE_ROLES_ENV = "SASE_QUEUE_ROLES"
#: Host-only launch value with the level that the child's own prompt lacks.
SASE_URGENCY_ENV = "SASE_URGENCY"
RUNNER_CLAIM_OWNER_KEY = "runner_claim_owner_key"

_CODER_AGENT_SESSION_ROLE = "code"
#: The fields of a role line by the value they spell. Capacity has two spellings.
_QUEUE_ROLE_VALUES = (
    frozenset({"queue_capacity", "queue_capacity_multiplier"}),
    frozenset({"priority"}),
    frozenset({"weight"}),
)


def queue_weight_role_env(role: str) -> dict[str, str]:
    """Return the launch value that starts *role* in the child."""
    if agent_role_name(role) is None:
        raise ValueError(f"invalid queue weight role: {role!r}")
    return {SASE_QUEUE_WEIGHT_ROLE_ENV: role}


def queue_roles_env(
    meta: Mapping[str, Any], *, replayed_prompt: str | None = None
) -> dict[str, str]:
    """Return the launch value that hands *meta*'s role lines on to the child.

    A value that the child's own prompt sets wins over it. *replayed_prompt* is
    the prompt of *meta*'s turn when a person may have edited it for the child.
    What that prompt said is then theirs to change or remove, so it stays out.
    """
    roles = read_queue_roles(meta)
    prompt = _prompt_directives(replayed_prompt if roles else None)
    for role, own in (prompt.queue_roles if prompt else {}).items():
        fields = roles.get(role, {})
        for keys in _QUEUE_ROLE_VALUES:
            if not keys.isdisjoint(own):
                for key in keys:
                    fields.pop(key, None)
    roles = {role: fields for role, fields in roles.items() if fields}
    return {SASE_QUEUE_ROLES_ENV: json.dumps(roles)} if roles else {}


def urgency_env(
    meta: Mapping[str, Any], *, replayed_prompt: str | None = None
) -> dict[str, str]:
    """Return the launch value that hands *meta*'s level and its source on.

    See :func:`queue_roles_env` for what wins over it and for *replayed_prompt*.
    """
    saved = read_urgency_level(meta)
    prompt = _prompt_directives(replayed_prompt if saved else None)
    if not saved or (prompt is not None and prompt.urgency_level is not None):
        return {}
    return {SASE_URGENCY_ENV: json.dumps(saved)}


def consume_urgency_env() -> dict[str, Any]:
    """Pop the level, so that no launch of this agent inherits it."""
    raw = os.environ.pop(SASE_URGENCY_ENV, None)
    try:
        saved = json.loads(raw) if raw else None
    except ValueError:
        return {}
    return read_urgency_level(saved if isinstance(saved, dict) else None)


def _prompt_directives(prompt: str | None) -> PromptDirectives | None:
    if not prompt:
        return None
    from sase.macro._exceptions import MacroError
    from sase.macro.directives import extract_prompt_directives

    try:
        return extract_prompt_directives(prompt)[1]
    except MacroError:
        return None


def consume_queue_roles_env() -> dict[str, dict[str, Any]]:
    """Pop the role lines, so that no launch of this agent inherits them."""
    raw = os.environ.pop(SASE_QUEUE_ROLES_ENV, None)
    try:
        return read_queue_roles({QUEUE_ROLES_KEY: json.loads(raw)}) if raw else {}
    except ValueError:
        return {}


def relaunch_queue_weight_role_env(
    meta: Mapping[str, Any], *, replayed_prompt: str | None = None
) -> dict[str, str]:
    """Return the role, the role lines and the level for a new attempt at *meta*'s work.

    A restart or retry replays the prompt, but not the epic launch values or the
    session that told the first attempt its role. An epic worker launched before
    roles existed recorded none, so its first turn is judged by what it was
    launched with.

    A turn that started as a role it was granted starts as that role again, and
    still gives it up when it ends. One that grew while it ran starts light.

    See :func:`queue_roles_env` for *replayed_prompt*.
    """
    lines = {
        **queue_roles_env(meta, replayed_prompt=replayed_prompt),
        **urgency_env(meta, replayed_prompt=replayed_prompt),
    }
    grant = queued_role_grant(meta)
    if grant is not None:
        return {SASE_ROLE_GRANT_ENV: json.dumps(role_grant_again(grant)), **lines}
    meta = without_role_grant(meta)
    role = (
        recorded_agent_role(meta)
        or session_weight_role(agent_session_role_value(meta))
        or (None if meta.get("parent_timestamp") else epic_weight_role(meta))
    )
    return {**(queue_weight_role_env(role) if role is not None else {}), **lines}


def consume_queue_weight_role_env(
    environ: MutableMapping[str, str] | None = None,
) -> str | None:
    """Pop the launch value, so that no launch of this agent inherits it."""
    env = os.environ if environ is None else environ
    return agent_role_name(env.pop(SASE_QUEUE_WEIGHT_ROLE_ENV, None))


def consume_role_grant_env() -> dict[str, Any] | None:
    """Pop the granted role, so that no launch of this agent inherits it."""
    raw = os.environ.pop(SASE_ROLE_GRANT_ENV, None)
    try:
        grant = json.loads(raw) if raw else None
    except ValueError:
        return None
    return queued_role_grant({ROLE_GRANT_KEY: grant})


def session_weight_role(agent_session_role: object) -> str | None:
    """Return the weight role that an agent-session role stands for."""
    if agent_session_role == _CODER_AGENT_SESSION_ROLE:
        return WORKER_ROLE
    return None


def choose_turn_role(host_role: str | None, prompt_role: str | None) -> str | None:
    """Return the role of a turn that both the host and ``%role`` can name.

    The host only ever assigns ``worker``, and that wins: a coder stays a worker
    whatever its prompt says. Any other role it passes on is one that an earlier
    prompt named, or ``default``, so this turn's own prompt replaces it.
    """
    return host_role if host_role == WORKER_ROLE else prompt_role or host_role


def epic_weight_role(meta: Mapping[str, Any]) -> str | None:
    """Return the weight role of the epic worker that *meta* describes.

    A large phase plans first. Its coder starts the ``worker`` role. The launch stamps a commit
    expectation on every phase that implements directly and never on a planner.
    """
    if meta.get("phase_bead_id"):
        stamp = coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD))
        return WORKER_ROLE if stamp is not None else None
    if meta.get("epic_bead_id"):
        return WORKER_ROLE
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


def stamp_role_capacity(meta: dict[str, Any], resolved: TurnQueueWeight | None) -> None:
    """Record the limit that *resolved*'s role sets, or clear the record."""
    record = None if resolved is None else new_role_capacity(resolved)
    if record is None:
        meta.pop(ROLE_CAPACITY_KEY, None)
    else:
        meta[ROLE_CAPACITY_KEY] = record


def stamp_turn_queue_weight(
    meta: dict[str, Any],
    resolved: TurnQueueWeight,
    *,
    predecessor: Mapping[str, Any] | None,
    own_claim_key: str | None,
    takes_role_capacity: bool,
) -> None:
    """Write *resolved* into *meta*.

    The weight, the role, and the claim come from the same predecessor record.
    *own_claim_key* is set when this turn may take a claim of its own.
    *takes_role_capacity* is false for a turn that its role's limit does not
    bind: a gate, a monitor, a queued role grant, or one with a typed limit.
    The caller decides, because *meta* may not say yet which of these it is.
    """
    meta["queue_weight"] = resolved.weight
    meta["queue_weight_explicit"] = resolved.explicit
    meta[AGENT_ROLE_KEY] = resolved.role
    stamp_role_capacity(meta, resolved if takes_role_capacity else None)
    if predecessor is None:
        return
    claim_key = predecessor.get(RUNNER_CLAIM_OWNER_KEY)
    if resolved.acquires_claim and own_claim_key:
        claim_key = own_claim_key
    if isinstance(claim_key, str) and claim_key:
        meta[RUNNER_CLAIM_OWNER_KEY] = claim_key


__all__ = [
    "RUNNER_CLAIM_OWNER_KEY",
    "SASE_QUEUE_ROLES_ENV",
    "SASE_QUEUE_WEIGHT_ROLE_ENV",
    "SASE_ROLE_GRANT_ENV",
    "SASE_URGENCY_ENV",
    "choose_turn_role",
    "consume_queue_roles_env",
    "consume_queue_weight_role_env",
    "consume_role_grant_env",
    "consume_urgency_env",
    "current_turn_record",
    "epic_weight_role",
    "queue_roles_env",
    "queue_weight_role_env",
    "relaunch_queue_weight_role_env",
    "session_weight_role",
    "stamp_role_capacity",
    "stamp_turn_queue_weight",
    "urgency_env",
]
