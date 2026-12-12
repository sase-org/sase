"""Replay-safe launch helper for an at-floor stranded-work continuation."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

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


def _strand_project_tag(project: str) -> str:
    """Return the launch tag that pins a successor to *project*.

    Raises when no ``+<project>`` tag or ``#<workflow>:<name>`` ref resolves:
    an untagged launch prompt is normalized to the home project, so a missing
    tag must fail the incident instead of launching.
    """
    from sase.project_tags import project_tag_for

    tag = project_tag_for(project).strip()
    if not tag.startswith(("+", "#")):
        raise ValueError(f"no launch tag resolves for strand project {project!r}")
    return tag


def _build_strand_escalation_prompt(
    *,
    project: str,
    incident_id: str,
    leaf_id: str,
    last_turn: str,
    cause: str,
    concrete_model: str,
) -> str:
    """Build the TUI Continue prompt with a stable successor identity and model."""
    from sase.ace.tui.models.stranded_resolve import stranded_continue_prompt
    from sase.macro import normalize_default_vcs_workflow

    tag = _strand_project_tag(project)
    body = stranded_continue_prompt(
        leaf_id=leaf_id,
        last_turn=last_turn,
        cause=f"ended with cause `{cause}`",
        agent_name=strand_successor_name(incident_id),
        vcs_tag=f"{tag} ",
    )
    prompt = f"%model:{concrete_model.strip()} {body}"
    if normalize_default_vcs_workflow(prompt) != prompt:
        # A project whose tag has no workspace provider would still gain the
        # default home tag at launch.
        raise ValueError(
            f"strand project {project!r} has no launchable workspace tag ({tag})"
        )
    return prompt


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


def already_escalated_reason(rung: str) -> str:
    """Return the stable note for a leaf that already took its strand attempt."""
    label = rung.strip() or "unknown"
    return f"already escalated to {label}"


def reserve_strand_escalation_incident(
    project: str,
    *,
    bead_id: str,
    stranded_since: float | None,
    last_turn: str,
    last_turn_artifact_dir: str | None,
    cause: str,
    episode_key: Mapping[str, Any],
    decision: Mapping[str, Any],
    predecessor: str,
) -> dict[str, Any]:
    """Reserve one strand incident so the chop cannot double-launch it."""
    from sase.agent.escalation_ledger import apply_incident_event, stamp_event

    incident_id = str(uuid4())
    staged_identity = f"strand:{incident_id}"
    payload = {
        "project": project,
        "bead_id": bead_id,
        "stranded_since": stranded_since,
        "last_turn": last_turn,
        "last_turn_artifact_dir": last_turn_artifact_dir,
        "cause": cause,
    }
    transition = apply_incident_event(
        stamp_event(
            {
                "event": "reserve",
                "incident_id": incident_id,
                "trigger": "strand",
                "episode_key": dict(episode_key),
                "from_rung": decision.get("from_rung"),
                "to_rung": decision.get("to_rung"),
                "concrete": decision.get("concrete"),
                "provider_switched": bool(decision.get("provider_switched")),
                "policy_digest": decision.get("policy_digest"),
                "predecessor": predecessor,
                "payload": payload,
                "staged_identity": staged_identity,
            }
        )
    )
    incident = transition.get("incident")
    if not isinstance(incident, dict):
        raise RuntimeError("strand reservation produced no incident")
    return incident


def submit_reserved_strand_escalation(incident: Mapping[str, Any]) -> Any:
    """Launch the reserved incident and mark it launched."""
    from sase.agent.escalation_ledger import launch_incident

    payload = incident.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("reserved strand incident has no launch payload")
    project = payload.get("project")
    bead_id = payload.get("bead_id")
    last_turn = payload.get("last_turn")
    cause = payload.get("cause")
    if not isinstance(project, str) or not project.strip():
        raise ValueError("reserved strand incident is missing its project")
    if not isinstance(bead_id, str) or not bead_id.strip():
        raise ValueError("reserved strand incident is missing its bead id")
    if not isinstance(last_turn, str) or not last_turn.strip():
        raise ValueError("reserved strand incident is missing its last turn")
    if not isinstance(cause, str) or not cause.strip():
        raise ValueError("reserved strand incident has incomplete launch facts")
    proc = launch_strand_escalation(
        project.strip(),
        bead_id.strip(),
        incident=incident,
        last_turn=last_turn.strip(),
        cause=cause.strip(),
    )
    result = launch_incident(
        incident_id=str(incident["incident_id"]),
        staged_identity=str(incident.get("staged_identity") or ""),
        launch_identity=str(
            getattr(proc, "proc_id", None)
            or strand_launch_proc_id(str(incident["incident_id"]))
        ),
        successor=strand_successor_name(str(incident["incident_id"])),
    )
    if result is None:
        raise RuntimeError("reserved incident disappeared after durable submission")
    return proc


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
        project=project,
        incident_id=incident_id,
        leaf_id=leaf_id,
        last_turn=last_turn,
        cause=cause,
        concrete_model=concrete,
    )
    lineage = _strand_escalation_lineage(incident)
    lineage_json = json.dumps(lineage, sort_keys=True, separators=(",", ":"))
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
    "already_escalated_reason",
    "launch_strand_escalation",
    "reserve_strand_escalation_incident",
    "strand_launch_proc_id",
    "strand_successor_name",
    "submit_reserved_strand_escalation",
]
