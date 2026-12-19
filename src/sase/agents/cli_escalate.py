"""``sase agent escalate`` — voluntarily escalate this turn to the top rung.

Synchronous: exit 0 means one escalation pipe was staged for host
completion, 2 means refused at or above the top rung (or a usage error)
with nothing changed, and 1 means the escalation is unavailable or an
error occurred. ``-j`` emits one stable JSON envelope.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ESCALATE_JSON_SCHEMA_VERSION = 1


def _fail(message: str, *, as_json: bool, outcome: str, exit_code: int) -> int:
    """Print a non-staged outcome and return its exit code."""
    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": ESCALATE_JSON_SCHEMA_VERSION,
                    "ok": False,
                    "staged": False,
                    "outcome": outcome,
                    "message": message,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(message, file=sys.stderr)
    return exit_code


def _validate_questions_payload(raw: object) -> list[dict[str, Any]]:
    """Validate escalated questions without importing the private stage helper."""
    from sase.core.question_copy_facade import normalize_questions_copy

    if not isinstance(raw, list) or len(raw) == 0:
        raise ValueError("questions must be a non-empty list")
    for i, q in enumerate(raw):
        if not isinstance(q, dict):
            raise ValueError(f"question[{i}] must be an object")
        if "question" not in q or not isinstance(q["question"], str):
            raise ValueError(f"question[{i}] must have a 'question' string field")
        if "options" in q:
            if not isinstance(q["options"], list):
                raise ValueError(f"question[{i}].options must be a list")
            for j, opt in enumerate(q["options"]):
                if not isinstance(opt, dict):
                    raise ValueError(f"question[{i}].options[{j}] must be an object")
                if "label" not in opt or not isinstance(opt["label"], str):
                    raise ValueError(
                        f"question[{i}].options[{j}] must have a 'label' string"
                    )
        if "multiSelect" in q and not isinstance(q["multiSelect"], bool):
            raise ValueError(f"question[{i}].multiSelect must be a boolean")
    return normalize_questions_copy(raw)


def _read_meta_associations(artifacts_dir: str) -> dict[str, str]:
    """Read durable bead-work associations without importing private handlers."""
    try:
        raw_meta = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    if not isinstance(raw_meta, dict):
        return {}
    associations: dict[str, str] = {}
    for key in ("phase_bead_id", "epic_bead_id", "epic_plan_ref", "bead_id"):
        value = raw_meta.get(key)
        if isinstance(value, str) and value.strip():
            associations[key] = value.strip()
    return associations


def _bead_association(artifacts_dir: str) -> dict[str, str]:
    """Env-then-durable bead association for a carried voluntary plan draft."""
    from sase.bead.work import (
        SASE_BEAD_ID_ENV,
        SASE_EPIC_BEAD_ID_ENV,
        SASE_EPIC_PLAN_REF_ENV,
        SASE_PHASE_BEAD_ID_ENV,
    )

    meta_associations = _read_meta_associations(artifacts_dir)
    phase_bead = os.environ.get(SASE_PHASE_BEAD_ID_ENV, "").strip() or (
        meta_associations.get("phase_bead_id", "")
    )
    epic_bead = os.environ.get(SASE_EPIC_BEAD_ID_ENV, "").strip() or (
        meta_associations.get("epic_bead_id", "")
    )
    parent_plan = os.environ.get(SASE_EPIC_PLAN_REF_ENV, "").strip() or (
        meta_associations.get("epic_plan_ref", "")
    )
    agent_bead = os.environ.get(SASE_BEAD_ID_ENV, "").strip() or (
        meta_associations.get("bead_id", "")
    )
    return {
        key: value
        for key, value in {
            "phase_bead": phase_bead,
            "epic_bead": epic_bead,
            "parent_plan": parent_plan,
            "agent_bead": agent_bead,
        }.items()
        if value
    }


def _plan_draft_payload(plan_file: str, artifacts_dir: str) -> dict[str, Any]:
    """Read a plan file and build the carried voluntary draft payload."""
    from sase.sdd.plan_tiers import PLAN_TIERS, read_plan_tier

    plan_path = Path(plan_file).expanduser()
    if not plan_path.is_absolute():
        plan_path = (Path.cwd() / plan_path).resolve()
    else:
        plan_path = plan_path.resolve()
    if not plan_path.is_file():
        raise FileNotFoundError(f"plan file not found: {plan_file}")
    try:
        plan_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise OSError(f"cannot read plan file: {exc}") from exc
    try:
        authored_tier = read_plan_tier(plan_path)
    except Exception:
        authored_tier = None
    tier = authored_tier if authored_tier in PLAN_TIERS else "tale"
    return {
        "draft_path": str(plan_path),
        "tier": tier,
        "bead_association": _bead_association(artifacts_dir),
    }


def _success_envelope(
    *,
    record: Mapping[str, Any],
    message: str,
    reason: str,
) -> dict[str, Any]:
    """Build the stable JSON envelope for a staged voluntary escalation."""
    payload = record.get("payload")
    escalation: Mapping[str, Any] = {}
    if isinstance(payload, Mapping):
        nested = payload.get("escalation")
        if isinstance(nested, Mapping):
            escalation = nested
    envelope: dict[str, Any] = {
        "schema_version": ESCALATE_JSON_SCHEMA_VERSION,
        "ok": True,
        "staged": True,
        "outcome": "escalate",
        "message": message,
        "reason": reason,
        "to_rung": escalation.get("to_rung"),
        "concrete": escalation.get("concrete"),
        "provider_switched": bool(escalation.get("provider_switched")),
        "incident_id": escalation.get("incident_id"),
    }
    return envelope


def handle_agents_escalate(args: argparse.Namespace) -> int:
    """Stage a voluntary escalation pipe, refuse at the top, or fail."""
    reason = getattr(args, "reason", None)
    questions_raw = getattr(args, "questions", None)
    plan_file = getattr(args, "plan", None)
    as_json = bool(getattr(args, "json", False))

    if isinstance(reason, str) and not reason.strip():
        return _fail(
            "Error: a non-empty --reason is required",
            as_json=as_json,
            outcome="error",
            exit_code=1,
        )
    if questions_raw and plan_file:
        message = (
            "sase agent escalate: -q/--questions and -p/--plan are mutually exclusive"
        )
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": ESCALATE_JSON_SCHEMA_VERSION,
                        "ok": False,
                        "staged": False,
                        "outcome": "error",
                        "message": message,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print(message, file=sys.stderr)
        return 2

    from sase.agent.pending_handoff_write import (
        PendingHandoffError,
        handoff_guard,
    )

    try:
        artifacts_dir = handoff_guard(command="sase agent escalate")
    except PendingHandoffError as exc:
        return _fail(f"Error: {exc}", as_json=as_json, outcome="error", exit_code=1)

    from sase.agent.staged_handoff import (
        StagedHandoffError,
        acquire_staging_reservation,
        release_staging_reservation,
    )

    try:
        reservation_id = acquire_staging_reservation(
            artifacts_dir=artifacts_dir,
            command="sase agent escalate",
        )
    except StagedHandoffError as exc:
        return _fail(f"Error: {exc}", as_json=as_json, outcome="error", exit_code=1)

    try:
        return _handle_after_guard(
            artifacts_dir,
            reservation_id,
            reason=reason if isinstance(reason, str) else "",
            questions_raw=questions_raw,
            plan_file=plan_file,
            as_json=as_json,
        )
    finally:
        if reservation_id is not None:
            release_staging_reservation(
                reservation_id,
                artifacts_dir=artifacts_dir,
            )


def _handle_after_guard(
    artifacts_dir: str,
    reservation_id: str | None,
    *,
    reason: str,
    questions_raw: str | None,
    plan_file: str | None,
    as_json: bool,
) -> int:
    """Validate payloads, stage the voluntary pipe, and report the outcome."""
    from sase.agent.escalation_voluntary import (
        VoluntaryStagedDecision,
        stage_voluntary_handoff,
    )
    from sase.agent.staged_handoff import StagedHandoffError, write_staged_handoff

    questions: list[dict[str, Any]] | None = None
    if questions_raw:
        try:
            parsed = json.loads(questions_raw)
        except json.JSONDecodeError as exc:
            return _fail(
                f"Error: Invalid JSON: {exc}",
                as_json=as_json,
                outcome="error",
                exit_code=1,
            )
        try:
            questions = _validate_questions_payload(parsed)
        except ValueError as exc:
            return _fail(
                f"Error: Invalid questions schema: {exc}",
                as_json=as_json,
                outcome="error",
                exit_code=1,
            )

    plan_draft: dict[str, Any] | None = None
    if plan_file:
        try:
            plan_draft = _plan_draft_payload(plan_file, artifacts_dir)
        except FileNotFoundError as exc:
            return _fail(
                f"Error: {exc}",
                as_json=as_json,
                outcome="error",
                exit_code=1,
            )
        except OSError as exc:
            return _fail(
                f"Error: {exc}",
                as_json=as_json,
                outcome="error",
                exit_code=1,
            )

    decision: VoluntaryStagedDecision = stage_voluntary_handoff(
        artifacts_dir=artifacts_dir,
        reason=reason,
        questions=questions,
        plan_draft=plan_draft,
    )
    if decision.outcome == "escalate" and decision.record is not None:
        try:
            write_staged_handoff(
                decision.record,
                artifacts_dir=artifacts_dir,
                command="sase agent escalate",
                reservation_id=reservation_id,
            )
        except StagedHandoffError as exc:
            return _fail(f"Error: {exc}", as_json=as_json, outcome="error", exit_code=1)
        if as_json:
            print(
                json.dumps(
                    _success_envelope(
                        record=decision.record,
                        message=decision.message,
                        reason=reason.strip(),
                    ),
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print(decision.message)
        return 0
    if decision.outcome == "refuse":
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": ESCALATE_JSON_SCHEMA_VERSION,
                        "ok": False,
                        "staged": False,
                        "outcome": "refuse",
                        "message": decision.message,
                        "reason": decision.reason,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print(decision.message, file=sys.stderr)
        return 2
    return _fail(
        f"Error: {decision.message}"
        if not decision.message.startswith("Error")
        else decision.message,
        as_json=as_json,
        outcome="fail_open" if decision.outcome == "fail_open" else "error",
        exit_code=1,
    )
