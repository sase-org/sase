"""Core audience policy and recorded audience metadata for task imports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.agent.identity import agent_marker_present
from sase.bead.attachments._task_import_models import (
    StagedTaskAttachment,
    TaskImageSourceProvenance,
)
from sase.bead.attachments._task_import_stores import (
    DestinationProjectInfo,
    TaskImagePolicyError,
    TaskImageValidationError,
)
from sase.bead.attachments.audience import (
    audience_metadata_path,
    write_audience_metadata,
)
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
_NON_WIDENABLE_METADATA_RULES = frozenset({"sensitive_path"})


def resolve_effective_caller(provenance: TaskImageSourceProvenance) -> str:
    if provenance.caller != "host" or agent_marker_present():
        return "agent"
    return "host"


def resolve_source_path(provenance: TaskImageSourceProvenance) -> str | None:
    raw_path = str(provenance.source_path or "").strip()
    return str(Path(raw_path).expanduser()) if raw_path else None


def evaluate_policy(
    *,
    caller: str,
    destination: str,
    provenance: TaskImageSourceProvenance,
    facts_path: str | None,
    dest_info: DestinationProjectInfo | None,
    staged: StagedTaskAttachment | None = None,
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


def raise_for_policy_decision(outcome: str, rule: str, reason: str) -> None:
    if rule in _VALIDATION_FAILURE_RULES:
        raise TaskImageValidationError(reason, rule=rule, outcome=outcome)
    raise TaskImagePolicyError(reason, rule=rule, outcome=outcome)


def metadata_payload(sha256: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(audience_metadata_path(sha256).read_text(encoding="utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def metadata_refuses_publish(metadata: dict[str, Any] | None) -> bool:
    """Match ``cli_attachment_publish._metadata_refuses_publish`` criteria."""
    if not metadata:
        return False
    rule = str(metadata.get("rule") or "")
    reason = str(metadata.get("reason") or "")
    if rule in _NON_WIDENABLE_METADATA_RULES:
        return True
    return rule == "scan_hit" and "known" in reason.lower()


def write_preserving_audience_metadata(sha256: str, rule: str, reason: str) -> None:
    if metadata_refuses_publish(metadata_payload(sha256)):
        return
    write_audience_metadata(sha256=sha256, rule=rule, reason=reason, explicit=False)
