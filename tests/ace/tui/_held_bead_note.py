"""Saving a bead note as slowly as a test needs, or not at all."""

from __future__ import annotations

from threading import Event
from typing import Any

import pytest


class HeldAuthoring:
    """Attachment authoring that waits, and then fails if it was told to.

    Saving the note *hold* takes until ``release`` is set.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, hold: str = "") -> None:
        from sase.bead.attachments.authoring import author_note_attachments

        self.release = Event()
        self.error: Exception | None = None

        def author(text: str, **kwargs: Any) -> Any:
            if hold and text == hold:
                self.release.wait(30)
            if self.error is not None:
                raise self.error
            return author_note_attachments(text, **kwargs)

        monkeypatch.setattr(
            "sase.bead.attachments.authoring.author_note_attachments", author
        )


__all__ = ["HeldAuthoring"]
