"""Receipt and ledger validation for sudo approvals."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sase.notification_gates.durability import canonical_json_bytes
from sase.notification_gates.input_bounds import MAX_INPUT_BYTES, check_input_bounds
from sase.notification_gates.models import GateError
from sase.sudo.core import DEFAULT_SUDO_CORE, SudoCoreBinding
from sase.sudo.models import contains_credential_shape, redact_credential_shaped_text

SETTLEMENT_JSON_SAFETY_MARGIN_BYTES = 512

# Mirrors sase-core `SUDO_MAX_OUTPUT_TAIL_BYTES` and `SUDO_MAX_DIAGNOSTIC_BYTES`
# in crates/sase_core/src/sudo.rs. Redaction can grow a field past these core
# limits, so the sanitizer trims redacted text back to them.
SUDO_MAX_OUTPUT_TAIL_BYTES = 64 * 1024
SUDO_MAX_DIAGNOSTIC_BYTES = 2048


def validate_sudo_receipt(
    receipt: object,
    *,
    manifest_sha256: str,
    selected_command_ids: Sequence[str],
    manifest: Mapping[str, Any] | None = None,
    core: SudoCoreBinding = DEFAULT_SUDO_CORE,
) -> dict[str, Any]:
    """Return a normalized runner receipt or raise."""
    if not isinstance(receipt, Mapping):
        raise GateError("invalid_sudo_receipt", "receipt", "receipt must be an object")
    data = _sanitize_sudo_receipt(receipt)
    if contains_credential_shape(_credential_scan_data(data)):
        raise GateError(
            "credential_field_rejected",
            "receipt",
            "sudo runner receipt contains credential-shaped data",
        )
    normalized = core.validate_ledger(data, manifest)
    normalized = _sanitize_sudo_receipt(normalized)
    if contains_credential_shape(_credential_scan_data(normalized)):
        raise GateError(
            "credential_field_rejected",
            "receipt",
            "sudo runner receipt contains credential-shaped data",
        )
    if normalized.get("manifest_sha256") != manifest_sha256:
        raise GateError(
            "receipt_hash_mismatch",
            "receipt.manifest_sha256",
            "sudo runner receipt does not match the reviewed manifest",
        )
    entries = normalized.get("entries")
    if not isinstance(entries, list):
        raise GateError(
            "invalid_sudo_receipt", "receipt.entries", "entries must be an array"
        )
    allowed = set(selected_command_ids)
    seen: set[str] = set()
    for index, item in enumerate(entries):
        if not isinstance(item, Mapping):
            raise GateError(
                "invalid_sudo_receipt",
                f"receipt.entries[{index}]",
                "ledger entry must be an object",
            )
        command_id = item.get("id")
        if command_id not in allowed:
            raise GateError(
                "invalid_sudo_receipt",
                f"receipt.entries[{index}].id",
                "ledger command id is not in the reviewed manifest",
            )
        if command_id in seen:
            raise GateError(
                "invalid_sudo_receipt",
                f"receipt.entries[{index}].id",
                "ledger command id is repeated",
            )
        seen.add(str(command_id))
    missing = sorted(allowed - seen)
    if missing:
        raise GateError(
            "invalid_sudo_receipt",
            "receipt.entries",
            f"ledger is missing command id(s): {', '.join(missing)}",
        )
    return normalized


def fit_sudo_receipt_for_settlement(
    receipt: object,
    *,
    selected_command_ids: Sequence[str],
    core: SudoCoreBinding = DEFAULT_SUDO_CORE,
) -> object:
    """Trim ledger tails so the approve option input fits the gate budget."""
    if not isinstance(receipt, Mapping):
        return receipt
    receipt = _sanitize_sudo_receipt(receipt)
    command_ids = [str(item) for item in selected_command_ids]
    overhead = len(canonical_json_bytes({"command_ids": command_ids, "receipt": {}}))
    max_json_bytes = MAX_INPUT_BYTES - overhead - SETTLEMENT_JSON_SAFETY_MARGIN_BYTES
    if max_json_bytes < 0:
        raise GateError(
            "sudo_ledger_unfittable",
            "receipt",
            "sudo ledger cannot fit the gate input budget even with empty output tails",
        )
    fitted = core.fit_ledger(dict(receipt), max_json_bytes)
    approve_input = {"command_ids": command_ids, "receipt": fitted}
    try:
        check_input_bounds(approve_input, "option approve input")
    except GateError as exc:
        raise GateError(
            "sudo_ledger_unfittable",
            "receipt",
            f"fitted sudo ledger still exceeds the gate input budget: {exc}",
        ) from exc
    return fitted


def _truncate_utf8_head(value: str, max_bytes: int) -> str:
    """Keep the beginning of *value* within *max_bytes* of UTF-8."""
    raw = value.encode("utf-8")
    if len(raw) <= max_bytes:
        return value
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _truncate_utf8_tail(value: str, max_bytes: int) -> str:
    """Keep the end of *value* within *max_bytes* of UTF-8, as the runner does."""
    raw = value.encode("utf-8")
    if len(raw) <= max_bytes:
        return value
    return raw[-max_bytes:].decode("utf-8", errors="ignore")


def _sanitize_sudo_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Redact credential-shaped values in command output and runner diagnostics."""
    data = dict(receipt)
    diagnostic = data.get("diagnostic")
    if isinstance(diagnostic, str):
        redacted = redact_credential_shaped_text(diagnostic)
        if (
            len(redacted.encode("utf-8")) > SUDO_MAX_DIAGNOSTIC_BYTES
            and len(diagnostic.encode("utf-8")) <= SUDO_MAX_DIAGNOSTIC_BYTES
        ):
            redacted = _truncate_utf8_head(redacted, SUDO_MAX_DIAGNOSTIC_BYTES)
        data["diagnostic"] = redacted
    entries = data.get("entries")
    if isinstance(entries, list):
        sanitized_entries: list[object] = []
        for item in entries:
            if not isinstance(item, Mapping):
                sanitized_entries.append(item)
                continue
            entry = dict(item)
            output_tail = entry.get("output_tail")
            if isinstance(output_tail, str):
                redacted = redact_credential_shaped_text(output_tail)
                if (
                    len(redacted.encode("utf-8")) > SUDO_MAX_OUTPUT_TAIL_BYTES
                    and len(output_tail.encode("utf-8")) <= SUDO_MAX_OUTPUT_TAIL_BYTES
                ):
                    redacted = _truncate_utf8_tail(redacted, SUDO_MAX_OUTPUT_TAIL_BYTES)
                entry["output_tail"] = redacted
            sanitized_entries.append(entry)
        data["entries"] = sanitized_entries
    return data


def _credential_scan_data(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Keep credential-shaped keys and non-output values in the scan."""
    data = dict(receipt)
    if isinstance(data.get("diagnostic"), str):
        data.pop("diagnostic")
    entries = data.get("entries")
    if isinstance(entries, list):
        scan_entries: list[object] = []
        for item in entries:
            if not isinstance(item, Mapping):
                scan_entries.append(item)
                continue
            entry = dict(item)
            if isinstance(entry.get("output_tail"), str):
                entry.pop("output_tail")
            scan_entries.append(entry)
        data["entries"] = scan_entries
    return data


__all__ = [
    "fit_sudo_receipt_for_settlement",
    "validate_sudo_receipt",
]
