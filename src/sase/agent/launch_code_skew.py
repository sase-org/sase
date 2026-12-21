"""Process-level code-skew flag for launch admission.

``named_agent_settlement`` sets the flag when the agent artifact index reports
``newer_schema``: the running coordinator predates a code swap that bumped the
index schema, so its in-process lookups can never succeed. The coordinator's
``pause_requested`` predicate reads the flag and pauses at a safe boundary so
the coordinator can re-exec on current code. Transient index states (busy,
rebuilding, and others) never set it.
"""

from __future__ import annotations

_skew = False


def note_code_skew() -> None:
    """Record that this process observed ``newer_schema`` index skew."""
    global _skew  # noqa: PLW0603 - process-wide skew state by design
    _skew = True


def code_skew_flag() -> bool:
    """Whether this process has observed ``newer_schema`` skew."""
    return _skew


__all__ = ["code_skew_flag", "note_code_skew"]
