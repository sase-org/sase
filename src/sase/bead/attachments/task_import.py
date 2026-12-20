"""Task import adapters for verified mirrors and the strict image-only APIs.

Core decides audience before local CAS ingest. Callers upload synchronously
outside any bead lock and confirm arrival in the intended destination store.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Literal

from sase.agent.identity import agent_marker_present
from sase.bead.attachments._authoring_common import attachment_wire
from sase.bead.attachments._task_import_stores import (
    DestinationContext,
    DestinationKind,
    DestinationProjectInfo,
    TaskImageImportError,
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageUploadError,
    TaskImageValidationError,
    resolve_destination_project,
    resolve_destination_project_and_ctx,
    select_destination_stores,
)
from sase.bead.attachments._task_import_upload import (
    PreparedTaskAttachmentImport,
    PreparedTaskImageImport,
    UploadedTaskAttachmentImport,
    UploadedTaskImageImport,
    confirm_prepared_task_attachment,
    confirm_prepared_task_image,
    upload_prepared_task_attachment,
    upload_prepared_task_image,
)
from sase.bead.attachments._task_media import verify_task_media
from sase.bead.attachments.audience import (
    audience_metadata_path,
    decide_audience,
    gather_audience_facts,
    scan_cas_object,
    write_audience_metadata,
)
from sase.bead.attachments.images import ImageDims, probe_image
from sase.bead.attachments.ingest import (
    IngestError,
    IngestedBlob,
    LocalAttachmentStore,
    ingest_stream,
)
from sase.bead.attachments.store import validate_sha256
from sase.bead.attachments.upload.errors import AttachmentTooLargeError
from sase.bead.attachments.upload.placement import (
    placement_tiers,
    split_wires_by_tier,
)
from sase.config.core import get_machine_name
from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding

_VALIDATION_FAILURE_RULES = frozenset(
    {
        "invalid_image",
        "non_image_media",
        "unreadable_object",
        "unverified_content",
        "invalid_descriptor",
        "unsupported_media",
    }
)
_PRIVATE_TIERS = frozenset({"git", "large"})
_NON_WIDENABLE_METADATA_RULES = frozenset({"sensitive_path"})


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
class _StagedTaskAttachment:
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


def _effective_caller(provenance: TaskImageSourceProvenance) -> str:
    if provenance.caller != "host" or agent_marker_present():
        return "agent"
    return "host"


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


def _evaluate_policy(
    *,
    caller: str,
    destination: str,
    provenance: TaskImageSourceProvenance,
    facts_path: str | None,
    dest_info: DestinationProjectInfo | None,
    staged: _StagedTaskAttachment | None = None,
    mirror: bool = False,
) -> tuple[str, str, str]:
    # The legacy host preflight checks provenance before reading any bytes.
    facts: dict[str, Any] = {
        "caller": caller,
        "destination": destination,
        "owner_authorized": bool(provenance.owner_authorized),
        "writer": provenance.writer,
        "path": facts_path,
        "home": str(Path.home()),
        "sase_home": str(sase_home()),
        "extra_sensitive_patterns": (
            list(dest_info.sensitive_patterns) if dest_info is not None else []
        ),
        "size_bytes": staged.blob.size_bytes if staged else 0,
        "public_max_bytes": (
            int(dest_info.public_max_bytes) if dest_info is not None else 26214400
        ),
        "class": staged.attachment_class if staged else "image",
        "descriptor_valid": staged.descriptor_valid if staged else True,
        "scan": staged.scan if staged else None,
        "unreadable": staged.unreadable if staged else False,
    }
    if mirror:
        assert staged is not None
        decision_binding = require_rust_binding(
            "task_attachment_import_audience_decision"
        )
        facts.update(
            purpose=provenance.purpose,
            mime_type=staged.mime_type,
            content_verified=staged.content_verified,
        )
    else:
        decision_binding = require_rust_binding("task_image_import_audience_decision")
        facts["image_probed"] = staged.content_verified if staged else True
    decision = dict(decision_binding(facts))
    return (
        str(decision.get("outcome") or "refuse"),
        str(decision.get("rule") or ""),
        str(decision.get("reason") or "task image import refused"),
    )


def _raise_for_policy_decision(outcome: str, rule: str, reason: str) -> None:
    if rule in _VALIDATION_FAILURE_RULES:
        raise TaskImageValidationError(reason, rule=rule, outcome=outcome)
    raise TaskImagePolicyError(reason, rule=rule, outcome=outcome)


@contextmanager
def _stage_and_classify(
    stream: BinaryIO,
    *,
    dest_info: DestinationProjectInfo,
    provenance: TaskImageSourceProvenance,
    expected_kind: str | None = None,
) -> Iterator[_StagedTaskAttachment]:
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
        yield _StagedTaskAttachment(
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


def _ingest_staged_to_local_cas(staged: _StagedTaskAttachment) -> Path:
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


def _finish_prepared[Prepared: PreparedTaskAttachmentImport](
    result_type: type[Prepared],
    *,
    dest_info: DestinationProjectInfo,
    visibility: DestinationKind,
    rule: str,
    reason: str,
    staged: _StagedTaskAttachment,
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


def _metadata_payload(sha256: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(audience_metadata_path(sha256).read_text(encoding="utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _metadata_refuses_publish(metadata: dict[str, Any] | None) -> bool:
    """Match ``cli_attachment_publish._metadata_refuses_publish`` criteria."""
    if not metadata:
        return False
    rule = str(metadata.get("rule") or "")
    reason = str(metadata.get("reason") or "")
    if rule in _NON_WIDENABLE_METADATA_RULES:
        return True
    return rule == "scan_hit" and "known" in reason.lower()


def _write_preserving_audience_metadata(sha256: str, rule: str, reason: str) -> None:
    if _metadata_refuses_publish(_metadata_payload(sha256)):
        return
    write_audience_metadata(sha256=sha256, rule=rule, reason=reason, explicit=False)


def _source_path(provenance: TaskImageSourceProvenance) -> str | None:
    raw_path = str(provenance.source_path or "").strip()
    return str(Path(raw_path).expanduser()) if raw_path else None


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
        _effective_caller(provenance),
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
        with _stage_and_classify(
            stream,
            dest_info=dest_info,
            provenance=provenance,
            expected_kind=expected_kind or "",
        ) as staged:
            outcome, rule, reason = _evaluate_policy(
                caller=caller,
                destination=provenance.destination or "unknown",
                provenance=provenance,
                facts_path=_source_path(provenance),
                dest_info=dest_info,
                staged=staged,
                mirror=True,
            )
            if (
                outcome not in ("public", "private")
                or outcome != provenance.destination
            ):
                _raise_for_policy_decision(outcome, rule, reason)

            if outcome == "public" and _metadata_refuses_publish(
                _metadata_payload(staged.blob.sha256)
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
            real_object_path = _ingest_staged_to_local_cas(staged)
    except TaskImageImportError:
        raise
    except (IngestError, OSError, ValueError, RuntimeError):
        raise TaskImageValidationError("cannot verify task attachment") from None

    _write_preserving_audience_metadata(staged.blob.sha256, rule, reason)
    return _finish_prepared(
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


def prepare_task_image_import(
    destination_context: Any,
    provenance: TaskImageSourceProvenance,
    stream: BinaryIO,
) -> PreparedTaskImageImport:
    """Validate, scan, policy-check, CAS-stage, and plan placement for an image."""
    effective_caller = _effective_caller(provenance)
    if effective_caller != "host":
        outcome, rule, reason = _evaluate_policy(
            caller=effective_caller,
            destination=provenance.destination or "unknown",
            provenance=provenance,
            facts_path=None,
            dest_info=None,
        )
        _raise_for_policy_decision(outcome, rule, reason)

    if provenance.destination == "unknown":
        outcome, rule, reason = _evaluate_policy(
            caller=effective_caller,
            destination="unknown",
            provenance=provenance,
            facts_path=None,
            dest_info=None,
        )
        _raise_for_policy_decision(outcome, rule, reason)

    dest_ctx: DestinationContext
    dest_info, dest_ctx = resolve_destination_project_and_ctx(destination_context)

    facts_path = _source_path(provenance)

    preflight_dest = provenance.destination or "private"
    outcome, rule, reason = _evaluate_policy(
        caller=effective_caller,
        destination=preflight_dest,
        provenance=provenance,
        facts_path=facts_path,
        dest_info=dest_info,
    )
    if outcome == "refuse":
        _raise_for_policy_decision(outcome, rule, reason)

    resolved_dest, stores = select_destination_stores(
        dest_info, dest_ctx, provenance.destination
    )

    with _stage_and_classify(
        stream, dest_info=dest_info, provenance=provenance
    ) as staged:
        outcome, rule, reason = _evaluate_policy(
            caller=effective_caller,
            destination=resolved_dest,
            provenance=provenance,
            facts_path=facts_path,
            dest_info=dest_info,
            staged=staged,
        )
        if outcome not in ("public", "private") or outcome != resolved_dest:
            _raise_for_policy_decision(outcome, rule, reason)
        visibility: DestinationKind = "public" if outcome == "public" else "private"

        if staged.dims is None:
            raise TaskImageValidationError("invalid image dimensions")

        real_object_path = _ingest_staged_to_local_cas(staged)

    write_audience_metadata(
        sha256=staged.blob.sha256,
        rule=rule,
        reason=reason,
        explicit=True,
    )
    return _finish_prepared(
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

    with _stage_and_classify(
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
        real_object_path = _ingest_staged_to_local_cas(staged)

    _write_preserving_audience_metadata(staged.blob.sha256, rule, reason)
    return _finish_prepared(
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


__all__ = [
    "DestinationKind",
    "DestinationProjectInfo",
    "PreparedTaskAttachmentImport",
    "PreparedTaskImageImport",
    "TaskAttachmentSourceProvenance",
    "TaskImageImportError",
    "TaskImagePolicyError",
    "TaskImageSourceProvenance",
    "TaskImageStoreError",
    "TaskImageUploadError",
    "TaskImageValidationError",
    "UploadedTaskAttachmentImport",
    "UploadedTaskImageImport",
    "confirm_prepared_task_attachment",
    "confirm_prepared_task_image",
    "import_task_image",
    "prepare_agent_task_attachment_import",
    "prepare_agent_task_image_import",
    "prepare_task_attachment_import",
    "prepare_task_image_import",
    "resolve_destination_project",
    "upload_prepared_task_attachment",
    "upload_prepared_task_image",
]
