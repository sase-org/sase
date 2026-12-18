"""Project escalation lineage and live incidents onto Agents-tab rows."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from rich.text import Text

if TYPE_CHECKING:
    from .agent import Agent

ESCALATION_CHIP_GLYPH = "⇧"
ESCALATION_CHIP_STYLE = "bold #FFAF00"
_LIVE_STATES = frozenset({"reserved", "launched"})
_BOUNDARY_TRIGGERS = frozenset(
    {"question", "tale_plan", "epic_plan", "legend_plan", "voluntary"}
)


def _lineage_mapping(raw: object) -> dict[str, str] | None:
    """Return a presentation mapping from already-loaded lineage JSON."""
    from sase.agent.escalation_lineage import escalation_lineage_from_mapping
    from dataclasses import asdict

    lineage = escalation_lineage_from_mapping(raw)
    if lineage is None:
        return None
    return {key: str(value) for key, value in asdict(lineage).items()}


def apply_lineage_from_meta(agent: Agent, data: Mapping[str, Any]) -> None:
    """Copy lineage from an already-parsed ``agent_meta.json`` mapping."""
    mapped = _lineage_mapping(data.get("escalation_lineage"))
    if mapped is not None:
        agent.escalation_lineage = mapped


def escalation_chip_text(
    lineage: Mapping[str, str] | None = None,
    incident: Mapping[str, Any] | None = None,
) -> str | None:
    """Return ``⇧ ESCALATED → <rung>`` when a successor carries a rung."""
    rung = None
    if isinstance(lineage, Mapping):
        value = lineage.get("to_rung")
        if isinstance(value, str) and value.strip():
            rung = value.strip()
    if rung is None and isinstance(incident, Mapping):
        # Lineage is the chip source. A launched successor on the compact
        # path may not have warmed meta yet, so the attached incident is
        # the fallback. A reserved predecessor stays unlabeled.
        if incident.get("state") != "launched":
            return None
        value = incident.get("to_rung")
        if isinstance(value, str) and value.strip():
            rung = value.strip()
    if not rung:
        return None
    return f"{ESCALATION_CHIP_GLYPH} ESCALATED → {rung}"


def _questions_from_payload(payload: object) -> list[dict[str, Any]]:
    """Return withheld questions from an incident payload of either shape."""
    if not isinstance(payload, Mapping):
        return []
    raw = payload.get("questions_json")
    if raw is None:
        raw = payload.get("questions")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _plan_from_payload(payload: object) -> dict[str, str] | None:
    """Return a withheld plan path/tier from either wire or draft shape."""
    if not isinstance(payload, Mapping):
        return None
    path = payload.get("plan_path")
    tier = payload.get("plan_tier")
    if (
        isinstance(path, str)
        and path.strip()
        and isinstance(tier, str)
        and tier.strip()
    ):
        return {"path": path.strip(), "tier": tier.strip()}
    draft = payload.get("plan_draft")
    if isinstance(draft, Mapping):
        draft_path = draft.get("draft_path")
        draft_tier = draft.get("tier")
        if (
            isinstance(draft_path, str)
            and draft_path.strip()
            and isinstance(draft_tier, str)
            and draft_tier.strip()
        ):
            return {"path": draft_path.strip(), "tier": draft_tier.strip()}
    return None


def withheld_boundary_header(incident: Mapping[str, Any]) -> Text:
    """Return a readable withheld-boundary header for the escalation panel."""
    state = str(incident.get("state") or "unknown")
    trigger = str(incident.get("trigger") or "question")
    to_rung = str(incident.get("to_rung") or "?").strip() or "?"
    header = Text()
    header.append(f"{state} · {trigger} → {to_rung}", style="dim")
    payload = incident.get("payload")
    questions = _questions_from_payload(payload)
    if questions:
        header.append("\n")
        for index, question in enumerate(questions[:5], start=1):
            text = question.get("question")
            label = text.strip() if isinstance(text, str) and text.strip() else "?"
            header.append(f"{index}. {label}\n")
        extra = len(questions) - 5
        if extra > 0:
            header.append(f"… {extra} more", style="dim")
        return header
    plan = _plan_from_payload(payload)
    if plan is not None:
        header.append("\n")
        header.append(f"Plan ({plan['tier']}): {plan['path']}")
        return header
    reason = None
    if isinstance(payload, Mapping):
        raw_reason = payload.get("reason")
        if isinstance(raw_reason, str) and raw_reason.strip():
            reason = raw_reason.strip()
    header.append("\n")
    if reason is not None:
        header.append(reason, style="dim")
    elif trigger == "voluntary":
        header.append("No withheld payload", style="dim")
    else:
        header.append("Withheld boundary is unavailable", style="dim")
    return header


def withheld_enter_label(incident: Mapping[str, Any]) -> str:
    """Return the Agents-tab Enter label for a live withheld-boundary row."""
    trigger = str(incident.get("trigger") or "")
    payload = incident.get("payload")
    if trigger == "question" or (
        trigger == "voluntary" and _questions_from_payload(payload)
    ):
        return "View withheld questions"
    if trigger in {"tale_plan", "epic_plan", "legend_plan"} or (
        trigger == "voluntary" and _plan_from_payload(payload)
    ):
        return "View withheld plan"
    if trigger == "voluntary":
        return "View escalation"
    return "View withheld plan"


def live_boundary_incident(incident: object) -> dict[str, Any] | None:
    """Return *incident* when it is a live question, plan, or voluntary incident."""
    if not isinstance(incident, Mapping):
        return None
    if incident.get("state") not in _LIVE_STATES:
        return None
    if str(incident.get("trigger") or "") not in _BOUNDARY_TRIGGERS:
        return None
    return dict(incident)


def apply_escalation_ledger_presentation(agents: Iterable[Agent]) -> None:
    """Attach live question, plan, or voluntary incidents from one ledger read.

    Call from the artifact-loader worker. Viewing the resulting fields
    never launches or mutates anything.
    """
    rows = list(agents)
    for agent in rows:
        agent.escalation_incident = None

    try:
        from sase.agent.escalation_ledger import list_active_boundary_incidents

        records = list_active_boundary_incidents()
    except Exception:
        records = []

    by_incident_id: dict[str, Mapping[str, Any]] = {}
    by_successor: dict[str, Mapping[str, Any]] = {}
    by_predecessor: dict[str, Mapping[str, Any]] = {}
    by_session: dict[str, Mapping[str, Any]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        incident_id = record.get("incident_id")
        if isinstance(incident_id, str) and incident_id:
            by_incident_id.setdefault(incident_id, record)
        successor = record.get("successor")
        if isinstance(successor, str) and successor.strip():
            by_successor.setdefault(successor.strip(), record)
        predecessor = record.get("predecessor")
        if isinstance(predecessor, str) and predecessor.strip():
            by_predecessor.setdefault(predecessor.strip(), record)
        episode = record.get("episode_key")
        if isinstance(episode, Mapping):
            session_id = episode.get("session_id")
            if isinstance(session_id, str) and session_id.strip():
                by_session.setdefault(session_id.strip(), record)

    for agent in rows:
        matched = _match_incident(
            agent,
            by_incident_id=by_incident_id,
            by_successor=by_successor,
            by_predecessor=by_predecessor,
            by_session=by_session,
        )
        if matched is not None:
            agent.escalation_incident = dict(matched)


def _name_of(agent: Agent) -> str | None:
    for attr in ("agent_name", "presented_agent_name", "cl_name"):
        value = getattr(agent, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _match_incident(
    agent: Agent,
    *,
    by_incident_id: Mapping[str, Mapping[str, Any]],
    by_successor: Mapping[str, Mapping[str, Any]],
    by_predecessor: Mapping[str, Mapping[str, Any]],
    by_session: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    lineage = getattr(agent, "escalation_lineage", None)
    if isinstance(lineage, Mapping):
        incident_id = lineage.get("incident_id")
        if isinstance(incident_id, str) and incident_id in by_incident_id:
            return by_incident_id[incident_id]
    name = _name_of(agent)
    if name is not None:
        matched = by_successor.get(name)
        if matched is not None:
            return matched
        matched = by_predecessor.get(name)
        if matched is not None:
            successor = matched.get("successor")
            if (
                not (isinstance(successor, str) and successor.strip())
                or successor.strip() == name
            ):
                return matched
    session = getattr(agent, "agent_session", None)
    if isinstance(session, str) and session.strip():
        matched = by_session.get(session.strip())
        if matched is not None:
            successor = matched.get("successor")
            if not (isinstance(successor, str) and successor.strip()):
                return matched
    return None


__all__ = [
    "ESCALATION_CHIP_GLYPH",
    "ESCALATION_CHIP_STYLE",
    "apply_escalation_ledger_presentation",
    "apply_lineage_from_meta",
    "escalation_chip_text",
    "live_boundary_incident",
    "withheld_boundary_header",
    "withheld_enter_label",
]
