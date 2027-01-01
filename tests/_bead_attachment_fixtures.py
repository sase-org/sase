"""Bead attachment records, with or without bytes in the local store."""

from __future__ import annotations

import hashlib
import mimetypes
import os

from sase.bead.model import BeadNoteAttachment


def attachment(
    name: str,
    data: bytes = b"data",
    *,
    mime_type: str | None = None,
    image: tuple[int, int] | None = None,
    visibility: str | None = "private",
) -> BeadNoteAttachment:
    """Describe *data* the way a bead note records it, without storing it."""
    return BeadNoteAttachment(
        name=name,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        mime_type=mime_type
        or mimetypes.guess_type(name)[0]
        or "application/octet-stream",
        image=image,
        visibility=visibility,
    )


def store_locally(data: bytes) -> str:
    """Put *data* in the local store under ``SASE_HOME`` and return its digest."""
    from sase.bead.attachments.store import LocalAttachmentStore

    store = LocalAttachmentStore()
    store.ensure_dirs()
    sha256 = hashlib.sha256(data).hexdigest()
    target = store.object_path(sha256)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(data)
        os.chmod(target, 0o444)
    return sha256
