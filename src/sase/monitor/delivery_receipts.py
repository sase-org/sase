"""Spawn-time launch receipts for ordinary continuation receivers.

Settlement spawns the follow-up receiver and then marks the delivery's
workspace. Name resolution cannot find the receiver until its runner boots
and its artifact is indexed under the reserved name, so a receiver that is
still booting (or queued for a runner slot) would otherwise look dead to the
terminal-delivery reconciliation that every ``list_monitors()`` caller runs.

The spawner already knows the receiver's real pid. This module records that
pid and its process identity beside the delivery record *before* the spawn
is marked, so receiver proofs can prove liveness from the spawn itself. A
receipt whose process is gone (or whose pid was recycled) proves nothing,
and the Rust verdict still fences that branch.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
from typing import Any, TypeGuard

from sase.ace.hooks.processes import is_process_running
from sase.core.agent_artifact_paths import (
    ACE_RUN_WORKFLOW_DIR,
    parse_agent_artifact_path,
)
from sase.core.process_identity import identity_boot_id
from sase.finalizers.declaration_store import write_json_atomic

from .delivery import (
    DELIVERY_DIRNAME,
    delivery_record_filename,
    delivery_store_lock,
    update_delivery_workspace,
)
from .identity import process_identity, supervisor_is_alive

log = logging.getLogger(__name__)

RECEIVER_RECEIPT_DIRNAME = "receivers"
RECEIVER_RECEIPT_SCHEMA_VERSION = 1


def _receiver_launch_path(artifacts_dir: str | Path, key: Mapping[str, Any]) -> Path:
    """Return the receipt path for delivery *key* under *artifacts_dir*."""

    return (
        Path(artifacts_dir)
        / "continuation"
        / DELIVERY_DIRNAME
        / RECEIVER_RECEIPT_DIRNAME
        / delivery_record_filename(key)
    )


def _record_receiver_launch(
    artifacts_dir: str | Path,
    key: Mapping[str, Any],
    *,
    identity: str,
    pid: object,
    receiver_artifacts_dir: str | None,
) -> dict[str, Any] | None:
    """Persist the spawned receiver's launch receipt for delivery *key*.

    Records nothing and returns ``None`` when *pid* is not a positive int or
    *identity* is empty: such a receipt could never prove liveness.
    """

    if not _valid_pid(pid) or not identity:
        return None
    receipt: dict[str, Any] = {
        "schema_version": RECEIVER_RECEIPT_SCHEMA_VERSION,
        "key": {
            "monitor_id": str(key["monitor_id"]),
            "result_id": str(key["result_id"]),
            "branch": str(key["branch"]),
        },
        "identity": identity,
        "pid": pid,
        "process_identity": process_identity(pid),
        "receiver_artifacts_dir": receiver_artifacts_dir or None,
        "recorded_at": _now_iso(),
    }
    path = _receiver_launch_path(artifacts_dir, key)
    with delivery_store_lock(artifacts_dir):
        write_json_atomic(path, receipt)
    return receipt


def load_receiver_launch(
    artifacts_dir: str | Path,
    key: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return the receipt for delivery *key*, or ``None`` if missing/unreadable.

    Never raises: proof collection must keep working on a damaged receipt.
    """

    try:
        path = _receiver_launch_path(artifacts_dir, key)
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (KeyError, OSError, TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def receiver_launch_alive(
    receipt: Mapping[str, Any] | None,
    identity: str | None,
) -> bool:
    """Return whether *receipt* proves a live receiver process for *identity*.

    True only when the receipt names *identity* and its recorded pid is alive
    with the recorded process identity. A recycled pid fails the identity
    comparison and counts as dead.

    Default callers keep :func:`supervisor_is_alive` semantics: a bare PID is
    accepted when either identity token is unavailable. Wait, stranded-work,
    and escalation consumers use :func:`receiver_launch_strictly_alive`.
    """

    if not receipt or not identity:
        return False
    if receipt.get("identity") != identity:
        return False
    pid = receipt.get("pid")
    if not _valid_pid(pid):
        return False
    recorded = receipt.get("process_identity")
    recorded_identity = recorded if isinstance(recorded, str) and recorded else None
    return supervisor_is_alive(pid, recorded_identity)


def receiver_launch_strictly_alive(
    receipt: Mapping[str, Any] | None,
    identity: str | None,
) -> bool:
    """Return whether *receipt* proves a live, same-boot receiver for *identity*.

    Requires a valid positive non-bool PID, a live non-zombie process, and a
    verifiable recorded token whose boot ID is present and whose full token
    equals the current :func:`process_identity` for that PID. Missing,
    unreadable, recycled, or foreign identities and probe errors (including
    ``OverflowError`` from an oversized PID) are no live proof.
    """

    try:
        if not receipt or not identity:
            return False
        if receipt.get("identity") != identity:
            return False
        pid = receipt.get("pid")
        if not _valid_pid(pid):
            return False
        recorded = receipt.get("process_identity")
        if identity_boot_id(recorded) is None:
            return False
        if not is_process_running(pid):
            return False
        current = process_identity(pid)
        if not current:
            return False
        return current == recorded
    except (OverflowError, OSError, TypeError, ValueError):
        return False


def _load_receiver_launches(artifacts_dir: str | Path) -> list[dict[str, Any]]:
    """Return trusted receiver launch receipts under *artifacts_dir*.

    Never raises: a missing directory, unreadable files, corrupt JSON, and
    non-dict payloads are skipped. Scanned files must match the current
    schema and :func:`delivery_record_filename` before they are trusted.
    """

    try:
        directory = (
            Path(artifacts_dir)
            / "continuation"
            / DELIVERY_DIRNAME
            / RECEIVER_RECEIPT_DIRNAME
        )
        paths = sorted(directory.glob("*.json"))
    except (OSError, TypeError, ValueError):
        return []
    receipts: list[dict[str, Any]] = []
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if not _scanned_receipt_is_trusted(payload, path.name):
            continue
        receipts.append(payload)
    return receipts


def receiver_launches_for_identity(
    artifacts_dir: str | Path,
    identity: str | None,
) -> list[dict[str, Any]]:
    """Return trusted receipts under *artifacts_dir* whose identity matches."""

    if not identity:
        return []
    return [
        receipt
        for receipt in _load_receiver_launches(artifacts_dir)
        if receipt.get("identity") == identity
    ]


def live_receiver_launch_for_identity(
    artifacts_dir: str | Path,
    identity: str | None,
) -> dict[str, Any] | None:
    """Return the first matching receipt with verified process liveness."""

    for receipt in receiver_launches_for_identity(artifacts_dir, identity):
        if receiver_launch_strictly_alive(receipt, identity):
            return receipt
    return None


def validated_receiver_artifacts_dir(
    receipt: Mapping[str, Any],
    monitor_artifacts_dir: str | Path,
) -> Path | None:
    """Return the receipt's receiver path when it is a newer local ace-run.

    Requires a nonempty absolute ``receiver_artifacts_dir`` for a different,
    newer run under the monitor's own project and ``ace-run`` tree. Flat and
    day-sharded layouts are accepted. Invalid paths, escapes, and unparsable
    records return ``None`` without raising. A missing receiver path is not
    an error: callers may still use verified live process evidence.
    """

    raw = receipt.get("receiver_artifacts_dir")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        receiver = Path(raw)
        monitor = Path(monitor_artifacts_dir)
        if not receiver.is_absolute():
            return None
        resolved = receiver.resolve(strict=False)
        monitor_resolved = monitor.resolve(strict=False)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    if resolved == monitor_resolved:
        return None
    projects_root = _projects_root_from_artifact(monitor_resolved)
    monitor_info = _parse_artifact(monitor_resolved, projects_root)
    receiver_info = _parse_artifact(resolved, projects_root)
    if monitor_info is None or receiver_info is None:
        return None
    if receiver_info.project_name != monitor_info.project_name:
        return None
    if receiver_info.workflow_dir_name != ACE_RUN_WORKFLOW_DIR:
        return None
    if receiver_info.timestamp <= monitor_info.timestamp:
        return None
    try:
        parsed_dir = Path(receiver_info.artifact_dir).resolve(strict=False)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    if parsed_dir != resolved:
        return None
    return resolved


def mark_receiver_spawned(
    artifacts_dir: str | Path,
    key: Mapping[str, Any],
    *,
    identity: str,
    pid: object,
    receiver_artifacts_dir: str | None,
    workspace_identity: str | None,
) -> None:
    """Record the spawned receiver's launch receipt, then its workspace.

    The receipt lands first so that from the instant any receiver proof can
    show ``spawn_recorded`` (the delivery's ``workspace_identity``), the
    receipt that proves the receiver's process is already on disk. A receipt
    write failure is best effort: it must not turn a successful spawn into a
    failed launch.
    """

    try:
        _record_receiver_launch(
            artifacts_dir,
            key,
            identity=identity,
            pid=pid,
            receiver_artifacts_dir=receiver_artifacts_dir,
        )
    except Exception:  # noqa: BLE001 - the receipt is best-effort evidence
        log.warning(
            "failed to record receiver launch receipt for %s", identity, exc_info=True
        )
    update_delivery_workspace(
        artifacts_dir,
        key,
        workspace_identity=workspace_identity,
    )


def _valid_pid(pid: object) -> TypeGuard[int]:
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


def _scanned_receipt_is_trusted(payload: Mapping[str, Any], filename: str) -> bool:
    if payload.get("schema_version") != RECEIVER_RECEIPT_SCHEMA_VERSION:
        return False
    key = payload.get("key")
    if not isinstance(key, Mapping):
        return False
    try:
        expected = delivery_record_filename(key)
    except (KeyError, TypeError, ValueError):
        return False
    return filename == expected


def _projects_root_from_artifact(artifact_dir: Path) -> Path | None:
    parts = artifact_dir.parts
    for index, part in enumerate(parts):
        if part != "artifacts":
            continue
        if index < 1 or index + 1 >= len(parts):
            continue
        if parts[index + 1] != ACE_RUN_WORKFLOW_DIR:
            continue
        root_parts = parts[: index - 1]
        if not root_parts:
            return None
        return Path(*root_parts)
    return None


def _parse_artifact(
    artifact_dir: Path,
    projects_root: Path | None,
) -> Any | None:
    try:
        return parse_agent_artifact_path(artifact_dir, projects_root=projects_root)
    except Exception:  # noqa: BLE001 - path validation never raises
        return None


def _now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


__all__ = [
    "RECEIVER_RECEIPT_DIRNAME",
    "RECEIVER_RECEIPT_SCHEMA_VERSION",
    "live_receiver_launch_for_identity",
    "load_receiver_launch",
    "mark_receiver_spawned",
    "receiver_launch_alive",
    "receiver_launch_strictly_alive",
    "receiver_launches_for_identity",
    "validated_receiver_artifacts_dir",
]
