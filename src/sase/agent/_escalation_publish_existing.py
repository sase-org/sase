"""Recover a withheld gate that was published but never recorded.

The runner can die after the gate reached the human and before the ledger
learned of it. A later pass cannot rebuild that exact request, so it has to
find the gate instead of creating it again.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.agent._escalation_publish_runner import runner_for_origin
from sase.gate_turn.models import GateTurnRecord
from sase.gate_turn.store import find_gate_turn_by_gate_id
from sase.turns.settlement import project_name_from_artifacts_dir


def adopt_existing_gate(
    gate_id: str,
    *,
    origin: str,
    claim: Mapping[str, Any],
    ctx: Any | None,
    state: Any | None,
) -> str | None:
    """Return the published gate's artifacts dir, or ``None`` to create it.

    ``None`` also covers a member whose bundle never finished: the normal
    creation path resumes that member under the same request id.
    """
    record = find_gate_turn_by_gate_id(project_name_from_artifacts_dir(origin), gate_id)
    if record is None or not _member_has_published_bundle(record):
        return None
    archived = claim.get("archived_plan_path")
    if record.kind != "question" and isinstance(archived, str) and archived:
        from sase.plan_gate_turn import restore_plan_gate_context

        runner = runner_for_origin(origin, ctx=ctx, state=state)
        restore_plan_gate_context(
            record.artifacts_dir,
            archived,
            session_id=gate_id,
            ctx=runner.ctx,
            state=runner.state,
        )
    from sase.axe.run_agent_exec_gate import link_republished_gate

    link_republished_gate(
        {
            "gate_id": gate_id,
            "member_artifacts_dir": record.artifacts_dir,
            "member_agent_name": record.member_agent_name,
        },
        origin_artifacts_dir=origin,
    )
    return record.artifacts_dir


def _member_has_published_bundle(record: GateTurnRecord) -> bool:
    """Return whether the gate finished, repairing a member that missed it."""
    if record.bundle_path:
        return True
    from sase.axe.run_agent_helpers_artifacts import update_meta_fields
    from sase.notification_gates.service import reconcile_gate_creation

    created = reconcile_gate_creation(record.kind, record.gate_id)
    if created is None:
        return False
    update_meta_fields(
        record.artifacts_dir,
        {
            "gate_bundle_path": str(created.bundle_path),
            "gate_notification_id": created.notification_id,
            "gate_request_fingerprint": created.hashes.get("request"),
        },
    )
    return True


__all__ = ["adopt_existing_gate"]
