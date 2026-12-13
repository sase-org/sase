"""Error types for attachment placement and upload."""

from __future__ import annotations


class AttachmentProjectKeyError(ValueError):
    """A project key names no registered project, so no store can be looked up.

    Distinct from a project that simply has no shared store: callers report
    this one instead of saying that no store exists.
    """

    def __init__(self, project_key: str) -> None:
        super().__init__(
            f"attachment project key {project_key!r} does not name a registered "
            "project on this machine; see `sase project list`"
        )
        self.project_key = project_key


class AttachmentTooLargeError(ValueError):
    """An attachment exceeds the git tier and ``-L`` was not accepted."""


class AttachmentStoreMissingError(ValueError):
    """``require_upload`` needs a shared store but none exists."""


__all__ = [
    "AttachmentProjectKeyError",
    "AttachmentStoreMissingError",
    "AttachmentTooLargeError",
]
