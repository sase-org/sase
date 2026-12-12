"""Replay-safe launch helper for an at-floor stranded-work continuation."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sase.agent.escalation_lineage import ESCALATION_LINEAGE_ENV

STRAND_ESCALATION_PROC_TAGS = ("escalation", "strand")


def strand_successor_name(incident_id: str) -> str:
    """Return the stable name used to discover a replayed strand launch."""
    return f"escalation-{incident_id.strip()}"


def strand_launch_proc_id(incident_id: str) -> str:
    """Return the durable proc identity for a strand incident."""
    return f"escalation-strand-{incident_id.strip()}"


def _strand_launch_proc_fingerprint(incident_id: str) -> str:
    """Return the stable request fingerprint for a strand incident."""
    return f"escalation-strand:{incident_id.strip()}"


def _build_strand_escalation_prompt(
    *,
    leaf_id: str,
    last_turn: str,
    cause: str,
    concrete_model: str,
) -> str:
    """Build a one-bead fork prompt pinned to the chosen concrete model."""
    body = (
        f"%id(bead={leaf_id}) #fork:{last_turn} "
        f"Continue stranded work on `{leaf_id}` after `{last_turn}` ended "
        f"with cause `{cause}`. Re-read `sase bead read {leaf_id}` (notes "
        "included), finish the work, and close it with `sase bead close`. "
        "If it must stay open, arm a monitor or gate before ending."
    )
    return f"%model:{concrete_model.strip()} {body}"


def _strand_escalation_lineage(incident: Mapping[str, Any]) -> dict[str, str]:
    """Build the durable ancestry metadata for this strand incident."""
    incident_id = _text(incident.get("incident_id"))
    if incident_id is None:
        raise ValueError("strand incident is missing incident_id")
    return {
        "incident_id": incident_id,
        "trigger": "strand",
        "from_rung": _text(incident.get("from_rung")) or "unknown",
        "to_rung": _text(incident.get("to_rung")) or "@xlarge",
        "predecessor": _text(incident.get("predecessor")) or "unknown",
    }


def launch_strand_escalation(
    project: str,
    leaf_id: str,
    *,
    incident: Mapping[str, Any],
    last_turn: str,
    cause: str,
) -> Any:
    """Submit one leased ``sase run`` proc for a reserved strand incident.

    The proc ID, planned successor name, and embedded lineage are all derived
    from the durable incident identity, so retries recover the same launch.
    """
    incident_id = _text(incident.get("incident_id"))
    concrete = _text(incident.get("concrete"))
    if incident_id is None or concrete is None:
        raise ValueError("strand incident is missing its launch identity or model")
    if _text(incident.get("trigger")) != "strand":
        raise ValueError("launch_strand_escalation requires a strand incident")
    prompt = _build_strand_escalation_prompt(
        leaf_id=leaf_id,
        last_turn=last_turn,
        cause=cause,
        concrete_model=concrete,
    )
    lineage = _strand_escalation_lineage(incident)
    lineage_json = json.dumps(lineage, sort_keys=True, separators=(",", ":"))
    successor_name = strand_successor_name(incident_id)
    logical_argv = ["sase", "run", prompt]

    from sase.agent.launch_provenance import (
        PROMPT_ORIGIN_ENV,
        PROMPT_SOURCE_SURFACE_ENV,
    )
    from sase.dev_update.code_swap_lock import guarded_exec_argv
    from sase.procs.request import ProcSubmitRequest
    from sase.workspace_provider.lease import (
        acquire_operational_lease,
        submit_via_lease,
    )

    lease = acquire_operational_lease(
        project,
        workflow="escalation-strand",
        holder=f"escalation-strand:{incident_id}",
    )
    request = ProcSubmitRequest(
        argv=guarded_exec_argv(logical_argv),
        command=logical_argv,
        label=f"Strand escalation · {leaf_id}",
        cwd=str(lease.checkout_dir),
        origin="axe",
        project=project,
        proc_id=strand_launch_proc_id(incident_id),
        request_fingerprint=_strand_launch_proc_fingerprint(incident_id),
        concurrency_keys=[f"escalation-strand:{project}:{leaf_id}"],
        tags=list(STRAND_ESCALATION_PROC_TAGS),
        env={
            ESCALATION_LINEAGE_ENV: lineage_json,
            "SASE_AGENT_PLANNED_NAME": successor_name,
            PROMPT_ORIGIN_ENV: "generated",
            PROMPT_SOURCE_SURFACE_ENV: "axe",
        },
    )
    return submit_via_lease(request, lease)


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = [
    "ESCALATION_LINEAGE_ENV",
    "STRAND_ESCALATION_PROC_TAGS",
    "launch_strand_escalation",
    "strand_launch_proc_id",
    "strand_successor_name",
]
