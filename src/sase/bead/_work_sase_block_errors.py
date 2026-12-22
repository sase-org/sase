"""Error type shared by the SASE block compiler modules."""

from __future__ import annotations


class SaseBlockCompileError(ValueError):
    """Raised when a task bead's ``sase_block`` cannot safely compile."""
