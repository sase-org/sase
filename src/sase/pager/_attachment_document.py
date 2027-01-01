"""Pager documents for bead attachments that are not images, videos, or PDFs."""

from __future__ import annotations

import codecs
import mimetypes
from pathlib import Path

from sase.pager.document import PagerDocument, PagerOrigin, PagerSection
from sase.pager.landings import binary_card_document
from sase.pager.link_context import LinkResolutionContext

_CHUNK_BYTES = 256 * 1024


def attachment_document(
    ref: str,
    path: Path,
    *,
    link_context: LinkResolutionContext | None,
    mime_type: str | None = None,
    paint_links: bool = True,
) -> tuple[PagerDocument, bool]:
    """Return the attachment's text or a card with its type and path, and which.

    The flag is true for text.

    The bytes decide which: a name can lack an extension or carry a wrong one.
    Reads the file, so callers must stay off the event loop.
    """
    title = ref.removeprefix("attachment:")
    text = _attachment_text(path)
    if text is None:
        card = binary_card_document(
            ref,
            path=path,
            mime=mime_type or mimetypes.guess_type(path.name)[0],
            kind="attachment",
            context=link_context,
            display_title=title,
            paint_links=paint_links,
        )
        return card, False
    from rich.text import Text

    section = PagerSection(
        identity=ref,
        title=title,
        kind="file",
        body=Text(text),
        subject_ref=ref,
        known_kinds=(),
    )
    document = PagerDocument(
        sections=(section,),
        title=title,
        origin=PagerOrigin.FILE,
        link_context=link_context,
    )
    return document, True


def _attachment_text(path: Path) -> str | None:
    """Return sanitized UTF-8 text, or ``None`` when binary or unreadable.

    Decodes in chunks, so a large binary is given up on at its first bad chunk.
    """
    from sase.bead.show_images import sanitize_text_line

    decoder = codecs.getincrementaldecoder("utf-8")()
    chunks: list[str] = []
    try:
        with path.open("rb") as handle:
            while raw := handle.read(_CHUNK_BYTES):
                if b"\x00" in raw:
                    return None
                chunks.append(decoder.decode(raw))
        chunks.append(decoder.decode(b"", final=True))
    except (OSError, UnicodeDecodeError):
        return None
    text = "".join(chunks)
    lines = [sanitize_text_line(line, width=None) for line in text.splitlines()]
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


__all__ = ["attachment_document"]
