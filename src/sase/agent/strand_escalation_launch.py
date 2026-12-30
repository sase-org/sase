"""Replay-safe launch helper for an at-floor stranded-work continuation."""

from __future__ import annotations

import json
import hashlib
from collections.abc import Mapping
from pathlib import Path
import re
from typing import Any
from uuid import UUID, uuid4

from sase.agent.escalation_lineage import ESCALATION_LINEAGE_ENV

STRAND_ESCALATION_PROC_TAGS = ("escalation", "strand")


def _strand_successor_name(incident_id: str) -> str:
    """Return the stable name used to discover a replayed strand launch."""
    return f"escalation-{incident_id.strip()}"


def _strand_session_suffix(incident_id: str) -> str:
    """Return a deterministic, valid short member suffix for a strand incident."""
    raw = incident_id.strip()
    try:
        return f"esc_{UUID(raw).hex[:8]}"
    except (ValueError, AttributeError):
        sanitized = re.sub(r"[^A-Za-z0-9_]", "_", raw) or "incident"
        suffix = f"esc_{sanitized}"
        if len(suffix) <= 24:
            return suffix
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:6]
        return f"esc_{sanitized[:13]}_{digest}"


def planned_strand_successor_name(incident: Mapping[str, Any]) -> str:
    """Return the durable member name implied by a reserved strand incident."""
    payload = incident.get("payload")
    if isinstance(payload, Mapping):
        attach_session = _text(payload.get("attach_session"))
        attach_suffix = _text(payload.get("attach_suffix"))
        if attach_session and attach_suffix:
            return f"{attach_session}--{attach_suffix}"
    return _strand_successor_name(_text(incident.get("incident_id")) or "")


def is_planned_strand_successor(
    incident: Mapping[str, Any], *, agent_name: str, bead_id: str
) -> bool:
    """Return whether *agent_name* is the agent *incident* launched for *bead_id*.

    A later turn that inherited the incident's lineage is not.
    """
    from sase.bead.force_reuse import same_current_owner_agent_name

    payload = incident.get("payload")
    if (
        incident.get("trigger") != "strand"
        or not isinstance(payload, Mapping)
        or payload.get("bead_id") != bead_id
    ):
        return False
    expected = incident.get("successor") or planned_strand_successor_name(incident)
    return isinstance(expected, str) and same_current_owner_agent_name(
        agent_name, expected
    )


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


def _read_last_turn_agent_meta(
    last_turn_artifact_dir: str | None,
) -> dict[str, Any] | None:
    if not last_turn_artifact_dir:
        return None
    try:
        value = json.loads(
            (Path(last_turn_artifact_dir) / "agent_meta.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _strand_launch_vcs_tag(project: str, last_turn_artifact_dir: str | None) -> str:
    """Keep the predecessor's workspace ref when it remains launchable."""
    from sase.macro import normalize_default_vcs_workflow
    from sase.turns.followup_launch import vcs_ref_from_meta

    meta = _read_last_turn_agent_meta(last_turn_artifact_dir)
    recorded = vcs_ref_from_meta(meta) if meta is not None else None
    if recorded is not None:
        workflow, ref = recorded
        candidate = f"#{workflow}:{ref}"
        probe = f"{candidate} strand escalation"
        if normalize_default_vcs_workflow(probe) == probe:
            return candidate
    return _strand_project_tag(project)


def _resolve_attachable_strand_session(
    *,
    project: str,
    candidate_session: str | None,
    suffix: str,
) -> tuple[str, str] | None:
    """Return the local attach parent and member suffix when it can resolve."""
    if not candidate_session or not candidate_session.strip():
        return None
    candidate = candidate_session.strip()
    from sase.core.agent_identity_facade import foreign_agent_owner_root

    if foreign_agent_owner_root(candidate) is not None:
        return None
    from sase.agent.agent_session_attach import (
        AgentSessionAttachDirective,
        AgentSessionAttachError,
        resolve_agent_session_attach_plan,
    )

    try:
        plan = resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent=candidate, suffix=suffix),
            project_name=project,
            # The suffix is already chosen, so the job never has to read the
            # whole archive or rebuild the name registry inside its time limit.
            exact_names_only=True,
        )
    except (AgentSessionAttachError, FileNotFoundError, KeyError):
        return None
    return plan.parent_base, suffix


def _build_strand_escalation_prompt(
    *,
    project: str,
    incident_id: str,
    leaf_id: str,
    last_turn: str,
    cause: str,
    concrete_model: str,
    last_turn_artifact_dir: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> str:
    """Build the TUI Continue prompt with a stable successor identity and model."""
    from sase.ace.tui.models.stranded_resolve import stranded_continue_prompt
    from sase.macro import normalize_default_vcs_workflow

    tag = _strand_launch_vcs_tag(project, last_turn_artifact_dir)
    payload = payload if isinstance(payload, Mapping) else {}
    attach_session = _text(payload.get("attach_session"))
    attach_suffix = _text(payload.get("attach_suffix"))
    if attach_session and attach_suffix:
        body = stranded_continue_prompt(
            leaf_id=leaf_id,
            last_turn=last_turn,
            cause=f"ended with cause `{cause}`",
            agent_name=attach_suffix,
            session_name=attach_session,
            vcs_tag=f"{tag} ",
            fork_target="turn",
        )
    else:
        meta = _read_last_turn_agent_meta(last_turn_artifact_dir)
        predecessor_tab = _text(payload.get("predecessor_tab"))
        if predecessor_tab is None and meta is not None:
            predecessor_tab = _text(meta.get("agent_tab"))
        body = stranded_continue_prompt(
            leaf_id=leaf_id,
            last_turn=last_turn,
            cause=f"ended with cause `{cause}`",
            agent_name=_strand_successor_name(incident_id),
            tab_name=predecessor_tab,
            vcs_tag=f"{tag} ",
            fork_target="turn",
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
    stranded_assignee: str | None = None,
    session: str | None = None,
    deliberate: bool = False,
) -> dict[str, Any]:
    """Reserve one strand incident so the chop cannot double-launch it.

    *deliberate* means that a person asked for this recovery, so it runs in
    spite of a cancel that is already in force. An automatic one only recovers
    open work. It records no close, so that a cancel stops it at any point
    between here and the successor's boot.
    """
    from sase.agent.escalation_ledger import apply_incident_event, stamp_event
    from sase.agent.launch_bead import (
        LAUNCH_BEAD_ID_FIELD,
        assigned_launch_bead_fields,
    )

    incident_id = str(uuid4())
    staged_identity = f"strand:{incident_id}"
    payload = {
        "project": project,
        "bead_id": bead_id,
        "stranded_since": stranded_since,
        "last_turn": last_turn,
        "last_turn_artifact_dir": last_turn_artifact_dir,
        "cause": cause,
        "launch_bead": (
            assigned_launch_bead_fields(bead_id, project, deliberate=True)
            if deliberate
            else {LAUNCH_BEAD_ID_FIELD: bead_id}
        ),
    }
    normalized_assignee = _text(stranded_assignee)
    if normalized_assignee:
        payload["stranded_assignee"] = normalized_assignee
    attach = _resolve_attachable_strand_session(
        project=project,
        candidate_session=_text(session) or normalized_assignee,
        suffix=_strand_session_suffix(incident_id),
    )
    if attach is not None:
        payload["attach_session"], payload["attach_suffix"] = attach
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
        successor=planned_strand_successor_name(incident),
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
    payload = incident.get("payload")
    if not isinstance(payload, Mapping):
        payload = {}
    prompt = _build_strand_escalation_prompt(
        project=project,
        incident_id=incident_id,
        leaf_id=leaf_id,
        last_turn=last_turn,
        cause=cause,
        concrete_model=concrete,
        last_turn_artifact_dir=_text(payload.get("last_turn_artifact_dir")),
        payload=payload,
    )
    lineage = _strand_escalation_lineage(incident)
    lineage_json = json.dumps(lineage, sort_keys=True, separators=(",", ":"))
    logical_argv = ["sase", "run", prompt]

    from sase.agent.launch_bead import LAUNCH_BEAD_ID_FIELD, continued_launch_bead_env
    from sase.agent.launch_provenance import (
        PROMPT_ORIGIN_ENV,
        PROMPT_SOURCE_SURFACE_ENV,
    )
    from sase.agent.launch_executor_workspace import (
        PINNED_WORKSPACE_FALLBACK_POOL,
        SASE_AGENT_PINNED_WORKSPACE_FALLBACK,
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
            SASE_AGENT_PINNED_WORKSPACE_FALLBACK: PINNED_WORKSPACE_FALLBACK_POOL,
            # An incident reserved before this was recorded knows of no close.
            **continued_launch_bead_env(
                payload.get("launch_bead") or {LAUNCH_BEAD_ID_FIELD: leaf_id}
            ),
        },
    )
    return submit_via_lease(request, lease)


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = [
    "ESCALATION_LINEAGE_ENV",
    "STRAND_ESCALATION_PROC_TAGS",
    "already_escalated_reason",
    "is_planned_strand_successor",
    "launch_strand_escalation",
    "planned_strand_successor_name",
    "reserve_strand_escalation_incident",
    "strand_launch_proc_id",
    "submit_reserved_strand_escalation",
]
