"""Noninteractive task-image import adapters.

The trusted-host entrypoint :func:`prepare_task_image_import` delegates policy
to ``task_image_import_audience_decision``. The agent-safe entrypoint
:func:`prepare_agent_task_image_import` is private-only and takes audience from
the generic ``attachment_audience_decision`` table. Both upload outside any
bead lock with :func:`upload_wires_now` and confirm the object landed in the
intended destination store.

Error messages intentionally omit raw source paths, filenames, and file bytes.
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
from sase.bead.attachments._authoring_common import finish_wire
from sase.bead.attachments._task_import_stores import (
    DestinationContext,
    DestinationKind,
    DestinationProjectInfo,
    TaskImageImportError,
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageUploadError,
    TaskImageValidationError,
    confirm_digest_in_store,
    resolve_destination_project,
    resolve_destination_project_and_ctx,
    select_destination_stores,
)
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
from sase.bead.attachments.upload.transfer import upload_wires_now
from sase.config.core import get_machine_name
from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding

_VALIDATION_FAILURE_RULES = frozenset(
    {"invalid_image", "non_image_media", "unreadable_object"}
)
_PRIVATE_TIERS = frozenset({"git", "large"})
_NON_WIDENABLE_METADATA_RULES = frozenset({"sensitive_path"})


@dataclass(frozen=True)
class TaskImageSourceProvenance:
    """Checked source provenance for one host-mediated task image import."""

    caller: Literal["host", "agent"] = "host"
    writer: str = ""
    owner_authorized: bool = False
    candidate_name: str = "image.png"
    source_path: Path | str | None = None
    destination: Literal["public", "private", "unknown"] | None = None
    existing_attachments: Sequence[Any] = ()
    origin: str | None = None


@dataclass(frozen=True)
class PreparedTaskImageImport:
    """Verified, policy-approved image ready for lock-free synchronous upload."""

    destination: DestinationProjectInfo
    visibility: DestinationKind
    rule: str
    reason: str
    sha256: str
    size_bytes: int
    mime_type: str
    width: int
    height: int
    name: str
    sanitized_name: str
    object_path: Path
    wire: dict[str, Any]
    tiers: list[dict[str, Any]]
    stores: dict[str, Any]
    tier_name: str
    store_role: str


@dataclass(frozen=True)
class UploadedTaskImageImport:
    """Upload confirmation and descriptor returned after remote verification."""

    prepared: PreparedTaskImageImport
    elapsed_seconds: float
    store_role: str
    tier_name: str
    store_label: str
    wire: dict[str, Any]
    visibility: DestinationKind
    sha256: str
    name: str


@dataclass(frozen=True)
class _StagedTaskImage:
    """Verified staging result before local CAS ingest and placement."""

    blob: IngestedBlob
    attachment_class: str
    mime_type: str
    dims: ImageDims | None
    image_probed: bool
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


def _canonical_image_filename(
    candidate_name: str,
    mime_type: str,
    canonical_ext: str | None,
) -> tuple[str, str]:
    sanitize_binding = require_rust_binding("sanitize_attachment_name")
    classify_binding = require_rust_binding("classify_attachment")

    raw_base = Path(candidate_name).name.strip() or "image"
    sanitized = str(sanitize_binding(raw_base))
    if not sanitized or sanitized in (".", ".."):
        sanitized = "image"
    if canonical_ext:
        suffix = Path(sanitized).suffix
        ext_class = dict(classify_binding(sanitized, b""))
        ext_matches = (
            bool(suffix)
            and ext_class.get("class") == "image"
            and ext_class.get("mime_type") == mime_type
        )
        if not ext_matches:
            stem = Path(sanitized).stem if suffix else sanitized
            if not stem or stem in (".", ".."):
                stem = "image"
            sanitized = str(sanitize_binding(f"{stem}.{canonical_ext}"))
    return raw_base, sanitized


def _evaluate_policy(
    *,
    caller: str,
    destination: str,
    provenance: TaskImageSourceProvenance,
    facts_path: str | None,
    dest_info: DestinationProjectInfo | None,
    size_bytes: int,
    attachment_class: str,
    image_probed: bool,
    descriptor_valid: bool,
    scan: dict[str, Any] | None,
    unreadable: bool,
) -> tuple[str, str, str]:
    decision_binding = require_rust_binding("task_image_import_audience_decision")
    facts = {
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
        "size_bytes": int(size_bytes),
        "public_max_bytes": (
            int(dest_info.public_max_bytes) if dest_info is not None else 26214400
        ),
        "class": attachment_class,
        "image_probed": bool(image_probed),
        "descriptor_valid": bool(descriptor_valid),
        "scan": scan,
        "unreadable": bool(unreadable),
    }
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
def _stage_and_classify_image(
    stream: BinaryIO,
    *,
    dest_info: DestinationProjectInfo,
    provenance: TaskImageSourceProvenance,
) -> Iterator[_StagedTaskImage]:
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
        except (IngestError, OSError, ValueError) as exc:
            raise TaskImageValidationError(
                "invalid or unreadable task image stream"
            ) from exc

        if staged_blob.size_bytes <= 0 or not staging_cas.verify(staged_blob.sha256):
            raise TaskImageValidationError(
                "task image stream is empty or failed CAS verification"
            )

        magic_classified = dict(classify_binding("", bytes(staged_blob.head)))
        attachment_class = str(magic_classified.get("class") or "binary")
        mime_type = str(magic_classified.get("mime_type") or "")
        dims = probe_image(staged_blob.object_path)
        image_probed = (
            dims is not None
            and attachment_class == "image"
            and mime_type.startswith("image/")
        )

        canonical_ext_raw = canonical_ext_binding(mime_type) if mime_type else None
        canonical_ext = str(canonical_ext_raw) if canonical_ext_raw else None
        public_relpath_ok = False
        if canonical_ext and image_probed:
            try:
                validate_sha256(staged_blob.sha256)
                public_relpath_binding(staged_blob.sha256, mime_type)
                public_relpath_ok = True
            except Exception:
                public_relpath_ok = False

        _, sanitized_name = _canonical_image_filename(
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
            image_probed
            and public_relpath_ok
            and dims is not None
            and dims.width > 0
            and dims.height > 0
            and staged_blob.size_bytes > 0
            and unique_name
        )
        scan = scan_cas_object(
            staged_blob.object_path, max_bytes=dest_info.public_max_bytes
        )
        unreadable = bool(scan is None and not staged_blob.object_path.is_file())
        yield _StagedTaskImage(
            blob=staged_blob,
            attachment_class=attachment_class,
            mime_type=mime_type,
            dims=dims,
            image_probed=image_probed,
            descriptor_valid=descriptor_valid,
            unique_name=unique_name,
            sanitized_name=sanitized_name,
            scan=scan,
            unreadable=unreadable,
        )


def _ingest_staged_to_local_cas(staged: _StagedTaskImage) -> Path:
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


def _finish_prepared_task_image(
    *,
    dest_info: DestinationProjectInfo,
    visibility: DestinationKind,
    rule: str,
    reason: str,
    staged: _StagedTaskImage,
    real_object_path: Path,
    stores: dict[str, Any],
    origin: str | None,
) -> PreparedTaskImageImport:
    """Build the wire, place it, and return a prepared import."""
    dims = staged.dims
    if dims is None:
        raise TaskImageValidationError("invalid image dimensions")
    wire, _ = finish_wire(
        name=staged.unique_name,
        sanitized=staged.sanitized_name,
        sha256=staged.blob.sha256,
        size_bytes=staged.blob.size_bytes,
        head=bytes(staged.blob.head),
        object_path=real_object_path,
        origin=origin,
        visibility=visibility,
        reason=reason,
        outcome=visibility,
    )
    if wire.get("visibility") != visibility or "image" not in wire:
        raise TaskImageValidationError("attachment descriptor validation failed")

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
    except AttachmentTooLargeError as exc:
        raise TaskImagePolicyError(
            "task image exceeds configured store size limit",
            rule="over_cap",
            outcome="refuse",
        ) from exc

    if len(grouped) != 1:
        raise TaskImageStoreError("unexpected attachment tier assignment")
    tier_name, tier_wires = next(iter(grouped.items()))
    if len(tier_wires) != 1 or tier_name not in stores:
        raise TaskImageStoreError(f"missing upload store for tier {tier_name!r}")
    if visibility == "public" and tier_name != "public":
        raise TaskImageStoreError("public image must route only to the public store")
    if visibility == "private" and tier_name == "public":
        raise TaskImageStoreError("private image must never route to the public store")

    store_role = (
        "attachments"
        if tier_name == "public"
        else ("attachments-private" if tier_name == "git" else "large")
    )
    return PreparedTaskImageImport(
        destination=dest_info,
        visibility=visibility,
        rule=rule,
        reason=reason,
        sha256=staged.blob.sha256,
        size_bytes=staged.blob.size_bytes,
        mime_type=str(wire.get("mime_type") or staged.mime_type),
        width=dims.width,
        height=dims.height,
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


def _write_agent_audience_metadata(sha256: str, rule: str, reason: str) -> None:
    if _metadata_refuses_publish(_metadata_payload(sha256)):
        return
    write_audience_metadata(sha256=sha256, rule=rule, reason=reason, explicit=False)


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
            size_bytes=0,
            attachment_class="image",
            image_probed=True,
            descriptor_valid=True,
            scan=None,
            unreadable=False,
        )
        _raise_for_policy_decision(outcome, rule, reason)

    if provenance.destination == "unknown":
        outcome, rule, reason = _evaluate_policy(
            caller=effective_caller,
            destination="unknown",
            provenance=provenance,
            facts_path=None,
            dest_info=None,
            size_bytes=0,
            attachment_class="image",
            image_probed=True,
            descriptor_valid=True,
            scan=None,
            unreadable=False,
        )
        _raise_for_policy_decision(outcome, rule, reason)

    dest_ctx: DestinationContext
    dest_info, dest_ctx = resolve_destination_project_and_ctx(destination_context)

    facts_path: str | None = None
    if provenance.source_path is not None:
        raw_path = str(provenance.source_path).strip()
        if raw_path:
            facts_path = str(Path(raw_path).expanduser())

    preflight_dest = provenance.destination or "private"
    outcome, rule, reason = _evaluate_policy(
        caller=effective_caller,
        destination=preflight_dest,
        provenance=provenance,
        facts_path=facts_path,
        dest_info=dest_info,
        size_bytes=0,
        attachment_class="image",
        image_probed=True,
        descriptor_valid=True,
        scan=None,
        unreadable=False,
    )
    if outcome == "refuse":
        _raise_for_policy_decision(outcome, rule, reason)

    resolved_dest, stores = select_destination_stores(
        dest_info, dest_ctx, provenance.destination
    )

    with _stage_and_classify_image(
        stream, dest_info=dest_info, provenance=provenance
    ) as staged:
        outcome, rule, reason = _evaluate_policy(
            caller=effective_caller,
            destination=resolved_dest,
            provenance=provenance,
            facts_path=facts_path,
            dest_info=dest_info,
            size_bytes=staged.blob.size_bytes,
            attachment_class=staged.attachment_class,
            image_probed=staged.image_probed,
            descriptor_valid=staged.descriptor_valid,
            scan=staged.scan,
            unreadable=staged.unreadable,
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
    origin = (
        provenance.origin
        if provenance.origin is not None
        else (get_machine_name() or None)
    )
    return _finish_prepared_task_image(
        dest_info=dest_info,
        visibility=visibility,
        rule=rule,
        reason=reason,
        staged=staged,
        real_object_path=real_object_path,
        stores=stores,
        origin=origin,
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

    with _stage_and_classify_image(
        stream, dest_info=dest_info, provenance=provenance
    ) as staged:
        if staged.unreadable:
            raise TaskImageValidationError("unreadable task image object")
        if not staged.image_probed or staged.dims is None:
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

    _write_agent_audience_metadata(staged.blob.sha256, rule, reason)
    origin = (
        provenance.origin
        if provenance.origin is not None
        else (get_machine_name() or None)
    )
    return _finish_prepared_task_image(
        dest_info=dest_info,
        visibility="private",
        rule=rule,
        reason=reason,
        staged=staged,
        real_object_path=real_object_path,
        stores=stores,
        origin=origin,
    )


def _target_store_for_prepared(prepared: PreparedTaskImageImport) -> Any:
    """The destination store for *prepared*, after public/private tier checks."""
    if prepared.visibility == "public":
        if prepared.tier_name != "public" or list(prepared.stores.keys()) != ["public"]:
            raise TaskImageStoreError(
                "public image upload refuses fallback to non-public tiers"
            )
    elif prepared.tier_name == "public" or "public" in prepared.stores:
        raise TaskImageStoreError("private image upload refuses routing to public tier")

    target_store = prepared.stores.get(prepared.tier_name)
    if target_store is None:
        raise TaskImageStoreError(
            f"missing target store for tier {prepared.tier_name!r}"
        )
    return target_store


def confirm_prepared_task_image(prepared: PreparedTaskImageImport) -> None:
    """Confirm *prepared* landed in its intended destination store and tier."""
    target_store = _target_store_for_prepared(prepared)
    confirm_digest_in_store(
        target_store,
        sha256=prepared.sha256,
        mime_type=prepared.mime_type,
        layout=prepared.visibility,
        tier_name=prepared.tier_name,
    )


def upload_prepared_task_image(
    prepared: PreparedTaskImageImport,
) -> UploadedTaskImageImport:
    """Synchronously upload *prepared* outside any bead lock and verify remote arrival."""
    target_store = _target_store_for_prepared(prepared)

    local_store = LocalAttachmentStore()
    if not local_store.verify(prepared.sha256):
        raise TaskImageValidationError(
            f"local CAS object sha256:{prepared.sha256[:12]} failed verification before upload"
        )

    try:
        elapsed_map = upload_wires_now(
            [prepared.wire], prepared.stores, tiers=prepared.tiers
        )
    except TaskImageImportError:
        raise
    except Exception as exc:
        raise TaskImageUploadError(
            f"synchronous upload of sha256:{prepared.sha256[:12]} to "
            f"{prepared.store_role} failed"
        ) from exc

    if prepared.sha256 not in elapsed_map:
        raise TaskImageUploadError(
            f"synchronous upload did not report sha256:{prepared.sha256[:12]}"
        )

    confirm_digest_in_store(
        target_store,
        sha256=prepared.sha256,
        mime_type=prepared.mime_type,
        layout=prepared.visibility,
        tier_name=prepared.tier_name,
    )

    store_label = (
        str(target_store.describe())
        if hasattr(target_store, "describe")
        else prepared.store_role
    )
    return UploadedTaskImageImport(
        prepared=prepared,
        elapsed_seconds=float(elapsed_map[prepared.sha256]),
        store_role=prepared.store_role,
        tier_name=prepared.tier_name,
        store_label=store_label,
        wire=dict(prepared.wire),
        visibility=prepared.visibility,
        sha256=prepared.sha256,
        name=prepared.name,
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
    "PreparedTaskImageImport",
    "TaskImageImportError",
    "TaskImagePolicyError",
    "TaskImageSourceProvenance",
    "TaskImageStoreError",
    "TaskImageUploadError",
    "TaskImageValidationError",
    "UploadedTaskImageImport",
    "confirm_prepared_task_image",
    "import_task_image",
    "prepare_agent_task_image_import",
    "prepare_task_image_import",
    "resolve_destination_project",
    "upload_prepared_task_image",
]
