"""Stop and Ask-now routes for reserved or launched escalation incidents."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...models.agent import Agent
from ...models.agent_escalation_presentation import live_boundary_incident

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
    """Stop the successor (or abort a reserved pipe and cancel).

    Chop publishes the withheld boundary as ``escalation stopped``.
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
        if not _abort_reserved(app, live):
            # The abort already explained why nothing was stopped.
            return
        incident_id = str(live.get("incident_id") or "")
        if incident_id:
            try:
                from sase.agent.escalation_ledger import cancel_incident

                cancel_incident(incident_id, "escalation stopped")
            except Exception:
                pass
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


def _abort_reserved(app: Any, incident: Mapping[str, Any]) -> bool:
    predecessor = _predecessor_agent(app, incident)
    artifacts_dir = _artifacts_dir(predecessor) if predecessor is not None else None
    if not isinstance(artifacts_dir, str) or not artifacts_dir:
        app.notify(
            "Could not abort the reserved handoff; predecessor artifacts are missing",
            severity="warning",
        )
        return False
    from sase.agent.staged_handoff import discard_staged_handoff

    discard_staged_handoff(artifacts_dir)
    return True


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
        _publish_withheld_gate(dict(incident), predecessor=predecessor)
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
    import time

    from sase.agent.escalation_publish import (
        PublishedBoundary,
        publish_withheld_boundary,
    )

    origin = _artifacts_dir(predecessor)
    result = publish_withheld_boundary(
        dict(incident),
        headline="escalation stopped",
        now=time.time(),
        origin_artifacts_dir=origin,
    )
    if not isinstance(result, PublishedBoundary):
        raise RuntimeError("withheld boundary could not be published")


def _artifacts_dir(agent: Agent) -> str | None:
    try:
        value = agent.get_artifacts_dir()
    except Exception:
        return None
    return value if isinstance(value, str) and value else None


__all__ = [
    "RESULT_ASK_NOW",
    "RESULT_STOP",
    "agent_by_identity",
    "ask_now_escalation",
    "stop_escalation",
]
