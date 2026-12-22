"""Upload tier placement and prepared descriptors for staged task imports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.bead.attachments._authoring_common import attachment_wire
from sase.bead.attachments._task_import_models import StagedTaskAttachment
from sase.bead.attachments._task_import_stores import (
    DestinationKind,
    DestinationProjectInfo,
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageValidationError,
)
from sase.bead.attachments._task_import_upload import (
    PreparedTaskAttachmentImport,
    PreparedTaskImageImport,
)
from sase.bead.attachments.upload.errors import AttachmentTooLargeError
from sase.bead.attachments.upload.placement import (
    placement_tiers,
    split_wires_by_tier,
)
from sase.config.core import get_machine_name


def finish_prepared[Prepared: PreparedTaskAttachmentImport](
    result_type: type[Prepared],
    *,
    dest_info: DestinationProjectInfo,
    visibility: DestinationKind,
    rule: str,
    reason: str,
    staged: StagedTaskAttachment,
    real_object_path: Path,
    stores: dict[str, Any],
    origin: str | None,
) -> Prepared:
    """Build the wire, place it, and return a prepared import."""
    dims = staged.dims
    if result_type is PreparedTaskImageImport and dims is None:
        raise TaskImageValidationError("invalid image dimensions")
    wire = attachment_wire(
        name=staged.unique_name,
        sha256=staged.blob.sha256,
        size_bytes=staged.blob.size_bytes,
        mime_type=staged.mime_type,
        dims=(dims.width, dims.height) if dims else None,
        origin=origin if origin is not None else (get_machine_name() or None),
        visibility=visibility,
    )

    tiers = placement_tiers(
        stores,
        git_max_bytes=dest_info.git_max_bytes,
        public_max_bytes=dest_info.public_max_bytes,
        audience=visibility,
    )
    if not tiers:
        raise TaskImageStoreError(
            f"no upload placement tiers available for {visibility} destination"
        )
    try:
        grouped = split_wires_by_tier([wire], tiers)
    except AttachmentTooLargeError:
        raise TaskImagePolicyError(
            "task attachment exceeds configured store size limit",
            rule="over_cap",
            outcome="refuse",
        ) from None

    if len(grouped) != 1:
        raise TaskImageStoreError("unexpected attachment tier assignment")
    tier_name, tier_wires = next(iter(grouped.items()))
    if len(tier_wires) != 1 or tier_name not in stores:
        raise TaskImageStoreError(f"missing upload store for tier {tier_name!r}")
    if visibility == "public" and tier_name != "public":
        raise TaskImageStoreError(
            "public attachment must route only to the public store"
        )
    if visibility == "private" and tier_name == "public":
        raise TaskImageStoreError(
            "private attachment must never route to the public store"
        )

    store_role = (
        "attachments"
        if tier_name == "public"
        else ("attachments-private" if tier_name == "git" else "large")
    )
    return result_type(
        destination=dest_info,
        visibility=visibility,
        rule=rule,
        reason=reason,
        sha256=staged.blob.sha256,
        size_bytes=staged.blob.size_bytes,
        mime_type=staged.mime_type,
        width=dims.width if dims else None,
        height=dims.height if dims else None,
        name=staged.unique_name,
        sanitized_name=staged.sanitized_name,
        object_path=real_object_path,
        wire=wire,
        tiers=tiers,
        stores=stores,
        store_role=store_role,
        tier_name=tier_name,
    )
