"""Verify staged task-mirror bytes against the media class reported by core."""

from __future__ import annotations

from xml.parsers import expat

from .images import ImageDims, probe_image
from .ingest import IngestedBlob


def _isobmff(blob: IngestedBlob) -> bool:
    """Walk box headers only. Core already interpreted the ftyp brands."""
    offset = 0
    boxes = 0
    with blob.object_path.open("rb") as stream:
        while offset < blob.size_bytes:
            stream.seek(offset)
            header = stream.read(16)
            if len(header) < 8:
                return False
            size = int.from_bytes(header[:4], "big")
            kind = header[4:8]
            header_size = 8
            if size == 1:
                if len(header) < 16:
                    return False
                size = int.from_bytes(header[8:16], "big")
                header_size = 16
            elif size == 0:
                size = blob.size_bytes - offset
            if size < header_size or size > blob.size_bytes - offset:
                return False
            if boxes == 0:
                # Major brand, minor version, then zero or more compatible brands.
                if kind != b"ftyp" or size < header_size + 8 or size % 4:
                    return False
            elif kind == b"ftyp" or not all(32 <= byte <= 126 for byte in kind):
                return False
            offset += size
            boxes += 1
    return boxes >= 2


def _ebml_size(data: bytes, offset: int) -> tuple[int, int]:
    """Read a finite EBML size VINT, returning size and first payload offset."""
    width = 9 - data[offset].bit_length()
    end = offset + width
    if width > 8 or end > len(data):
        raise ValueError
    mask = (1 << (7 * width)) - 1
    value = int.from_bytes(data[offset:end], "big") & mask
    if value == mask:
        raise ValueError
    return value, end


def _ebml(head: bytes, mime_type: str) -> bool:
    """Check the actual DocType element inside the bounded EBML header."""
    if not head.startswith(b"\x1a\x45\xdf\xa3"):
        return False
    try:
        size, offset = _ebml_size(head, 4)
        end = offset + size
        if end > len(head):
            return False
        doc_type = None
        while offset < end:
            width = 9 - head[offset].bit_length()
            if width > 4:
                return False
            element = head[offset : offset + width]
            size, offset = _ebml_size(head, offset + width)
            if offset + size > end:
                return False
            if element == b"\x42\x82":
                if doc_type is not None:
                    return False
                doc_type = head[offset : offset + size]
            offset += size
    except (IndexError, ValueError):
        return False
    return doc_type == (b"webm" if mime_type == "video/webm" else b"matroska")


def _utf8(blob: IngestedBlob, *, svg: bool) -> bool:
    """Validate the entire stream, including bytes beyond the classification head."""
    root = None

    def start_element(name: str, _attrs: dict[str, str]) -> None:
        nonlocal root
        if root is None:
            root = name

    def reject_entity(*_args: object) -> None:
        raise ValueError

    parser = (
        expat.ParserCreate(encoding="utf-8", namespace_separator=" ") if svg else None
    )
    if parser is not None:
        parser.StartElementHandler = start_element
        parser.EntityDeclHandler = reject_entity
    try:
        with blob.object_path.open(encoding="utf-8") as stream:
            while chunk := stream.read(65536):
                if "\0" in chunk:
                    return False
                if parser is not None:
                    parser.Parse(chunk, False)
        if parser is not None:
            parser.Parse("", True)
            return root in {"svg", "http://www.w3.org/2000/svg svg"}
    except (ValueError, expat.ExpatError):
        return False
    return True


def _audio(blob: IngestedBlob, mime_type: str) -> bool:
    head = blob.head
    if mime_type == "audio/mp4":
        return _isobmff(blob)
    if mime_type == "audio/aac":
        # MPEG ADTS has its own sync word and a 13-bit frame length.
        if len(head) < 7 or head[0] != 0xFF or head[1] & 0xF6 != 0xF0:
            return False
        length = (int.from_bytes(head[3:6], "big") >> 5) & 0x1FFF
        return (7 if head[1] & 1 else 9) < length <= blob.size_bytes
    if mime_type == "audio/mpeg":
        # Core already matched ID3 or a non-reserved MPEG frame sync.
        if head.startswith(b"ID3"):
            if len(head) < 10 or head[3] not in {2, 3, 4}:
                return False
            size = 0
            for byte in head[6:10]:
                if byte >= 128:
                    return False
                size = (size << 7) | byte
            return size + 10 <= blob.size_bytes
        return len(head) >= 4
    # These MIME values come only from core magic, never a filename.
    return mime_type in {"audio/wav", "audio/ogg", "audio/flac"}


def verify_task_media(
    blob: IngestedBlob,
    *,
    expected_kind: str,
    attachment_class: str,
    mime_type: str,
) -> tuple[bool, ImageDims | None]:
    """Check container structure or decode content. Core separately requires scans."""
    if expected_kind != attachment_class:
        return False, None
    if attachment_class == "image":
        if mime_type == "image/svg+xml":
            return _utf8(blob, svg=True), None
        dims = probe_image(blob.object_path)
        if dims is None and mime_type in {"image/heic", "image/heif", "image/avif"}:
            return _isobmff(blob), None
        return dims is not None, dims
    if attachment_class == "video":
        if mime_type in {"video/mp4", "video/quicktime"}:
            return _isobmff(blob), None
        return _ebml(blob.head, mime_type), None
    if attachment_class == "audio":
        return _audio(blob, mime_type), None
    if attachment_class == "pdf":
        with blob.object_path.open("rb") as stream:
            stream.seek(max(0, blob.size_bytes - 1024))
            return stream.read().rstrip().endswith(b"%%EOF"), None
    if attachment_class == "text":
        return _utf8(blob, svg=False), None
    return False, None
