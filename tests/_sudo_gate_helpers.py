"""Shared helpers for sudo gate coverage."""

from __future__ import annotations

import shutil
from typing import Any


def _request() -> dict[str, Any]:
    executable = shutil.which("true")
    assert executable is not None
    return {
        "reason": "Need to refresh root-owned package metadata",
        "commands": [
            {
                "id": "refresh",
                "argv": [executable],
                "why": "Refresh package metadata",
            }
        ],
        "run_as": "root",
        "cwd": "/tmp",
        "env": {"LC_ALL": "C"},
        "timeout_seconds": 30,
        "stop_policy": "terminate",
        "output_policy": "bounded",
    }


def _multi_command_request() -> dict[str, Any]:
    executable = shutil.which("true")
    assert executable is not None
    request = _request()
    request["commands"] = [
        {"id": "alpha", "argv": [executable, "--alpha"], "why": "Run alpha"},
        {"id": "beta", "argv": [executable, "--beta"], "why": "Run beta"},
        {"id": "gamma", "argv": [executable, "--gamma"], "why": "Run gamma"},
    ]
    return request


def _runner_ledger(manifest: dict[str, Any], manifest_sha256: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "request_id": manifest["request_id"],
        "manifest_sha256": manifest_sha256,
        "outcome": "completed",
        "entries": [
            {
                "id": command["id"],
                "status": "ran",
                "exit_code": 0,
                "duration_seconds": 0.0,
                "output_tail": "",
            }
            for command in manifest["commands"]
        ],
        "diagnostic": None,
    }


def _auth_failed_ledger(
    manifest: dict[str, Any], manifest_sha256: str
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "request_id": manifest["request_id"],
        "manifest_sha256": manifest_sha256,
        "outcome": "auth_failed",
        "entries": [],
        "diagnostic": "authentication failed",
    }


def _runner_error_ledger(
    manifest: dict[str, Any], manifest_sha256: str
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "request_id": manifest["request_id"],
        "manifest_sha256": manifest_sha256,
        "outcome": "runner_error",
        "entries": [
            {
                "id": command["id"],
                "status": "skipped",
                "exit_code": None,
                "duration_seconds": 0.0,
                "output_tail": "",
            }
            for command in manifest["commands"]
        ],
        "diagnostic": "failed to start sudo command in cwd /missing",
    }


_INCIDENT_TAIL_SIZES: tuple[tuple[str, int], ...] = (
    ("nft-ruleset", 26_900),
    ("iptables-v4", 16_900),
    ("iptables-v6", 14_600),
    ("listeners", 6_500),
    ("verify-units", 375),
    ("daemon-reload", 0),
)


def _incident_request() -> dict[str, Any]:
    executable = shutil.which("true")
    assert executable is not None
    request = _request()
    request["reason"] = "Inspect host firewall and listener state"
    request["output_to_agent"] = "full"
    request["commands"] = [
        {
            "id": command_id,
            "argv": [executable, "--", command_id],
            "why": f"Collect {command_id}",
        }
        for command_id, _size in _INCIDENT_TAIL_SIZES
    ]
    return request


def _oversized_runner_ledger(
    manifest: dict[str, Any], manifest_sha256: str
) -> dict[str, Any]:
    sizes = dict(_INCIDENT_TAIL_SIZES)
    return {
        "schema_version": 1,
        "request_id": manifest["request_id"],
        "manifest_sha256": manifest_sha256,
        "outcome": "completed",
        "entries": [
            {
                "id": command["id"],
                "status": "ran",
                "exit_code": 0,
                "duration_seconds": 0.1,
                "output_tail": str(command["id"][:1]) * sizes[str(command["id"])],
            }
            for command in manifest["commands"]
        ],
        "diagnostic": None,
    }


def _runner_receipt(envelope: dict[str, Any]) -> dict[str, Any]:
    sudo_payload = envelope["payload"]["sudo"]
    manifest = sudo_payload["manifest"]
    return _runner_ledger(manifest, sudo_payload["manifest_sha256"])


# Public builder names for focused test modules; keep the existing private aliases
# available to callers that have not been split yet.
request = _request
incident_request = _incident_request
runner_ledger = _runner_ledger
oversized_runner_ledger = _oversized_runner_ledger

__all__ = [
    "incident_request",
    "oversized_runner_ledger",
    "request",
    "runner_ledger",
]
