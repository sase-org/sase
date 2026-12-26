"""Host verdicts and strand-recovery facts for one session's artifact records."""

from __future__ import annotations

from collections.abc import Sequence
import json
from pathlib import Path
import time
from typing import Any

from sase.agent._host_completion_types import (
    HostCompletion,
    Recovery,
    optional_str,
    unknown_completion,
)
from sase.core.agent_scan_wire_conversion import agent_scan_wire_to_json_dict
from sase.core.rust import require_rust_binding


def verdict_from_records(
    records: Sequence[Any], *, recovery_project: str | None = None
) -> HostCompletion:
    if not records:
        return unknown_completion()
    try:
        binding = require_rust_binding("host_completion_verdict")
        payload = binding(
            _rust_compatible_records(agent_scan_wire_to_json_dict(records))
        )
    except Exception:  # noqa: BLE001 - Rust/API skew or unreadable data is unknown.
        return unknown_completion()
    if not isinstance(payload, dict):
        return unknown_completion()
    verdict = payload.get("verdict")
    if verdict not in {
        "running",
        "needs_you",
        "settled",
        "finalizer_failed",
        "failed",
        "unknown",
    }:
        return unknown_completion()
    latest_turn = optional_str(payload.get("latest_turn"))
    recovery: Recovery | None = None
    if verdict in {"settled", "failed"} and recovery_project is not None:
        try:
            recovery = _recovery_for_latest_turn(
                records,
                latest_turn=latest_turn,
                project=recovery_project,
            )
        except Exception:  # noqa: BLE001 - recovery facts never alter the verdict.
            recovery = "unknown"
    return HostCompletion(
        verdict=verdict,
        outcome=optional_str(payload.get("outcome")),
        finalizer_status=optional_str(payload.get("finalizer_status")),
        commits=_string_tuple(payload.get("commits")),
        artifacts=_string_tuple(payload.get("artifacts")),
        host=optional_str(payload.get("host")),
        model=optional_str(payload.get("model")),
        launched_at=optional_str(payload.get("launched_at")),
        ended_at=(
            payload.get("ended_at")
            if isinstance(payload.get("ended_at"), int | float)
            and not isinstance(payload.get("ended_at"), bool)
            else None
        ),
        latest_turn=latest_turn,
        waiting=payload.get("waiting") is True,
        pending_gate_id=(
            optional_str(payload.get("pending_gate_id"))
            if verdict == "needs_you"
            else None
        ),
        pending_notification_id=(
            optional_str(payload.get("pending_notification_id"))
            if verdict == "needs_you"
            else None
        ),
        pending_gate_kind=(
            optional_str(payload.get("pending_gate_kind"))
            if verdict == "needs_you"
            else None
        ),
        recovery=recovery,
    )


def _recovery_for_latest_turn(
    records: Sequence[Any], *, latest_turn: str | None, project: str
) -> Recovery | None:
    if not latest_turn:
        return None
    turn_record = next(
        (
            record
            for record in records
            if getattr(getattr(record, "agent_meta", None), "name", None) == latest_turn
            or getattr(getattr(record, "agent_meta", None), "agent_session", None)
            == latest_turn
        ),
        None,
    )
    if turn_record is None:
        return None
    meta_path = Path(str(turn_record.artifact_dir)) / "agent_meta.json"
    meta_raw = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(meta_raw, dict):
        raise ValueError("latest turn metadata is not an object")
    bead_id = meta_raw.get("bead_id")
    if not isinstance(bead_id, str) or not bead_id.strip():
        return None

    from sase.agent.escalation_ledger import (
        eligibility_ledger_view,
        strand_rollout_cutoff,
    )
    from sase.agent.escalation_strand_facts import (
        concrete_strand_recovery_decision,
        strand_eligibility,
    )
    from sase.bead.stranded_facts import collect_stranded_work_input
    from sase.config import get_escalation_config
    from sase.core.stranded_work_facade import reduce_stranded_work

    now = time.time()
    report = reduce_stranded_work(
        collect_stranded_work_input(project, now=now, bead_ids=[bead_id.strip()])
    )
    verdict = next(
        (item for item in report.verdicts if item.bead_id == bead_id.strip()),
        None,
    )
    if verdict is None:
        return "none"
    cutoff = strand_rollout_cutoff(project)
    result, facts = strand_eligibility(
        project,
        verdict,
        now=now,
        rollout_cutoff=now if cutoff is None else cutoff,
        ledger=eligibility_ledger_view(),
    )
    if result is None or facts is None:
        return "unknown"
    recovery = result.get("recovery")
    if recovery not in {"pending", "active", "none", "unknown"}:
        return "unknown"
    if recovery == "pending":
        if not get_escalation_config().strand_chop_enabled:
            return "none"
        if concrete_strand_recovery_decision(facts) is None:
            return "none"
    return recovery


def _rust_compatible_records(payload: object) -> object:
    """Drop Python-only alias duplicates the Rust wire rejects.

    Python dual-writes ``patch_name``/``changespec_name`` and
    ``commit_patch_name``/``commit_changespec_name``; Rust models each pair
    as one field with an alias, so sending both keys is a serde
    duplicate-field error. Keep the canonical Rust field, carrying the alias
    value forward when only it is set.
    """

    if not isinstance(payload, list):
        return payload
    for record in payload:
        if not isinstance(record, dict):
            continue
        meta = record.get("agent_meta")
        if not isinstance(meta, dict):
            continue
        patch = meta.pop("patch_name", None)
        if not meta.get("changespec_name") and isinstance(patch, str) and patch:
            meta["changespec_name"] = patch
        commit_patch = meta.pop("commit_patch_name", None)
        if (
            not meta.get("commit_changespec_name")
            and isinstance(commit_patch, str)
            and commit_patch
        ):
            meta["commit_changespec_name"] = commit_patch
    return payload


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)
