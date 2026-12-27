"""Thin palette subclass for the notification-gate copy panel."""

from __future__ import annotations

from .copy_as_modal import CopyAsModal
from .copy_as_types import CopyAsContext


class GateCopyModal(CopyAsModal):
    """Copy-from-gate palette with its own catalog entry."""

    def __init__(self, context: CopyAsContext) -> None:
        super().__init__(context)


__all__ = ["GateCopyModal"]
