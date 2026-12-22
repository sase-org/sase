"""Strict image-only task imports for trusted hosts and private agent claims."""

from __future__ import annotations

from typing import Any, BinaryIO

from sase.bead.attachments._task_import_models import TaskImageSourceProvenance
from sase.bead.attachments._task_import_placement import finish_prepared
from sase.bead.attachments._task_import_policy import (
    evaluate_policy,
    raise_for_policy_decision,
    resolve_effective_caller,
    resolve_source_path,
    write_preserving_audience_metadata,
)
from sase.bead.attachments._task_import_staging import (
    ingest_staged_to_local_cas,
    stage_and_classify,
)
from sase.bead.attachments._task_import_stores import (
    DestinationContext,
    DestinationKind,
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageValidationError,
    resolve_destination_project_and_ctx,
    select_destination_stores,
)
from sase.bead.attachments._task_import_upload import (
    PreparedTaskImageImport,
    UploadedTaskImageImport,
    upload_prepared_task_image,
)
from sase.bead.attachments.audience import (
    decide_audience,
    gather_audience_facts,
    write_audience_metadata,
)

_PRIVATE_TIERS = frozenset({"git", "large"})


def prepare_task_image_import(
    destination_context: Any,
    provenance: TaskImageSourceProvenance,
    stream: BinaryIO,
) -> PreparedTaskImageImport:
    """Validate, scan, policy-check, CAS-stage, and plan placement for an image."""
    effective_caller = resolve_effective_caller(provenance)
    if effective_caller != "host":
        outcome, rule, reason = evaluate_policy(
            caller=effective_caller,
            destination=provenance.destination or "unknown",
            provenance=provenance,
            facts_path=None,
            dest_info=None,
        )
        raise_for_policy_decision(outcome, rule, reason)

    if provenance.destination == "unknown":
        outcome, rule, reason = evaluate_policy(
            caller=effective_caller,
            destination="unknown",
            provenance=provenance,
            facts_path=None,
            dest_info=None,
        )
        raise_for_policy_decision(outcome, rule, reason)

    dest_ctx: DestinationContext
    dest_info, dest_ctx = resolve_destination_project_and_ctx(destination_context)

    facts_path = resolve_source_path(provenance)

    preflight_dest = provenance.destination or "private"
    outcome, rule, reason = evaluate_policy(
        caller=effective_caller,
        destination=preflight_dest,
        provenance=provenance,
        facts_path=facts_path,
        dest_info=dest_info,
    )
    if outcome == "refuse":
        raise_for_policy_decision(outcome, rule, reason)

    resolved_dest, stores = select_destination_stores(
        dest_info, dest_ctx, provenance.destination
    )

    with stage_and_classify(
        stream, dest_info=dest_info, provenance=provenance
    ) as staged:
        outcome, rule, reason = evaluate_policy(
            caller=effective_caller,
            destination=resolved_dest,
            provenance=provenance,
            facts_path=facts_path,
            dest_info=dest_info,
            staged=staged,
        )
        if outcome not in ("public", "private") or outcome != resolved_dest:
            raise_for_policy_decision(outcome, rule, reason)
        visibility: DestinationKind = "public" if outcome == "public" else "private"

        if staged.dims is None:
            raise TaskImageValidationError("invalid image dimensions")

        real_object_path = ingest_staged_to_local_cas(staged)

    write_audience_metadata(
        sha256=staged.blob.sha256,
        rule=rule,
        reason=reason,
        explicit=True,
    )
    return finish_prepared(
        PreparedTaskImageImport,
        dest_info=dest_info,
        visibility=visibility,
        rule=rule,
        reason=reason,
        staged=staged,
        real_object_path=real_object_path,
        stores=stores,
        origin=provenance.origin,
    )


def prepare_agent_task_image_import(
    destination_context: Any,
    provenance: TaskImageSourceProvenance,
    stream: BinaryIO,
) -> PreparedTaskImageImport:
    """Import one verified task image into private destination stores only.

    Ignores trusted-host caller checks and ``owner_authorized``. Audience comes
    from the generic core table; the result is always private.
    """
    if provenance.destination != "private":
        raise TaskImagePolicyError(
            "agent task image import requires a private destination",
            rule="agent_private_only",
            outcome="refuse",
        )

    dest_info, dest_ctx = resolve_destination_project_and_ctx(destination_context)
    resolved_dest, stores = select_destination_stores(dest_info, dest_ctx, "private")
    _require_private_destination_stores(resolved_dest, stores)

    with stage_and_classify(
        stream, dest_info=dest_info, provenance=provenance
    ) as staged:
        if staged.unreadable:
            raise TaskImageValidationError("unreadable task image object")
        if not staged.content_verified or staged.dims is None:
            raise TaskImageValidationError("invalid image dimensions")
        if not staged.descriptor_valid:
            raise TaskImageValidationError("attachment descriptor validation failed")

        facts = gather_audience_facts(
            source_path=None,
            size_bytes=staged.blob.size_bytes,
            attachment_class=staged.attachment_class,
            scan=staged.scan,
            requested="auto",
            actor="agent",
            public_max_bytes=dest_info.public_max_bytes,
        )
        decision = decide_audience(facts)
        outcome = str(decision.get("outcome") or "")
        rule = str(decision.get("rule") or "")
        reason = str(decision.get("reason") or "task image import refused")
        if outcome != "private":
            raise TaskImagePolicyError(
                reason or "task image import refused",
                rule=rule or "agent_private_only",
                outcome=outcome or "refuse",
            )
        real_object_path = ingest_staged_to_local_cas(staged)

    write_preserving_audience_metadata(staged.blob.sha256, rule, reason)
    return finish_prepared(
        PreparedTaskImageImport,
        dest_info=dest_info,
        visibility="private",
        rule=rule,
        reason=reason,
        staged=staged,
        real_object_path=real_object_path,
        stores=stores,
        origin=provenance.origin,
    )


def import_task_image(
    destination_context: Any,
    provenance: TaskImageSourceProvenance,
    stream: BinaryIO,
) -> UploadedTaskImageImport:
    """Prepare, validate, synchronously upload, and remotely confirm one task image."""
    prepared = prepare_task_image_import(destination_context, provenance, stream)
    return upload_prepared_task_image(prepared)


def _require_private_destination_stores(
    resolved_dest: DestinationKind,
    stores: dict[str, Any],
) -> None:
    if resolved_dest != "private" or "public" in stores:
        raise TaskImageStoreError(
            "agent task image import requires a private destination store"
        )
    if not stores or not frozenset(stores).issubset(_PRIVATE_TIERS):
        raise TaskImageStoreError("no usable private attachment store is configured")
