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

#: Queue fields by role name, as ``agent_meta.json`` and the Rust core spell them.
type QueueRoles = Mapping[str, Mapping[str, Any]]

_LINE_START = "%queue("


def read_queue_roles(meta: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Return *meta*'s usable sets by role name."""
    return merge_queue_roles(None, None if meta is None else meta.get(QUEUE_ROLES_KEY))


def merge_queue_roles(inherited: object, own: object) -> dict[str, dict[str, Any]]:
    """Lay *own* over *inherited*, value by value, and drop unusable values."""
    if not inherited and not own:
        return {}
    # A prompt's sets are a read-only mapping, which the binding does not take.
    sides = [
        dict(side) if isinstance(side, Mapping) else side for side in (inherited, own)
    ]
    return dict(require_rust_binding("merge_queue_roles")(*sides))


def launchable_queue_roles(
    meta: Mapping[str, Any] | None, project: str | None
) -> dict[str, dict[str, Any]]:
    """Return *meta*'s sets without the roles that *project* no longer defines.

    A launch refuses a line for an unknown role, so a prompt or a command that is
    written from a saved record must leave it out.
    """
    from ._queue_weight import project_roles

    queue_roles = read_queue_roles(meta)
    known = project_roles(project) if queue_roles else {}
    return {role: fields for role, fields in queue_roles.items() if role in known}


def queue_role_lines(roles: QueueRoles) -> list[str]:
    """Return one canonical ``%queue(..., role=...)`` line per role in *roles*."""
    format_line = require_rust_binding("format_queue_directive")
    lines = (format_line(dict(fields), role) for role, fields in sorted(roles.items()))
    return [str(line) for line in lines if line]


def queue_role_specs(roles: QueueRoles) -> list[str]:
    """Return what :func:`queue_role_lines` writes inside the parentheses."""
    return [line[len(_LINE_START) : -1] for line in queue_role_lines(roles)]


__all__ = [
    "QUEUE_ROLES_KEY",
    "QueueRoles",
    "launchable_queue_roles",
    "merge_queue_roles",
    "queue_role_lines",
    "queue_role_specs",
    "read_queue_roles",
]
