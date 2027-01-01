"""The ``role_grant`` record of a turn that asked for a role while it ran.

One record tells the whole story: what was asked and why, whether the turn got
it at once, and which weight and role to go back to. Every rule that depends on
the record alone lives here. Taking and giving back units is axe's job.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

ROLE_GRANT_KEY = "role_grant"

#: The running turn grew to the role's weight.
GRANTED_AT_ONCE = "at_once"
#: The turn asked, had no room, and staged a next turn for the role.
GRANT_HANDED_ON = "handed_on"
#: This is that next turn. It waited in the queue as the role.
GRANT_QUEUED = "queued"

_HOW = frozenset({GRANTED_AT_ONCE, GRANT_HANDED_ON, GRANT_QUEUED})

#: What a grant changes on its turn, by the record field that keeps the old value.
_BASE_FIELDS = {
    "base_weight": "queue_weight",
    "base_weight_explicit": "queue_weight_explicit",
    "base_role": "agent_role",
}

#: Keys whose live value a runner must never replace with an older copy.
ROLE_GRANT_LIVE_KEYS = (ROLE_GRANT_KEY, *_BASE_FIELDS.values())


def new_role_grant(
    meta: Mapping[str, Any],
    *,
    role: str,
    weight: float,
    reason: str,
    how: str,
    requested_at: str,
    granted_at: str | None = None,
) -> dict[str, Any]:
    """Return the record of a request made by the turn that *meta* describes."""
    base = without_role_grant(meta)
    return {
        "role": role,
        "weight": weight,
        "reason": reason,
        "how": how,
        "requested_at": requested_at,
        "granted_at": granted_at,
        "ended_at": None,
        **{field: base.get(key) for field, key in _BASE_FIELDS.items()},
    }


def read_role_grant(meta: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return *meta*'s usable grant record, or ``None``."""
    grant = None if meta is None else meta.get(ROLE_GRANT_KEY)
    if (
        not isinstance(grant, Mapping)
        or grant.get("how") not in _HOW
        or not isinstance(grant.get("role"), str)
        or isinstance(grant.get("weight"), bool)
        or not isinstance(grant.get("weight"), (int, float))
    ):
        return None
    return dict(grant)


def queued_role_grant(meta: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return the grant of a turn that starts as the role it was asked for."""
    grant = read_role_grant(meta)
    return grant if grant is not None and grant["how"] == GRANT_QUEUED else None


def held_role_grant(meta: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return the grant that sets *meta*'s weight and role right now."""
    grant = read_role_grant(meta)
    if grant is None or grant["how"] == GRANT_HANDED_ON or grant.get("ended_at"):
        return None
    return grant


def role_grant_base(grant: Mapping[str, Any]) -> dict[str, Any]:
    """Return the metadata fields that were in force before *grant*."""
    return {
        key: grant[field]
        for field, key in _BASE_FIELDS.items()
        if grant.get(field) is not None
    }


def without_role_grant(meta: Mapping[str, Any]) -> dict[str, Any]:
    """Return *meta* as a later turn sees it: at its own weight and role."""
    grant = held_role_grant(meta)
    plain = {key: value for key, value in meta.items() if key != ROLE_GRANT_KEY}
    if grant is not None:
        for key in _BASE_FIELDS.values():
            plain.pop(key, None)
        plain.update(role_grant_base(grant))
    return plain


def role_grant_again(grant: Mapping[str, Any]) -> dict[str, Any]:
    """Return a queued *grant* for a new attempt at the same turn."""
    return {**grant, "granted_at": None, "ended_at": None}


def role_weight(role: str, project: str | None) -> float:
    """Return the weight that a new turn of *role* takes in *project*."""
    from ._turn_queue_weight import resolve_turn_queue_weight

    return resolve_turn_queue_weight(
        predecessor=None, turn_role=role, project=project
    ).weight


__all__ = [
    "GRANTED_AT_ONCE",
    "GRANT_HANDED_ON",
    "GRANT_QUEUED",
    "ROLE_GRANT_KEY",
    "ROLE_GRANT_LIVE_KEYS",
    "held_role_grant",
    "new_role_grant",
    "queued_role_grant",
    "read_role_grant",
    "role_grant_again",
    "role_grant_base",
    "role_weight",
    "without_role_grant",
]
