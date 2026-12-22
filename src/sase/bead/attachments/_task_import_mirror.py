"""Verified mirror imports of task attachments for hosts and agents."""

from __future__ import annotations

from typing import Any, BinaryIO

from sase.bead.attachments._task_import_placement import finish_prepared
from sase.bead.attachments._task_import_models import TaskAttachmentSourceProvenance
from sase.bead.attachments._task_import_policy import (
    evaluate_policy,
    metadata_payload,
    metadata_refuses_publish,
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
    TaskImageImportError,
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageValidationError,
    resolve_destination_project_and_ctx,
    select_destination_stores,
)
from sase.bead.attachments._task_import_upload import PreparedTaskAttachmentImport
from sase.bead.attachments.ingest import IngestError


def prepare_task_attachment_import(
    destination_context: Any,
    provenance: TaskAttachmentSourceProvenance,
    stream: BinaryIO,
    *,
    expected_kind: str,
) -> PreparedTaskAttachmentImport:
    """Prepare a mirror for dispatch or redo, respecting ambient agent markers."""
    return _prepare_mirror(
        destination_context,
        provenance,
        stream,
        expected_kind,
        resolve_effective_caller(provenance),
    )


def prepare_agent_task_attachment_import(
    destination_context: Any,
    provenance: TaskAttachmentSourceProvenance,
    stream: BinaryIO,
    *,
    expected_kind: str,
) -> PreparedTaskAttachmentImport:
    """Prepare a mirror for a claim, always as an agent."""
    return _prepare_mirror(
        destination_context, provenance, stream, expected_kind, "agent"
    )


def _prepare_mirror(
    destination_context: Any,
    provenance: TaskAttachmentSourceProvenance,
    stream: BinaryIO,
    expected_kind: str,
    caller: str,
) -> PreparedTaskAttachmentImport:
    try:
        dest_info, dest_ctx = resolve_destination_project_and_ctx(destination_context)
    except Exception:
        raise TaskImageStoreError(
            "cannot resolve task attachment destination"
        ) from None

    try:
        with stage_and_classify(
            stream,
            dest_info=dest_info,
            provenance=provenance,
            expected_kind=expected_kind or "",
        ) as staged:
            outcome, rule, reason = evaluate_policy(
                caller=caller,
                destination=provenance.destination or "unknown",
                provenance=provenance,
                facts_path=resolve_source_path(provenance),
                dest_info=dest_info,
                staged=staged,
                mirror=True,
            )
            if (
                outcome not in ("public", "private")
                or outcome != provenance.destination
            ):
                raise_for_policy_decision(outcome, rule, reason)

            if outcome == "public" and metadata_refuses_publish(
                metadata_payload(staged.blob.sha256)
            ):
                raise TaskImagePolicyError(
                    "previous publish refusal", rule="publish_refused", outcome="refuse"
                )
            try:
                visibility, stores = select_destination_stores(
                    dest_info, dest_ctx, outcome
                )
            except Exception:
                raise TaskImageStoreError(
                    "cannot verify task attachment store"
                ) from None
            if visibility != outcome:
                raise TaskImageStoreError("attachment store audience mismatch")
            real_object_path = ingest_staged_to_local_cas(staged)
    except TaskImageImportError:
        raise
    except (IngestError, OSError, ValueError, RuntimeError):
        raise TaskImageValidationError("cannot verify task attachment") from None

    write_preserving_audience_metadata(staged.blob.sha256, rule, reason)
    return finish_prepared(
        PreparedTaskAttachmentImport,
        dest_info=dest_info,
        visibility=visibility,
        rule=rule,
        reason=reason,
        staged=staged,
        real_object_path=real_object_path,
        stores=stores,
        origin=provenance.origin,
    )
