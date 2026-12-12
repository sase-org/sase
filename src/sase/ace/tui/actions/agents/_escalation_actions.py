"""Stop and Ask-now routes for reserved or launched escalation incidents."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...models.agent import Agent
from ...models.agent_escalation_presentation import (
    live_boundary_incident,
    plan_from_payload,
    questions_from_payload,
)

RESULT_STOP = "escalation:stop"
RESULT_ASK_NOW = "escalation:ask_now"


def agent_by_identity(app: Any, identity: tuple[object, ...]) -> Agent | None:
    resolver = getattr(app, "_agent_by_identity", None)
    if not callable(resolver):
        return None
    try:
        found = resolver(identity)
    except Exception:
        return None
    return found if isinstance(found, Agent) else None


def _roster_agent_named(app: Any, name: str) -> Agent | None:
    wanted = name.strip()
    if not wanted:
        return None
    agents = getattr(app, "_agents_with_children", None) or []
    for agent in agents:
        if not isinstance(agent, Agent):
            continue
        for attr in ("agent_name", "presented_agent_name"):
            value = getattr(agent, attr, None)
            if isinstance(value, str) and value.strip() == wanted:
                return agent
    return None


def _successor_agent(app: Any, incident: Mapping[str, Any]) -> Agent | None:
    successor = incident.get("successor")
    if isinstance(successor, str) and successor.strip():
        return _roster_agent_named(app, successor.strip())
    return None


def _predecessor_agent(app: Any, incident: Mapping[str, Any]) -> Agent | None:
    predecessor = incident.get("predecessor")
    if isinstance(predecessor, str) and predecessor.strip():
        return _roster_agent_named(app, predecessor.strip())
    return None


def stop_escalation(app: Any, agent: Agent, incident: Mapping[str, Any]) -> None:
    """Stop the successor (or abort a reserved pipe). Leave the incident live.

    Chop later publishes the withheld boundary as ``escalation stopped``.
    """
    live = live_boundary_incident(incident)
    if live is None:
        app.notify("Escalation is no longer active", severity="warning")
        return
    successor = _successor_agent(app, live) or (
        agent if live.get("state") == "launched" else None
    )
    if successor is not None:
        killer = getattr(app, "_do_kill_agent", None)
        if callable(killer):
            killer(successor)
        else:
            app.notify("Stop is unavailable for this successor", severity="warning")
            return
        app.notify("Stopped the escalation successor", severity="information")
        return
    if live.get("state") == "reserved":
        _abort_reserved(app, live)
        app.notify("Aborted the reserved escalation", severity="information")
        return
    app.notify("No escalation successor to stop", severity="warning")


def ask_now_escalation(app: Any, agent: Agent, incident: Mapping[str, Any]) -> None:
    """Cancel the incident, stop the successor, and publish the withheld gate."""
    live = live_boundary_incident(incident)
    if live is None:
        app.notify("Escalation is no longer active", severity="warning")
        return
    successor = _successor_agent(app, live) or (
        agent if live.get("state") == "launched" else None
    )
    predecessor = _predecessor_agent(app, live) or agent

    async def _run() -> None:
        import asyncio

        message, severity = await asyncio.to_thread(_ask_now_body, live, predecessor)
        _finish_ask_now(app, successor, message, severity)

    from ...util.pump_tasks import spawn_pump_free_task

    task = spawn_pump_free_task(
        app,
        _run(),
        name="sase-escalation-ask-now",
        registry_attr="_agent_enter_async_tasks",
    )
    if task is None:
        message, severity = _ask_now_body(live, predecessor)
        _finish_ask_now(app, successor, message, severity)


def _abort_reserved(app: Any, incident: Mapping[str, Any]) -> None:
    predecessor = _predecessor_agent(app, incident)
    artifacts_dir = _artifacts_dir(predecessor) if predecessor is not None else None
    if not isinstance(artifacts_dir, str) or not artifacts_dir:
        app.notify(
            "Could not abort the reserved handoff; predecessor artifacts are missing",
            severity="warning",
        )
        return
    from sase.agent.staged_handoff import discard_staged_handoff

    discard_staged_handoff(artifacts_dir)


def _ask_now_body(
    incident: Mapping[str, Any],
    predecessor: Agent,
) -> tuple[str, str]:
    incident_id = str(incident.get("incident_id") or "")
    try:
        from sase.agent.escalation_ledger import cancel_incident

        if incident_id:
            cancel_incident(incident_id, "ask now")
        if incident.get("state") == "reserved":
            artifacts_dir = _artifacts_dir(predecessor)
            if isinstance(artifacts_dir, str) and artifacts_dir:
                from sase.agent.staged_handoff import discard_staged_handoff

                discard_staged_handoff(artifacts_dir)
        _publish_withheld_gate(incident, predecessor=predecessor)
    except Exception as exc:
        return f"Ask now failed: {exc}", "error"
    return "Published the withheld gate", "information"


def _finish_ask_now(
    app: Any,
    successor: Agent | None,
    message: str,
    severity: str,
) -> None:
    if successor is not None:
        killer = getattr(app, "_do_kill_agent", None)
        if callable(killer):
            killer(successor)
    notify = getattr(app, "notify", None)
    if callable(notify):
        notify(message, severity=severity)
    refresh = getattr(app, "_schedule_agents_async_refresh", None)
    if callable(refresh):
        refresh(source="escalation-ask-now")


def _publish_withheld_gate(
    incident: Mapping[str, Any],
    *,
    predecessor: Agent,
) -> None:
    """Publish the original withheld questions or plan as a human gate."""
    payload = incident.get("payload")
    questions = questions_from_payload(payload)
    if questions:
        _publish_questions(questions, incident=incident, predecessor=predecessor)
        return
    plan = plan_from_payload(payload)
    if plan is not None:
        _publish_plan(plan, incident=incident, predecessor=predecessor)
        return
    raise RuntimeError("withheld boundary is missing from the incident")


def _publish_questions(
    questions: list[dict[str, Any]],
    *,
    incident: Mapping[str, Any],
    predecessor: Agent,
) -> None:
    from sase.question_gate_turn.create import create_question_gate_turn

    session_id = _session_id(incident)
    artifacts_dir = _artifacts_dir(predecessor)
    producer = {
        "agent": _name_of(predecessor) or "",
        "artifacts_dir": artifacts_dir or "",
        "session_id": session_id,
    }
    create_question_gate_turn(
        questions,
        session_id=session_id,
        producer=producer,
        action_data={"session_id": session_id},
        base_prompt="",
        prior_rounds=[],
        parent_artifacts_dir=artifacts_dir,
        sdd_spec_path=None,
    )


def _publish_plan(
    plan: Mapping[str, str],
    *,
    incident: Mapping[str, Any],
    predecessor: Agent,
) -> None:
    from sase.gate_turn.transaction import create_gate_turn
    from sase.plan_gate import build_plan_approval_gate_spec
    from sase.plan_gate_turn.create import plan_gate_turn_block

    plan_file = plan["path"]
    session_id = _session_id(incident)
    spec = build_plan_approval_gate_spec(
        plan_file,
        session_id,
        agent_name=_name_of(predecessor),
    )
    tier = spec.get("kind")
    spec["turn"] = plan_gate_turn_block("epic" if tier == "epic_plan" else "tale")
    create_gate_turn(spec)


def _session_id(incident: Mapping[str, Any]) -> str:
    episode = incident.get("episode_key")
    if isinstance(episode, Mapping):
        session_id = episode.get("session_id")
        if isinstance(session_id, str) and session_id.strip():
            return session_id.strip()
    incident_id = incident.get("incident_id")
    if isinstance(incident_id, str) and incident_id.strip():
        return incident_id.strip()
    import uuid

    return str(uuid.uuid4())


def _artifacts_dir(agent: Agent) -> str | None:
    try:
        value = agent.get_artifacts_dir()
    except Exception:
        return None
    return value if isinstance(value, str) and value else None


def _name_of(agent: Agent) -> str | None:
    for attr in ("agent_name", "presented_agent_name", "cl_name"):
        value = getattr(agent, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


__all__ = [
    "RESULT_ASK_NOW",
    "RESULT_STOP",
    "agent_by_identity",
    "ask_now_escalation",
    "stop_escalation",
]
