"""The ``queue_roles`` record: queue fields that a prompt gives to each role.

``%q(0.5x, role=worker)`` says how the workers of a session queue, whichever turn
says it. Each later turn starts with the record of the turn before it, and looks
up the set of the role it was given. A looked-up value never goes into a turn's
plain queue keys, because later turns of other roles copy those.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.core.rust import require_rust_binding

QUEUE_ROLES_KEY = "queue_roles"


def read_queue_roles(meta: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Return *meta*'s usable sets by role name."""
    return merge_queue_roles(None, None if meta is None else meta.get(QUEUE_ROLES_KEY))


def merge_queue_roles(inherited: object, own: object) -> dict[str, dict[str, Any]]:
    """Lay *own* over *inherited*, value by value, and drop unusable values."""
    if not inherited and not own:
        return {}
    return dict(require_rust_binding("merge_queue_roles")(inherited, own))


def queue_role_lines(roles: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Return one canonical ``%queue(..., role=...)`` line per role in *roles*."""
    format_line = require_rust_binding("format_queue_directive")
    lines = (format_line(dict(fields), role) for role, fields in sorted(roles.items()))
    return [str(line) for line in lines if line]


__all__ = [
    "QUEUE_ROLES_KEY",
    "merge_queue_roles",
    "queue_role_lines",
    "read_queue_roles",
]
