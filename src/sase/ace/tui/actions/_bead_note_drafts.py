"""Bead notes that were typed but are not saved, kept until SASE restarts."""

from __future__ import annotations

from collections.abc import Iterable

from ..modals.bead_note_modal import BeadNoteDraft

ProjectBead = tuple[str, str]
"""A project's key and the ID of one of its beads."""


class BeadNoteDrafts:
    """The unsaved notes of every bead, shared by every tab.

    A bead can have several. Each stays a separate draft until the dialog that
    showed it closes, so a note that comes back never replaces another one.
    """

    def __init__(self) -> None:
        self._drafts: dict[ProjectBead, tuple[BeadNoteDraft, ...]] = {}

    def of(self, bead: ProjectBead) -> tuple[BeadNoteDraft, ...]:
        """Return the bead's drafts, oldest first."""
        return self._drafts.get(bead, ())

    def keep(self, bead: ProjectBead, draft: BeadNoteDraft) -> None:
        """Add *draft* to the bead's drafts, unless it is empty."""
        if draft.text.strip():
            self._drafts[bead] = (*self.of(bead), draft)

    def drop(self, bead: ProjectBead, drafts: Iterable[BeadNoteDraft]) -> None:
        """Remove exactly these *drafts*, and no other with the same text."""
        gone = {id(draft) for draft in drafts}
        self._drafts[bead] = tuple(d for d in self.of(bead) if id(d) not in gone)


def joined_draft(drafts: Iterable[BeadNoteDraft]) -> BeadNoteDraft:
    """Return one draft that holds the text of all *drafts*.

    Its audience is never wider than that of any of them.
    """
    found = tuple(drafts)
    if len(found) == 1:
        return found[0]
    audiences = {draft.audience_requested for draft in found}
    return BeadNoteDraft(
        "\n\n".join(draft.text.strip() for draft in found),
        next((name for name in ("private", "auto") if name in audiences), "public")
        if audiences
        else "auto",
    )


__all__ = ["BeadNoteDrafts", "ProjectBead", "joined_draft"]
