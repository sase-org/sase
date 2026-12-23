"""Resolve who a bead write comes from.

The origin is ``human``, ``agent``, ``bridge`` (a plugin carrying a person's
change in from another app) or ``host`` (SASE's own bookkeeping, which never
notifies an agent). It is resolved in this order:

1. the innermost :func:`bead_event_origin` scope in this process;
2. the scope a parent process handed down with :func:`bead_event_origin_env`;
3. ``agent`` when the environment marks an agent or its monitor;
4. ``human``.

``SASE_SERVICE_PROC`` is not evidence of ``host``: agents the scheduler launches
inherit it. Agent launches drop the handed-down scope for the same reason.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal, cast, get_args

from sase.env_contracts import SASE_BEAD_EVENT_ORIGIN_ENV

BeadEventOrigin = Literal["human", "agent", "bridge", "host"]

_ORIGINS: frozenset[str] = frozenset(get_args(BeadEventOrigin))
_scope: ContextVar[BeadEventOrigin | None] = ContextVar(
    "bead_event_origin", default=None
)


@contextmanager
def bead_event_origin(origin: BeadEventOrigin) -> Iterator[None]:
    """Stamp *origin* on every bead event written inside this scope.

    Also works as a decorator. Child processes do not see it; hand it to them
    with :func:`bead_event_origin_env`.
    """
    token = _scope.set(_validated(origin))
    try:
        yield
    finally:
        _scope.reset(token)


def bead_event_origin_env(origin: BeadEventOrigin) -> dict[str, str]:
    """Return the environment that gives a child process this scope."""
    return {SASE_BEAD_EVENT_ORIGIN_ENV: _validated(origin)}


def resolve_bead_event_origin() -> BeadEventOrigin:
    """Return the origin to stamp on a bead event written now."""
    scoped = _scope.get()
    if scoped is not None:
        return scoped
    inherited = os.environ.get(SASE_BEAD_EVENT_ORIGIN_ENV, "").strip()
    if inherited in _ORIGINS:
        return cast(BeadEventOrigin, inherited)
    from sase.agent.identity import agent_marker_present

    return "agent" if agent_marker_present() else "human"


def _validated(origin: str) -> BeadEventOrigin:
    if origin not in _ORIGINS:
        raise ValueError(f"unknown bead event origin: {origin!r}")
    return cast(BeadEventOrigin, origin)


__all__ = [
    "BeadEventOrigin",
    "bead_event_origin",
    "bead_event_origin_env",
    "resolve_bead_event_origin",
]
