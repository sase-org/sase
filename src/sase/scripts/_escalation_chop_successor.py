"""Chain-head discovery and liveness for the escalation chop.

A launched incident is judged by its *chain head*: the newest agent-session
member that carries the incident's ``escalation_lineage``. Liveness comes from
the same per-member facts the stranded-work reducer uses, so a pending gate or
a running monitor, which has no agent process, is never mistaken for a lost
successor.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any, Literal

from sase.agent.escalation_lineage import read_escalation_lineage
from sase.agent.names import NamedAgent

FollowupDisposition = Literal["none", "pending", "failed"]

_OPEN_LIFECYCLES = frozenset({"waiting", "queued", "asking"})
_ACTIVE_TURN_STATES = frozenset({"running", "pending", "settling"})
_TURN_MEMBER_KINDS = frozenset({"gate", "monitor"})
# A recorded outcome that left no follow-up agent behind. ``suppressed``,
# ``hijacked``, and ``host-completed`` are deliberate ends, not failures.
_FAILED_FOLLOWUP_OUTCOMES = frozenset(
    {"error", "errored", "failed", "lost", "not-launchable", "stopped"}
)


def _read_json_mapping(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def read_chain_member_facts(artifacts_dir: str) -> dict[str, Any] | None:
    """Return the stranded-work member facts for one artifacts dir.

    ``None`` means the facts could not be read. That is never evidence that a
    successor is gone, so callers must defer.
    """
    if not artifacts_dir:
        return None
    try:
        from sase.bead._stranded_facts_members import member_facts
        from sase.core.agent_scan_facade import scan_agent_artifact_dirs
        from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
        from sase.core.paths import sase_projects_dir

        scan = scan_agent_artifact_dirs(
            sase_projects_dir(),
            [artifacts_dir],
            AgentArtifactScanOptionsWire(
                include_prompt_step_markers=False,
                include_raw_prompt_snippets=False,
            ),
        )
        if not scan.records:
            return None
        return member_facts(scan.records[0])
    except Exception:  # noqa: BLE001 - unreadable facts defer the incident.
        return None


def chain_member_is_live(facts: Mapping[str, Any]) -> bool:
    """Return whether a chain member still owns the escalated work."""
    if facts.get("recovery_in_flight"):
        return True
    lifecycle = str(facts.get("lifecycle") or "")
    if facts.get("process_live") or lifecycle in _OPEN_LIFECYCLES:
        return True
    if facts.get("remote") and lifecycle not in {"done", "failed", "stopped"}:
        return True
    if _live_monitor_followup_receiver(facts):
        return True
    return (
        _is_turn_member(facts)
        and str(facts.get("turn_state") or "").strip().lower() in _ACTIVE_TURN_STATES
    )


def chain_followup_disposition(
    artifacts_dir: str, facts: Mapping[str, Any]
) -> FollowupDisposition:
    """Classify what a settled gate or monitor head still owes its chain.

    ``none`` means no further member is expected from this head.
    """
    if not _is_turn_member(facts):
        return "none"
    outcome = str(facts.get("followup_outcome") or "").strip().lower().replace("_", "-")
    if not outcome:
        return "pending" if facts.get("followup_pending") else "none"
    if outcome not in _FAILED_FOLLOWUP_OUTCOMES:
        return "none"
    return "pending" if _followup_attempt_is_live(artifacts_dir) else "failed"


def _is_turn_member(facts: Mapping[str, Any]) -> bool:
    return facts.get("turn_kind") in _TURN_MEMBER_KINDS


def _live_monitor_followup_receiver(facts: Mapping[str, Any]) -> bool:
    if facts.get("turn_kind") != "monitor" or facts.get("remote"):
        return False
    from sase.core.wait_dependency_resolution._types import (
        SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES,
    )

    outcome = str(facts.get("followup_outcome") or "").strip()
    if outcome not in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES:
        return False
    followup_agent = facts.get("followup_agent")
    artifact_dir = facts.get("artifact_dir")
    if not isinstance(followup_agent, str) or not followup_agent:
        return False
    if not isinstance(artifact_dir, str) or not artifact_dir:
        return False
    from sase.monitor.delivery_receipts import live_receiver_launch_for_identity

    return live_receiver_launch_for_identity(artifact_dir, followup_agent) is not None


def receipt_published_successor_dir(
    facts: Mapping[str, Any],
    incident_id: str,
) -> str | None:
    """Return a receipt path that now names the expected lineage successor.

    Used when the recorded receiver PID is gone but the path already
    published a matching name. Callers re-resolve the chain head once.
    """
    if not incident_id or facts.get("turn_kind") != "monitor" or facts.get("remote"):
        return None
    from sase.core.wait_dependency_resolution._types import (
        SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES,
    )

    outcome = str(facts.get("followup_outcome") or "").strip()
    if outcome not in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES:
        return None
    followup_agent = facts.get("followup_agent")
    artifact_dir = facts.get("artifact_dir")
    if not isinstance(followup_agent, str) or not followup_agent:
        return None
    if not isinstance(artifact_dir, str) or not artifact_dir:
        return None
    from sase.monitor.delivery_receipts import (
        receiver_launch_strictly_alive,
        receiver_launches_for_identity,
        validated_receiver_artifacts_dir,
    )

    for receipt in receiver_launches_for_identity(artifact_dir, followup_agent):
        if receiver_launch_strictly_alive(receipt, followup_agent):
            continue
        receiver_dir = validated_receiver_artifacts_dir(receipt, artifact_dir)
        if receiver_dir is None:
            continue
        named = _named_from_artifacts(receiver_dir)
        if named is None or named.name != followup_agent:
            continue
        lineage = read_escalation_lineage(str(receiver_dir))
        if lineage is None or lineage.incident_id != incident_id:
            continue
        return str(receiver_dir)
    return None


def _followup_attempt_is_live(artifacts_dir: str) -> bool:
    """Return whether a gate is retrying a follow-up that failed earlier."""
    from sase.gate_turn.attempt_liveness import gate_followup_attempt_is_live

    meta = _read_json_mapping(Path(artifacts_dir) / "agent_meta.json")
    try:
        return gate_followup_attempt_is_live(meta, artifacts_dir=artifacts_dir)
    except Exception:  # noqa: BLE001 - an unreadable probe is not a live attempt.
        return False


def resolve_chain_head(incident: Mapping[str, Any], successor: Any) -> Any:
    """Return the newest lineage-bearing member at or after *successor*."""
    incident_id = str(incident.get("incident_id") or "")
    artifacts_dir = str(getattr(successor, "artifacts_dir", "") or "")
    if not incident_id or not artifacts_dir:
        return successor
    lineage = read_escalation_lineage(artifacts_dir)
    if lineage is None or lineage.incident_id != incident_id:
        return successor
    newer = _find_newer_lineage_member(incident_id, Path(artifacts_dir).name)
    return successor if newer is None else newer


def _find_newer_lineage_member(
    incident_id: str, after_dir_name: str
) -> NamedAgent | None:
    from sase.agent.names._lookup_artifacts import iter_ace_run_artifact_dirs

    best: NamedAgent | None = None
    best_key = after_dir_name
    for candidate in iter_ace_run_artifact_dirs():
        key = Path(candidate).name
        if key <= best_key:
            continue
        lineage = read_escalation_lineage(candidate)
        if lineage is None or lineage.incident_id != incident_id:
            continue
        named = _named_from_artifacts(Path(candidate))
        if named is None:
            continue
        best = named
        best_key = key
    return best


def _named_from_artifacts(root: Path) -> NamedAgent | None:
    name = _read_json_mapping(root / "agent_meta.json").get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    done_path = root / "done.json"
    outcome = _read_json_mapping(done_path).get("outcome")
    return NamedAgent(
        name=name.strip(),
        artifacts_dir=str(root),
        is_done=done_path.exists(),
        outcome=outcome if isinstance(outcome, str) else None,
    )


__all__ = [
    "chain_followup_disposition",
    "chain_member_is_live",
    "read_chain_member_facts",
    "receipt_published_successor_dir",
    "resolve_chain_head",
]
