"""Focused sudo ledger settlement tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from sase.notification_gates.models import GateError
from sase.sudo.core import DEFAULT_SUDO_CORE
from sase.sudo.receipt import (
    SUDO_MAX_DIAGNOSTIC_BYTES,
    SUDO_MAX_OUTPUT_TAIL_BYTES,
    fit_sudo_receipt_for_settlement,
    validate_sudo_receipt,
)

__all__ = [
    "test_sudo_receipt_redacts_output_and_diagnostic_before_fitting",
    "test_sudo_receipt_redacts_match_at_output_tail_truncation_boundary",
    "test_sudo_receipt_still_rejects_credential_keys",
    "test_sudo_redacted_tail_at_core_limit_settles_with_real_core",
    "test_sudo_redacted_tail_of_many_matches_settles_with_real_core",
    "test_sudo_redacted_tail_trims_multibyte_without_splitting",
    "test_sudo_redacted_diagnostic_at_core_limit_settles_with_real_core",
    "test_sudo_redacted_receipt_refit_is_stable_with_real_core",
    "test_sudo_oversize_tail_before_redaction_still_refused",
]


class _IdentitySudoCore:
    def validate_ledger(
        self, ledger: Mapping[str, Any], manifest: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        del manifest
        return dict(ledger)

    def fit_ledger(
        self, ledger: Mapping[str, Any], max_json_bytes: int
    ) -> dict[str, Any]:
        del max_json_bytes
        return dict(ledger)


def _receipt_with_output_tail(output_tail: str) -> dict[str, Any]:
    return {
        "manifest_sha256": "a" * 64,
        "entries": [{"id": "refresh", "output_tail": output_tail}],
        "diagnostic": None,
    }


def test_sudo_receipt_redacts_output_and_diagnostic_before_fitting() -> None:
    receipt = _receipt_with_output_tail("")
    command_ids = ("refresh",)
    manifest_sha256 = receipt["manifest_sha256"]
    output_value = "output-canary-27"
    diagnostic_value = "diagnostic-canary-81"
    receipt["entries"][0]["output_tail"] = (
        f'before token={output_value} middle password="quoted {output_value}" '
        f"after secret={output_value}"
    )
    receipt["diagnostic"] = f"runner failed token='{diagnostic_value}' safely"

    fitted = fit_sudo_receipt_for_settlement(
        receipt, selected_command_ids=command_ids, core=_IdentitySudoCore()
    )
    normalized = validate_sudo_receipt(
        fitted,
        manifest_sha256=manifest_sha256,
        selected_command_ids=command_ids,
        core=_IdentitySudoCore(),
    )
    tail = normalized["entries"][0]["output_tail"]
    assert tail == (
        "before token=[REDACTED] middle password=[REDACTED] after secret=[REDACTED]"
    )
    assert normalized["diagnostic"] == "runner failed token=[REDACTED] safely"
    assert output_value not in str(normalized)
    assert diagnostic_value not in str(normalized)

    # The approve command validates the already-fitted receipt a second time.
    assert (
        validate_sudo_receipt(
            normalized,
            manifest_sha256=manifest_sha256,
            selected_command_ids=command_ids,
            core=_IdentitySudoCore(),
        )
        == normalized
    )


def test_sudo_receipt_redacts_match_at_output_tail_truncation_boundary() -> None:
    receipt = _receipt_with_output_tail("")
    command_ids = ("refresh",)
    manifest_sha256 = receipt["manifest_sha256"]
    receipt["entries"][0]["output_tail"] = "x" * (8192 - len("token=sec")) + "token=sec"

    fitted = fit_sudo_receipt_for_settlement(
        receipt, selected_command_ids=command_ids, core=_IdentitySudoCore()
    )
    normalized = validate_sudo_receipt(
        fitted,
        manifest_sha256=manifest_sha256,
        selected_command_ids=command_ids,
        core=_IdentitySudoCore(),
    )

    assert normalized["entries"][0]["output_tail"].endswith("token=[REDACTED]")


def test_sudo_receipt_still_rejects_credential_keys() -> None:
    with pytest.raises(GateError) as excinfo:
        validate_sudo_receipt(
            {"password": "still forbidden"},
            manifest_sha256="a" * 64,
            selected_command_ids=(),
        )
    assert excinfo.value.code == "credential_field_rejected"

    receipt = _receipt_with_output_tail("")
    receipt["entries"][0]["status"] = "token=still-forbidden"
    with pytest.raises(GateError) as excinfo:
        validate_sudo_receipt(
            receipt,
            manifest_sha256=receipt["manifest_sha256"],
            selected_command_ids=("refresh",),
            core=_IdentitySudoCore(),
        )
    assert excinfo.value.code == "credential_field_rejected"


def _completed_ledger_with_tail(tail: str, *, request_id: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "request_id": request_id,
        "manifest_sha256": "a" * 64,
        "outcome": "completed",
        "entries": [
            {
                "id": "refresh",
                "status": "ran",
                "exit_code": 0,
                "duration_seconds": 0.0,
                "output_tail": tail,
            }
        ],
        "diagnostic": None,
    }


def _settle_with_real_core(
    ledger: dict[str, Any], *, request_id: str
) -> dict[str, Any]:
    fitted = fit_sudo_receipt_for_settlement(
        ledger,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )
    return validate_sudo_receipt(
        fitted,
        manifest_sha256="a" * 64,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )


def test_sudo_redacted_tail_at_core_limit_settles_with_real_core() -> None:
    tail = "x" * (SUDO_MAX_OUTPUT_TAIL_BYTES - len("token=abc")) + "token=abc"
    assert len(tail.encode("utf-8")) == SUDO_MAX_OUTPUT_TAIL_BYTES
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-redact-tail-limit")
    normalized = _settle_with_real_core(ledger, request_id="sudo-redact-tail-limit")
    result_tail = normalized["entries"][0]["output_tail"]
    assert len(result_tail.encode("utf-8")) <= SUDO_MAX_OUTPUT_TAIL_BYTES
    assert result_tail.endswith("token=[REDACTED]")
    assert "token=abc" not in str(normalized)
    assert tail not in str(normalized)


def test_sudo_redacted_tail_of_many_matches_settles_with_real_core() -> None:
    tail = "token=a " * (SUDO_MAX_OUTPUT_TAIL_BYTES // len("token=a "))
    assert len(tail.encode("utf-8")) == SUDO_MAX_OUTPUT_TAIL_BYTES
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-redact-many")
    normalized = _settle_with_real_core(ledger, request_id="sudo-redact-many")
    result_tail = normalized["entries"][0]["output_tail"]
    assert len(result_tail.encode("utf-8")) <= SUDO_MAX_OUTPUT_TAIL_BYTES
    assert "token=[REDACTED]" in result_tail
    assert tail not in str(normalized)


def test_sudo_redacted_tail_trims_multibyte_without_splitting() -> None:
    prefix = "é" * 1000
    filler_len = SUDO_MAX_OUTPUT_TAIL_BYTES - len(prefix.encode("utf-8")) - 9
    tail = prefix + "x" * filler_len + "token=abc"
    assert len(tail.encode("utf-8")) == SUDO_MAX_OUTPUT_TAIL_BYTES
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-redact-multibyte")
    normalized = _settle_with_real_core(ledger, request_id="sudo-redact-multibyte")
    result_tail = normalized["entries"][0]["output_tail"]
    assert len(result_tail.encode("utf-8")) <= SUDO_MAX_OUTPUT_TAIL_BYTES
    result_tail.encode("utf-8").decode("utf-8")
    assert "token=abc" not in str(normalized)
    assert tail not in str(normalized)


def test_sudo_redacted_diagnostic_at_core_limit_settles_with_real_core() -> None:
    diagnostic = "y" * (SUDO_MAX_DIAGNOSTIC_BYTES - len("token=abc")) + "token=abc"
    assert len(diagnostic.encode("utf-8")) == SUDO_MAX_DIAGNOSTIC_BYTES
    ledger = {
        "schema_version": 1,
        "request_id": "sudo-redact-diagnostic",
        "manifest_sha256": "a" * 64,
        "outcome": "runner_error",
        "entries": [
            {
                "id": "refresh",
                "status": "skipped",
                "exit_code": None,
                "duration_seconds": 0.0,
                "output_tail": "",
            }
        ],
        "diagnostic": diagnostic,
    }
    normalized = _settle_with_real_core(ledger, request_id="sudo-redact-diagnostic")
    assert isinstance(normalized["diagnostic"], str)
    assert len(normalized["diagnostic"].encode("utf-8")) <= SUDO_MAX_DIAGNOSTIC_BYTES
    assert "token=abc" not in str(normalized)
    assert diagnostic not in str(normalized)


def test_sudo_redacted_receipt_refit_is_stable_with_real_core() -> None:
    tail = "x" * (SUDO_MAX_OUTPUT_TAIL_BYTES - len("token=abc")) + "token=abc"
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-redact-refit")
    first = fit_sudo_receipt_for_settlement(
        ledger,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )
    second = fit_sudo_receipt_for_settlement(
        first,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )
    normalized = validate_sudo_receipt(
        second,
        manifest_sha256="a" * 64,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )
    assert "token=abc" not in str(normalized)
    assert tail not in str(normalized)


def test_sudo_oversize_tail_before_redaction_still_refused() -> None:
    tail = "z" * (SUDO_MAX_OUTPUT_TAIL_BYTES + 1)
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-over-limit")
    with pytest.raises(GateError) as excinfo:
        fit_sudo_receipt_for_settlement(
            ledger,
            selected_command_ids=("refresh",),
            core=DEFAULT_SUDO_CORE,
        )
    assert excinfo.value.code == "invalid_sudo_ledger"
