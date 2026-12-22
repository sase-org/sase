"""Source provenance and staged-object records shared by the task import modules."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sase.bead.attachments.images import ImageDims
from sase.bead.attachments.ingest import IngestedBlob


@dataclass(frozen=True)
class TaskImageSourceProvenance:
    """Source of a task attachment. Only the mirror APIs use purpose."""

    caller: Literal["host", "agent"] = "host"
    writer: str = ""
    owner_authorized: bool = False
    candidate_name: str = "image.png"
    source_path: Path | str | None = None
    destination: Literal["public", "private", "unknown"] | None = None
    existing_attachments: Sequence[Any] = ()
    origin: str | None = None
    purpose: str = "task_mirror"


TaskAttachmentSourceProvenance = TaskImageSourceProvenance


@dataclass(frozen=True)
class StagedTaskAttachment:
    """Verified staging result before local CAS ingest and placement."""

    blob: IngestedBlob
    attachment_class: str
    mime_type: str
    dims: ImageDims | None
    content_verified: bool
    descriptor_valid: bool
    unique_name: str
    sanitized_name: str
    scan: dict[str, Any] | None
    unreadable: bool
