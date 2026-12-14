"""Expand prompts for planning without side effects.

Planning asks what a launch would do, sometimes while the prompt is still being
typed. Inside :func:`read_only_expansion`, the code a launch uses to expand a
prompt runs no ``$(command)``, allocates no agent name, and reports a macro
error by raising it instead of printing it and exiting the process.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class _ReadOnlyExpansion:
    """What one read-only expansion had to leave undone."""

    skipped_commands: int = 0
    """Commands a real launch would have run. Their output stays unknown."""
    _loaded: dict[Hashable, Any] = field(default_factory=dict)

    def load_once[T](self, key: Hashable, load: Callable[[], T]) -> T:
        """Return what *load* returned the first time this expansion used *key*."""
        if key not in self._loaded:
            self._loaded[key] = load()
        return self._loaded[key]


_ACTIVE: ContextVar[_ReadOnlyExpansion | None] = ContextVar(
    "sase_read_only_expansion", default=None
)


@contextmanager
def read_only_expansion() -> Iterator[_ReadOnlyExpansion]:
    """Make prompt expansion in the current context free of side effects."""
    expansion = _ReadOnlyExpansion()
    token = _ACTIVE.set(expansion)
    try:
        yield expansion
    finally:
        _ACTIVE.reset(token)


def active_read_only_expansion() -> _ReadOnlyExpansion | None:
    """Return the enclosing read-only expansion, if any."""
    return _ACTIVE.get()


def load_once_if_read_only[T](key: Hashable, load: Callable[[], T]) -> T:
    """Call *load*, reusing its result within one read-only expansion.

    Expanding a swarm reads the macro catalog once per agent. Planning sees a
    single moment, so it reads each catalog once.
    """
    expansion = _ACTIVE.get()
    return load() if expansion is None else expansion.load_once(key, load)


__all__ = [
    "active_read_only_expansion",
    "load_once_if_read_only",
    "read_only_expansion",
]
