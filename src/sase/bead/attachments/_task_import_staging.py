"""Temporary staging, content verification, and local CAS ingest for task imports."""

from __future__ import annotations

import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO

from sase.bead.attachments._task_import_models import (
    StagedTaskAttachment,
    TaskImageSourceProvenance,
)
from sase.bead.attachments._task_import_stores import (
    DestinationProjectInfo,
    TaskImageValidationError,
)
from sase.bead.attachments._task_media import verify_task_media
from sase.bead.attachments.audience import scan_cas_object
from sase.bead.attachments.images import probe_image
from sase.bead.attachments.ingest import (
    IngestError,
    LocalAttachmentStore,
    ingest_stream,
)
from sase.bead.attachments.store import validate_sha256
from sase.core.rust import require_rust_binding


def _normalize_existing_roster(existing: Sequence[Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for item in existing:
        if isinstance(item, Mapping):
            name = item.get("name")
            digest = item.get("sha256")
        else:
            name = getattr(item, "name", None)
            digest = getattr(item, "sha256", None)
        if isinstance(name, str) and name and isinstance(digest, str) and digest:
            rows.append({"name": name, "sha256": digest})
    return rows


def _canonical_filename(
    candidate_name: str,
    mime_type: str,
    canonical_ext: str | None,
) -> str:
    sanitize_binding = require_rust_binding("sanitize_attachment_name")
    classify_binding = require_rust_binding("classify_attachment")

    raw_base = Path(candidate_name).name.strip() or "image"
    sanitized = str(sanitize_binding(raw_base))
    if not sanitized or sanitized in (".", ".."):
        sanitized = "image"
    if canonical_ext:
        suffix = Path(sanitized).suffix
        ext_class = dict(classify_binding(sanitized, b""))
        ext_matches = bool(suffix) and ext_class.get("mime_type") == mime_type
        if not ext_matches:
            stem = Path(sanitized).stem if suffix else sanitized
            if not stem or stem in (".", ".."):
                stem = "image"
            sanitized = str(sanitize_binding(f"{stem}.{canonical_ext}"))
    return sanitized


@contextmanager
def stage_and_classify(
    stream: BinaryIO,
    *,
    dest_info: DestinationProjectInfo,
    provenance: TaskImageSourceProvenance,
    expected_kind: str | None = None,
) -> Iterator[StagedTaskAttachment]:
    """Stage *stream* into a temp CAS, classify, probe, scan, then clean up."""
    classify_binding = require_rust_binding("classify_attachment")
    canonical_ext_binding = require_rust_binding("attachment_canonical_extension")
    unique_binding = require_rust_binding("unique_attachment_name")
    public_relpath_binding = require_rust_binding("attachment_public_object_relpath")

    with tempfile.TemporaryDirectory(prefix="sase-task-import-") as tmp_dir:
        staging_cas = LocalAttachmentStore(Path(tmp_dir) / "cas")
        try:
            staged_blob = ingest_stream(
                stream, store=staging_cas, display_name="<task-image>"
            )
        except (IngestError, OSError, ValueError):
            raise TaskImageValidationError(
                "invalid or unreadable task attachment stream"
            ) from None

        if staged_blob.size_bytes <= 0 or not staging_cas.verify(staged_blob.sha256):
            raise TaskImageValidationError(
                "task attachment stream is empty or failed CAS verification"
            )

        # Only text, SVG and AAC may use an extension hint, and only on
        # the mirror path. Their bytes are independently verified below.
        hint = ""
        if expected_kind is not None:
            suffix = Path(provenance.candidate_name).suffix.lower()
            if suffix in {".md", ".txt", ".svg", ".aac"}:
                hint = provenance.candidate_name
        classified = dict(classify_binding(hint, staged_blob.head))
        attachment_class = str(classified.get("class") or "binary")
        mime_type = str(classified.get("mime_type") or "")
        if expected_kind is None:
            dims = probe_image(staged_blob.object_path)
            verified = (
                dims is not None
                and attachment_class == "image"
                and mime_type.startswith("image/")
            )
        else:
            verified, dims = verify_task_media(
                staged_blob,
                expected_kind=expected_kind,
                attachment_class=attachment_class,
                mime_type=mime_type,
            )

        canonical_ext_raw = canonical_ext_binding(mime_type) if mime_type else None
        canonical_ext = str(canonical_ext_raw) if canonical_ext_raw else None
        public_relpath_ok = False
        if canonical_ext:
            try:
                validate_sha256(staged_blob.sha256)
                public_relpath_binding(staged_blob.sha256, mime_type)
                public_relpath_ok = True
            except Exception:
                public_relpath_ok = False

        sanitized_name = _canonical_filename(
            provenance.candidate_name, mime_type, canonical_ext
        )
        unique_name = str(
            unique_binding(
                sanitized_name,
                staged_blob.sha256,
                _normalize_existing_roster(provenance.existing_attachments),
            )
        )
        descriptor_valid = bool(
            public_relpath_ok
            and (expected_kind is not None or (verified and dims is not None))
            and (dims is None or (dims.width > 0 and dims.height > 0))
            and staged_blob.size_bytes > 0
            and unique_name
        )
        scan = scan_cas_object(
            staged_blob.object_path, max_bytes=dest_info.public_max_bytes
        )
        unreadable = bool(scan is None and not staged_blob.object_path.is_file())
        yield StagedTaskAttachment(
            blob=staged_blob,
            attachment_class=attachment_class,
            mime_type=mime_type,
            dims=dims,
            content_verified=verified,
            descriptor_valid=descriptor_valid,
            unique_name=unique_name,
            sanitized_name=sanitized_name,
            scan=scan,
            unreadable=unreadable,
        )


def ingest_staged_to_local_cas(staged: StagedTaskAttachment) -> Path:
    """Copy a verified staged object into the real local CAS."""
    local_store = LocalAttachmentStore()
    if not local_store.has(staged.blob.sha256) or not local_store.verify(
        staged.blob.sha256
    ):
        with staged.blob.object_path.open("rb") as verified_handle:
            real_blob = ingest_stream(
                verified_handle,
                store=local_store,
                display_name=staged.unique_name,
            )
        if real_blob.sha256 != staged.blob.sha256 or not local_store.verify(
            real_blob.sha256
        ):
            raise TaskImageValidationError("local CAS digest verification failed")
    return local_store.object_path(staged.blob.sha256)
