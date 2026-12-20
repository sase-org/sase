"""Prepared descriptors and synchronous, tier-specific task import uploads."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._task_import_stores import (
    DestinationKind,
    DestinationProjectInfo,
    TaskImageImportError,
    TaskImageStoreError,
    TaskImageUploadError,
    TaskImageValidationError,
    confirm_digest_in_store,
)
from .store import LocalAttachmentStore
from .upload.transfer import upload_wires_now


@dataclass(frozen=True)
class PreparedTaskAttachmentImport:
    """Verified, policy-approved attachment ready for lock-free synchronous upload."""

    destination: DestinationProjectInfo
    visibility: DestinationKind
    rule: str
    reason: str
    sha256: str
    size_bytes: int
    mime_type: str
    width: int | None
    height: int | None
    name: str
    sanitized_name: str
    object_path: Path
    wire: dict[str, Any]
    tiers: list[dict[str, Any]]
    stores: dict[str, Any]
    tier_name: str
    store_role: str


@dataclass(frozen=True)
class PreparedTaskImageImport(PreparedTaskAttachmentImport):
    """The image-only entrypoints always require decoded dimensions."""

    width: int
    height: int


@dataclass(frozen=True)
class UploadedTaskAttachmentImport:
    """Upload confirmation and descriptor returned after remote verification."""

    prepared: PreparedTaskAttachmentImport
    elapsed_seconds: float
    store_role: str
    tier_name: str
    store_label: str
    wire: dict[str, Any]
    visibility: DestinationKind
    sha256: str
    name: str


@dataclass(frozen=True)
class UploadedTaskImageImport(UploadedTaskAttachmentImport):
    """Confirmed upload from an image-only entrypoint."""

    prepared: PreparedTaskImageImport


def _target_store_for_prepared(prepared: PreparedTaskAttachmentImport) -> Any:
    """The destination store for *prepared*, after public/private tier checks."""
    if prepared.visibility == "public":
        if prepared.tier_name != "public" or list(prepared.stores.keys()) != ["public"]:
            raise TaskImageStoreError(
                "public attachment upload refuses fallback to non-public tiers"
            )
    elif prepared.tier_name == "public" or "public" in prepared.stores:
        raise TaskImageStoreError(
            "private attachment upload refuses routing to public tier"
        )

    target_store = prepared.stores.get(prepared.tier_name)
    if target_store is None:
        raise TaskImageStoreError(
            f"missing target store for tier {prepared.tier_name!r}"
        )
    return target_store


def confirm_prepared_task_attachment(prepared: PreparedTaskAttachmentImport) -> None:
    """Confirm *prepared* landed in its intended destination store and tier."""
    target_store = _target_store_for_prepared(prepared)
    try:
        confirm_digest_in_store(
            target_store,
            sha256=prepared.sha256,
            mime_type=prepared.mime_type,
            layout=prepared.visibility,
            tier_name=prepared.tier_name,
        )
    except TaskImageUploadError:
        raise
    except Exception:
        raise TaskImageUploadError("remote confirmation failed") from None


def _upload[Result: UploadedTaskAttachmentImport](
    prepared: PreparedTaskAttachmentImport, result_type: type[Result]
) -> Result:
    """Synchronously upload *prepared* outside any bead lock and verify remote arrival."""
    target_store = _target_store_for_prepared(prepared)

    # The descriptor is a mutable mapping even on a frozen prepared import.
    # Refuse a changed object or audience before the first remote write.
    wire = dict(prepared.wire)
    if (
        wire.get("sha256") != prepared.sha256
        or wire.get("size_bytes") != prepared.size_bytes
        or wire.get("mime_type") != prepared.mime_type
        or wire.get("visibility") != prepared.visibility
    ):
        raise TaskImageValidationError("prepared attachment descriptor changed")
    local_store = LocalAttachmentStore()
    if not local_store.verify(prepared.sha256):
        raise TaskImageValidationError(
            f"local CAS object sha256:{prepared.sha256[:12]} failed verification before upload"
        )

    try:
        elapsed_map = upload_wires_now(
            [wire], {prepared.tier_name: target_store}, tiers=prepared.tiers
        )
    except TaskImageImportError:
        raise
    except Exception:
        raise TaskImageUploadError(
            f"synchronous upload of sha256:{prepared.sha256[:12]} to "
            f"{prepared.store_role} failed"
        ) from None

    if prepared.sha256 not in elapsed_map:
        raise TaskImageUploadError(
            f"synchronous upload did not report sha256:{prepared.sha256[:12]}"
        )

    confirm_prepared_task_attachment(prepared)

    store_label = (
        str(target_store.describe())
        if hasattr(target_store, "describe")
        else prepared.store_role
    )
    return result_type(
        prepared=prepared,
        elapsed_seconds=float(elapsed_map[prepared.sha256]),
        store_role=prepared.store_role,
        tier_name=prepared.tier_name,
        store_label=store_label,
        wire=wire,
        visibility=prepared.visibility,
        sha256=prepared.sha256,
        name=prepared.name,
    )


def upload_prepared_task_attachment(
    prepared: PreparedTaskAttachmentImport,
) -> UploadedTaskAttachmentImport:
    """Upload to the approved tier and require synchronous remote confirmation."""
    return _upload(prepared, UploadedTaskAttachmentImport)


def upload_prepared_task_image(
    prepared: PreparedTaskImageImport,
) -> UploadedTaskImageImport:
    """Upload a verified image and require synchronous remote confirmation."""
    return _upload(prepared, UploadedTaskImageImport)


def confirm_prepared_task_image(prepared: PreparedTaskImageImport) -> None:
    """Confirm an image landed in its intended destination store and tier."""
    confirm_prepared_task_attachment(prepared)
