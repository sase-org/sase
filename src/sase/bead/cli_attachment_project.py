"""Project-key resolution for bead attachment commands."""

from __future__ import annotations

import sys
from typing import Any


def attachment_project_key_or_exit(bead_context: Any | None = None) -> str | None:
    """Return the canonical project key, exiting 1 when the key is unusable.

    ``None`` still means that nothing names a project. Commands call this
    before they look up a store, so a key that matches no registered project
    is reported as that instead of as a missing shared store.
    """
    from sase.bead.attachments.upload import (
        AttachmentProjectKeyError,
        resolve_project_key,
    )

    try:
        return resolve_project_key(bead_context)
    except AttachmentProjectKeyError as exc:
        print(f"Error: {exc}.", file=sys.stderr)
        sys.exit(1)


__all__ = ["attachment_project_key_or_exit"]
