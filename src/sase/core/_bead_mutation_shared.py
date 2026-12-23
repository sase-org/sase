"""Shared store guard, error mapping, and payload decoding for bead mutations.

The helper names are public so the sibling ``_bead_mutation_*`` modules can import
them without touching a ``_``-prefixed symbol across files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.bead.changes.origin import BeadEventOrigin, resolve_bead_event_origin
from sase.bead.model import Issue
from sase.bead.project import AlreadyReadyError, NotAPlanError
from sase.core.bead_wire import issue_from_dict
from sase.core.state_write_guard import assert_bead_store_write_sandboxed

BEAD_CLOSE_REQUIRES_RETURN_CODE = "close_requires_return"


class CloseRequiresReturnError(ValueError):
    """A ``done`` close refused for a missing bead return.

    Raised by :func:`call_issue_operation` when the Rust core refuses with
    ``close_requires_return``. Carries the resolved bead ID and the core's
    teaching remedy verbatim so CLI surfaces exit 2 without matching prose.
    """

    def __init__(self, bead_id: str, message: str) -> None:
        super().__init__(message)
        self.bead_id = bead_id


def guard_bead_store_write(beads_dir: Path | str, operation: str) -> None:
    assert_bead_store_write_sandboxed(beads_dir, operation=operation)


def resolve_event_writer(author: str | None) -> tuple[BeadEventOrigin, str | None]:
    """Return the origin and author to record for one event-writing call.

    An agent that names no author is recorded by name. Left out, core records the
    store owner, and the agent would later be told to read its own change.
    """
    origin = resolve_bead_event_origin()
    if author is None and origin == "agent":
        from sase.agent.identity import discover_agent_identity

        identity = discover_agent_identity()
        author = None if identity is None else identity.name
    return origin, author


def call_bead_mutation(
    binding: Any,
    *args: Any,
    origin: BeadEventOrigin | None = None,
) -> dict[str, Any]:
    """Call an event-writing binding, stamping *origin* or the resolved one."""
    return call_issue_operation(
        binding, *args, origin=origin or resolve_bead_event_origin()
    )


def call_issue_operation(binding: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        return dict(binding(*args, **kwargs))
    except CloseRequiresReturnError:
        raise
    except ValueError as exc:
        message = str(exc)
        if BEAD_CLOSE_REQUIRES_RETURN_CODE in message:
            raise CloseRequiresReturnError(
                _close_requires_return_bead_id(message), message
            ) from exc
        if "Note not found:" in message:
            note_id = message.rsplit("Note not found:", 1)[-1].strip()
            raise KeyError(f"Note not found: {note_id}") from exc
        if "not_found:" in message or "Issue not found:" in message:
            issue_id = message.rsplit("Issue not found:", 1)[-1].strip()
            raise KeyError(f"Issue not found: {issue_id}") from exc
        if "not_a_plan:" in message:
            raise NotAPlanError(message.split("not_a_plan:", 1)[-1].strip()) from exc
        if "already_ready:" in message:
            raise AlreadyReadyError(
                message.split("already_ready:", 1)[-1].strip()
            ) from exc
        raise


def _close_requires_return_bead_id(message: str) -> str:
    """Extract the refused bead ID from a ``close_requires_return`` message.

    The core remedy names the bead as ``cannot done-close <id> without``; fall
    back to the raw message when that shape is absent so callers never lose
    the teaching text.
    """

    marker = "cannot done-close "
    if marker in message:
        tail = message.split(marker, 1)[1]
        return tail.split(" without", 1)[0].strip() or message.strip()
    return message.strip()


def issue_payload(payload: dict[str, Any]) -> Issue:
    return issue_from_dict(payload["issue"])
