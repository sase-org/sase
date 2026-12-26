"""What to tell a person whose stop could not be recorded.

SASE believes that an agent or a watched command was stopped only when a saved
request says so. A person's stop goes ahead without one, but they have to know.
"""

from __future__ import annotations

UNSAVED_STOP_NOTE = (
    "The stop request could not be saved, so SASE may treat this as cut off "
    "after a restart."
)


__all__ = ["UNSAVED_STOP_NOTE"]
