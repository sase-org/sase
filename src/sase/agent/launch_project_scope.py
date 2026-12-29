"""The bindings that all launches of one submission share.

Every launch path enters this scope, also those that the TUI loads at startup.
What fills it, :mod:`sase.agent.launch_configured`, is loaded only by a launch.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.project_tags import ProjectTagCatalog
    from sase.workspace_provider._hookspec import ResolvedRef


@dataclass
class _Submission:
    """Keep the original bindings across CLI rewrites and recursive fan-out."""

    catalog: ProjectTagCatalog | None = None
    tags: dict[str, list[str]] = field(default_factory=dict)
    resolved: dict[str, ResolvedRef] = field(default_factory=dict)
    reviewed: object = None


_submission: ContextVar[_Submission | None] = ContextVar(
    "launch_projects", default=None
)


@contextmanager
def launch_project_scope() -> Iterator[None]:
    """Share verified primary checkouts only within this synchronous submission."""
    if _submission.get() is not None:
        yield
        return
    token = _submission.set(_Submission())
    try:
        yield
    finally:
        _submission.reset(token)


def current_submission() -> _Submission | None:
    """Return what this submission has bound so far, or ``None`` outside of one."""
    return _submission.get()


__all__ = ["current_submission", "launch_project_scope"]
