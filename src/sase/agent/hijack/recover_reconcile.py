"""Crash repair for interrupted keep-work recovery.

Phase ``reconcile_wait``: reconcile abandoned ``resolving`` records from
durable launch evidence, repair partially written settlement, and expose
one idempotent entry point for mutating recovery calls and stale cleanup.

Rust owns the reconcile decision (:func:`hijack_recovery_reconcile`);
this module owns Python observation. Names alone never prove a successor:
launch identity, admission identity, workspace, lineage, and inheritance
acknowledgement must match the reservation before adoption. Observation
passes a 300s dispatch bound so a queued successor that never dispatches
returns to held instead of holding ``RECOVERING…`` forever.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.hijack import ledger
from sase.agent.hijack.core import hijack_recovery_reconcile
from sase.agent.hijack.recover_common import (
    RecoveryDeps,
    RecoveryRefusal,
    clean_string,
    fail_to_held,
    record_pid,
    record_workspace_num,
    reload_record,
)
from sase.agent.hijack.recover_settle import settle_recovery
from sase.agent.hijack._recover_reconcile_observation import (
    RECONCILE_MIN_AGE_SECONDS,
    ReconcileDeps,
    gather_reconcile_facts,
    successor_artifacts_dir,
)
from sase.agent.hijack._recover_reconcile_pending import (
    add_pending_repair,
    clear_pending_repair,
    read_pending_repairs,
)

LOG = logging.getLogger(__name__)


def reconcile_recovery(
    hijack_id_or_record: str | Mapping[str, Any],
    *,
    deps: ReconcileDeps | RecoveryDeps | None = None,
) -> dict[str, Any]:
    """Reconcile one ``resolving`` record from durable launch evidence.

    Returns the Rust decision plus the repair action taken
    (``none``, ``adopted``, ``returned_to_held``, ``pending_repair``).
    Retaining custody (``keep_resolving`` / ``retain_with_error``) performs
    no ledger mutation so two cleanup processes cannot duplicate a launch.
    """
    record = _load_target(hijack_id_or_record)
    if record is None:
        return {
            "outcome": "retain_with_error",
            "code": "record_not_found",
            "message": "No hijack record was found",
            "action_taken": "none",
        }
    if clean_string(record.get("state")) != "resolving":
        if clean_string(record.get("state")) == "resolved":
            repaired = repair_settled_projection(record)
            return {
                "outcome": "adopt",
                "code": "already_resolved",
                "message": "Record is already resolved",
                "action_taken": "pending_repair" if repaired else "none",
                "record": record,
            }
        return {
            "outcome": "retain_with_error",
            "code": "not_resolving",
            "message": "Reconciliation only applies to resolving records",
            "action_taken": "none",
            "record": record,
        }
    facts = gather_reconcile_facts(record, deps=deps)
    try:
        decision = hijack_recovery_reconcile(dict(record), dict(facts))
    except Exception as exc:
        LOG.warning("reconcile decision failed: %s", exc)
        return {
            "outcome": "retain_with_error",
            "code": "decision_failed",
            "message": str(exc),
            "action_taken": "none",
            "record": record,
        }
    outcome = str(decision.get("outcome") or "")
    if outcome == "adopt":
        return _adopt_proven_successor(record, decision, deps=deps)
    if outcome == "return_to_held":
        return _return_to_held(record, decision, deps=deps)
    return {
        "outcome": outcome,
        "code": decision.get("code"),
        "message": decision.get("message"),
        "action_taken": "none",
        "record": reload_record(str(record.get("hijack_id") or ""), record),
    }


def repair_settled_projection(record_or_id: str | Mapping[str, Any]) -> bool:
    """Repair ``done.json`` when the ledger already resolved.

    Uses authoritative single-id lookup (active then ``settled/``), never
    a ``settled/`` directory scan. Returns True when a repair write ran.
    """
    record = _load_target(record_or_id)
    if record is None or clean_string(record.get("state")) != "resolved":
        return False
    successor = clean_string(record.get("reserved_successor_name"))
    if not successor:
        recovery = record.get("recovery")
        if isinstance(recovery, Mapping):
            successor = clean_string(recovery.get("successor"))
    if not successor:
        return False
    action = clean_string(record.get("resolution_action")) or "continue"
    try:
        settle_recovery(
            dict(record),
            action=action,
            successor_name=successor,
            successor_pid=record_pid(record.get("successor_pid")),
            successor_process_identity_token=clean_string(
                record.get("successor_process_identity_token")
            ),
            successor_artifacts_dir=clean_string(record.get("successor_artifacts_dir")),
            inheritance_acknowledged=bool(record.get("inheritance_acknowledged", True)),
            launch_identity=clean_string(record.get("launch_identity")),
            admission_request_id=clean_string(record.get("admission_request_id")),
            admission_identity=clean_string(record.get("admission_identity")),
        )
    except Exception as exc:
        LOG.warning("settled projection repair failed: %s", exc)
        return False
    clear_pending_repair(clean_string(record.get("hijack_id")) or "")
    return True


def repair_pending_settlements(limit: int = 20) -> int:
    """Repair at most *limit* pending settled projections by id lookup."""
    pending = read_pending_repairs()[: max(0, limit)]
    repaired = 0
    for hijack_id in pending:
        try:
            if repair_settled_projection(hijack_id):
                repaired += 1
            else:
                current = ledger.load_record(hijack_id)
                if current is None or clean_string(current.get("state")) not in {
                    "resolving",
                    "resolved",
                }:
                    clear_pending_repair(hijack_id)
        except Exception:
            continue
    return repaired


def _adopt_proven_successor(
    record: Mapping[str, Any],
    decision: Mapping[str, Any],
    *,
    deps: ReconcileDeps | RecoveryDeps | None = None,
) -> dict[str, Any]:
    hijack_id = clean_string(record.get("hijack_id")) or ""
    successor = clean_string(decision.get("successor_name")) or clean_string(
        record.get("reserved_successor_name")
    )
    if not successor:
        return {
            "outcome": str(decision.get("outcome") or ""),
            "code": "missing_successor",
            "message": "Adopt decision carries no successor name",
            "action_taken": "none",
            "record": dict(record),
        }
    action = clean_string(record.get("resolution_action")) or "continue"
    try:
        artifacts = successor_artifacts_dir(record, deps=deps)
    except RecoveryRefusal as exc:
        return {
            "outcome": "retain_with_error",
            "code": exc.code,
            "message": exc.message,
            "action_taken": "none",
            "record": reload_record(hijack_id, record),
        }
    add_pending_repair(hijack_id)
    successor_pid = record_pid(record.get("successor_pid"))
    successor_token = clean_string(record.get("successor_process_identity_token"))
    if successor_pid is None or not successor_token:
        try:
            from sase.history.chat_fork.common import load_json_object
            from pathlib import Path as _Path

            if artifacts:
                meta = load_json_object(_Path(artifacts) / "agent_meta.json")
                if isinstance(meta, Mapping) and meta:
                    observed_pid = record_pid(meta.get("pid"))
                    observed_token = clean_string(meta.get("process_identity"))
                    if successor_pid is None and observed_pid is not None:
                        successor_pid = observed_pid
                    if not successor_token and observed_token:
                        successor_token = observed_token
        except Exception:
            pass
    try:
        settled = settle_recovery(
            dict(record),
            action=action,
            successor_name=successor,
            successor_pid=successor_pid,
            successor_process_identity_token=successor_token,
            successor_artifacts_dir=artifacts,
            inheritance_acknowledged=True,
            launch_identity=clean_string(record.get("launch_identity"))
            or clean_string(decision.get("launch_identity")),
            admission_request_id=clean_string(record.get("admission_request_id")),
            admission_identity=clean_string(record.get("admission_identity")),
        )
    except Exception as exc:
        LOG.warning("reconcile adopt failed for %s: %s", hijack_id, exc)
        return {
            "outcome": str(decision.get("outcome") or ""),
            "code": decision.get("code"),
            "message": f"Adopted successor could not settle: {exc}",
            "action_taken": "pending_repair",
            "record": reload_record(hijack_id, record),
        }
    clear_pending_repair(hijack_id)
    return {
        "outcome": str(decision.get("outcome") or ""),
        "code": decision.get("code"),
        "message": decision.get("message"),
        "action_taken": "adopted",
        "record": settled,
    }


def _return_to_held(
    record: Mapping[str, Any],
    decision: Mapping[str, Any],
    *,
    deps: ReconcileDeps | RecoveryDeps | None = None,
) -> dict[str, Any]:
    hijack_id = clean_string(record.get("hijack_id")) or ""
    message = clean_string(decision.get("message")) or "No successor owns the work"
    if clean_string(decision.get("code")) == "successor_vacated":
        restored, restore_message = _restore_vacated_workspace_custody(
            record, deps=deps
        )
        if not restored:
            return {
                "outcome": "retain_with_error",
                "code": "custody_unrestored",
                "message": restore_message,
                "action_taken": "none",
                "record": reload_record(hijack_id, record),
            }
    fail_to_held(dict(record), message)
    reloaded = reload_record(hijack_id, record)
    if clean_string(reloaded.get("state")) != "held":
        return {
            "outcome": "retain_with_error",
            "code": "held_cas_lost",
            "message": (
                "Return to held lost its CAS; the record is still "
                f"{clean_string(reloaded.get('state')) or 'resolving'}"
            ),
            "action_taken": "none",
            "record": reloaded,
        }
    if clean_string(decision.get("code")) == "successor_vacated":
        request_id = clean_string(record.get("admission_request_id"))
        if request_id:
            try:
                from sase.agent.hijack.recovery_admission import (
                    remove_prepared_recovery_descriptor,
                )

                remove_prepared_recovery_descriptor(request_id)
            except Exception:
                LOG.warning(
                    "could not clear prepared recovery descriptor for %s",
                    hijack_id,
                    exc_info=True,
                )
    return {
        "outcome": str(decision.get("outcome") or ""),
        "code": decision.get("code"),
        "message": decision.get("message"),
        "action_taken": "returned_to_held",
        "record": reloaded,
    }


def _restore_vacated_workspace_custody(
    record: Mapping[str, Any],
    *,
    deps: ReconcileDeps | RecoveryDeps | None,
) -> tuple[bool, str]:
    """Re-pin the predecessor's workspace before a vacated record is held."""
    project_file = clean_string(record.get("project_file"))
    workspace_num = record_workspace_num(record)
    workspace_dir = clean_string(record.get("workspace_dir"))
    expected_owner = record_pid(
        record.get("expected_claim_owner_pid")
        if record.get("expected_claim_owner_pid") is not None
        else record.get("pid")
    )
    if not project_file or workspace_num is None or not workspace_dir:
        return False, "the held project/workspace identity is incomplete"
    if expected_owner is None:
        return False, "the held workspace owner was not recorded"

    artifacts_dir = clean_string(record.get("artifacts_dir"))
    if artifacts_dir:
        artifacts_path = Path(artifacts_dir)
        done = _read_json_mapping(artifacts_path / "done.json")
        meta = _read_json_mapping(artifacts_path / "agent_meta.json")
        timestamp = artifacts_path.name
    else:
        done = {}
        meta = {}
        timestamp = ""
    workflow = (
        clean_string(done.get("workflow_name"))
        or clean_string(done.get("workflow"))
        or clean_string(meta.get("workflow_name"))
        or clean_string(meta.get("workflow"))
        or "run"
    )
    cl_name = (
        clean_string(done.get("cl_name"))
        or clean_string(done.get("patch_name"))
        or clean_string(meta.get("cl_name"))
        or clean_string(meta.get("patch_name"))
        or clean_string(record.get("agent_name"))
        or ""
    )

    successor_pid = record_pid(record.get("successor_pid"))
    try:
        successor_dir = successor_artifacts_dir(record, deps=deps)
    except RecoveryRefusal as exc:
        return False, exc.message
    if successor_pid is None and successor_dir:
        successor_meta = _read_json_mapping(Path(successor_dir) / "agent_meta.json")
        successor_pid = record_pid(successor_meta.get("pid"))

    try:
        from sase.agent.hijack._recover_confirm_rollback import (
            restore_held_workspace_claim,
        )

        return restore_held_workspace_claim(
            project_file=project_file,
            workspace_num=workspace_num,
            workspace_dir=workspace_dir,
            expected_owner_pid=expected_owner,
            successor_pid=successor_pid,
            workflow=workflow,
            cl_name=cl_name,
            artifacts_timestamp=timestamp,
        )
    except Exception as exc:  # noqa: BLE001 - failed repair retains custody
        return False, f"could not restore the held workspace claim: {exc}"


def _read_json_mapping(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dict(payload) if isinstance(payload, Mapping) else {}


def _load_target(
    hijack_id_or_record: str | Mapping[str, Any],
) -> dict[str, Any] | None:
    if isinstance(hijack_id_or_record, Mapping):
        candidate = dict(hijack_id_or_record)
        if clean_string(candidate.get("hijack_id")):
            fresh = ledger.load_record(str(candidate["hijack_id"]))
            if isinstance(fresh, Mapping) and fresh:
                return dict(fresh)
            return candidate
        return candidate
    current = ledger.load_record(hijack_id_or_record)
    return dict(current) if isinstance(current, Mapping) else None


__all__ = [
    "RECONCILE_MIN_AGE_SECONDS",
    "ReconcileDeps",
    "gather_reconcile_facts",
    "reconcile_recovery",
    "repair_pending_settlements",
    "repair_settled_projection",
]
