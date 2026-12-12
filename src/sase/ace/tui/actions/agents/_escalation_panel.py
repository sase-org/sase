"""Chooser panel for a reserved or launched question/plan escalation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...models.agent import Agent
from ...models.agent_escalation_presentation import (
    ESCALATION_CHIP_STYLE,
    live_boundary_incident,
    withheld_boundary_header,
)
from ...modals.agent_action_chooser_modal import (
    AgentActionChoice,
    AgentActionChooserModal,
)
from ._escalation_actions import (
    RESULT_ASK_NOW,
    RESULT_STOP,
    agent_by_identity,
    ask_now_escalation,
    stop_escalation,
)

_STOP_STYLE = "#8787AF"
_ASK_STYLE = ESCALATION_CHIP_STYLE


def open_escalation_panel(app: Any, agent: Agent) -> None:
    """Open the withheld-boundary panel from the row's worker-cached incident."""
    incident = live_boundary_incident(getattr(agent, "escalation_incident", None))
    if incident is None:
        app.notify(
            "Escalation details are unavailable; refresh the Agents tab",
            severity="warning",
        )
        return

    modal = AgentActionChooserModal(
        _choices(incident),
        title=_title(agent, incident),
        header=withheld_boundary_header(incident),
        section_subtitles={
            "escalation": "viewing does not launch or change anything",
        },
        primary_result=RESULT_ASK_NOW,
        initial_index=1,
        arm_delay_seconds=0.3,
        footer_text="j/k move · ⏎ select · s stop · a ask now · Esc",
    )
    identity = tuple(agent.identity)

    def _on_choice(result: str | None) -> None:
        if result is None:
            return
        current = agent_by_identity(app, identity) or agent
        current_incident = (
            live_boundary_incident(getattr(current, "escalation_incident", None))
            or incident
        )
        if result == RESULT_STOP:
            stop_escalation(app, current, current_incident)
            return
        if result == RESULT_ASK_NOW:
            ask_now_escalation(app, current, current_incident)

    app.push_screen(modal, _on_choice)


def _title(agent: Agent, incident: Mapping[str, Any]) -> str:
    name = agent.presented_agent_name or agent.agent_name or agent.cl_name or "agent"
    to_rung = str(incident.get("to_rung") or "").strip()
    if to_rung:
        return f"⇧ Escalated {name} → {to_rung}"
    return f"⇧ Escalated {name}"


def _choices(incident: Mapping[str, Any]) -> tuple[AgentActionChoice, ...]:
    launched = incident.get("state") == "launched"
    stop_detail = (
        "stop the successor; chop publishes escalation stopped"
        if launched
        else "abort the reserved pipe and cancel; chop publishes escalation stopped"
    )
    return (
        AgentActionChoice(
            result=RESULT_STOP,
            section="escalation",
            label="Stop",
            detail=stop_detail,
            glyph="Ø",
            glyph_style=_STOP_STYLE,
            badge=None,
            badge_style=None,
            age=None,
            hotkey="s",
            inline_detail=True,
        ),
        AgentActionChoice(
            result=RESULT_ASK_NOW,
            section="escalation",
            label="Ask now",
            detail="stop the successor and publish the withheld gate now",
            glyph="⇧",
            glyph_style=_ASK_STYLE,
            badge=None,
            badge_style=None,
            age=None,
            hotkey="a",
            inline_detail=True,
        ),
    )


__all__ = ["open_escalation_panel"]
