"""The refusal that no fallback may work around."""

from __future__ import annotations

from typing import ClassVar


class StartRefusedError(Exception):
    """A turn must not start, and nothing else may start in its place.

    This is not a :class:`RuntimeError` or a
    :class:`~sase.running_field.WorkspaceClaimError`, so launch code that falls
    back after those two never swallows a refusal. Retry and follow-up chains
    must re-raise it instead of trying another workspace, model or process.
    """

    #: How a runner whose next step was refused records its own turn.
    loop_outcome: ClassVar[str]


__all__ = ["StartRefusedError"]
