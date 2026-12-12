"""Stop, Ask now, and view-only routes for Agents-tab escalation."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sase.ace.tui.actions.agents._escalation_actions import (
    RESULT_ASK_NOW,
    RESULT_STOP,
    ask_now_escalation,
    stop_escalation,
)
from sase.ace.tui.actions.agents._escalation_panel import (
    _choices,
    open_escalation_panel,
)
from sase.ace.tui.modals.agent_action_chooser_modal import AgentActionChooserModal
from sase.ace.tui.models.agent import Agent, AgentType
from sase.agent.escalation_publish import PublishedBoundary


def _agent(*, name: str = "esc-agent") -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/p.sase",
        status="RUNNING",
        start_time=datetime(2026, 12, 12, 10, 0, 0),
        agent_name=name,
        raw_suffix="20261212100000",
        artifacts_dir=f"/tmp/artifacts/{name}",
    )


def _incident(
    *,
    state: str = "launched",
    trigger: str = "question",
    successor: str | None = "esc-agent",
    predecessor: str = "demo",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "incident_id": "inc-1",
        "state": state,
        "trigger": trigger,
        "to_rung": "@xlarge",
        "successor": successor,
        "predecessor": predecessor,
        "payload": payload
        or {"questions_json": [{"question": "Ship it?", "options": []}]},
        "episode_key": {"kind": "session_boundary", "session_id": "sess-1"},
    }


def _app(agents: list[Agent]) -> Any:
    killed: list[Agent] = []
    notifies: list[tuple[str, str]] = []
    screens: list[Any] = []
    refreshes: list[str] = []

    class App:
        _agents_with_children = agents

        def _agent_by_identity(self, identity: tuple[object, ...]) -> Agent | None:
            for agent in agents:
                if agent.identity == identity:
                    return agent
            return None

        def _do_kill_agent(self, agent: Agent) -> None:
            killed.append(agent)

        def notify(self, message: str, *, severity: str = "information") -> None:
            notifies.append((message, severity))

        def push_screen(self, modal: Any, callback: Any = None) -> None:
            screens.append((modal, callback))

        def _schedule_agents_async_refresh(self, *, source: str) -> None:
            refreshes.append(source)

    app = App()
    app.killed = killed
    app.notifies = notifies
    app.screens = screens
    app.refreshes = refreshes
    return app


def test_stop_kills_successor_and_leaves_incident_live(monkeypatch: Any) -> None:
    cancelled: list[str] = []
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.cancel_incident",
        lambda incident_id, reason: cancelled.append(f"{incident_id}:{reason}"),
    )
    successor = _agent()
    app = _app([successor])
    stop_escalation(app, successor, _incident())
    assert app.killed == [successor]
    assert cancelled == []
    assert app.notifies == [("Stopped the escalation successor", "information")]


def test_stop_reserved_aborts_staged_handoff_and_cancels(
    monkeypatch: Any,
) -> None:
    discarded: list[str] = []
    cancelled: list[str] = []
    monkeypatch.setattr(
        "sase.agent.staged_handoff.discard_staged_handoff",
        lambda artifacts_dir: discarded.append(artifacts_dir),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.cancel_incident",
        lambda incident_id, reason: cancelled.append(f"{incident_id}:{reason}"),
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._escalation_actions._artifacts_dir",
        lambda agent: f"/tmp/artifacts/{agent.agent_name}",
    )
    predecessor = _agent(name="demo")
    app = _app([predecessor])
    stop_escalation(
        app,
        predecessor,
        _incident(state="reserved", successor=None, predecessor="demo"),
    )
    assert app.killed == []
    assert discarded == ["/tmp/artifacts/demo"]
    assert cancelled == ["inc-1:escalation stopped"]
    assert app.notifies == [("Aborted the reserved escalation", "information")]


def test_stop_reserved_does_not_claim_an_abort_that_failed(monkeypatch: Any) -> None:
    cancelled: list[str] = []
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.cancel_incident",
        lambda incident_id, reason: cancelled.append(f"{incident_id}:{reason}"),
    )
    agent = _agent(name="bystander")
    app = _app([agent])
    stop_escalation(
        app,
        agent,
        _incident(state="reserved", successor=None, predecessor="gone"),
    )
    assert cancelled == []
    assert app.notifies == [
        (
            "Could not abort the reserved handoff; predecessor artifacts are missing",
            "warning",
        )
    ]


def test_ask_now_cancels_publishes_and_stops_successor(monkeypatch: Any) -> None:
    cancelled: list[tuple[str, str]] = []
    published: list[Any] = []
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.cancel_incident",
        lambda incident_id, reason: cancelled.append((incident_id, reason)),
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._escalation_actions._publish_withheld_gate",
        lambda incident, predecessor: published.append((incident, predecessor)),
    )
    successor = _agent()
    predecessor = _agent(name="demo")
    app = _app([successor, predecessor])
    ask_now_escalation(app, successor, _incident())
    assert cancelled == [("inc-1", "ask now")]
    assert published[0][1] is predecessor
    assert app.killed == [successor]
    assert app.notifies == [("Published the withheld gate", "information")]
    assert app.refreshes == ["escalation-ask-now"]


def test_ask_now_publishes_questions_and_plan(monkeypatch: Any) -> None:
    published: list[Any] = []
    monkeypatch.setattr(
        "sase.agent.escalation_publish.publish_withheld_boundary",
        lambda incident, *, headline, now, origin_artifacts_dir=None, **kwargs: (
            published.append(
                {
                    "incident": incident,
                    "headline": headline,
                    "origin": origin_artifacts_dir,
                }
            )
            or PublishedBoundary(kind="question", gate_id="gate-1")
        ),
    )
    from sase.ace.tui.actions.agents._escalation_actions import (
        _publish_withheld_gate,
    )

    predecessor = _agent(name="demo")
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._escalation_actions._artifacts_dir",
        lambda agent: f"/tmp/artifacts/{agent.agent_name}",
    )
    _publish_withheld_gate(_incident(), predecessor=predecessor)
    assert published[0]["headline"] == "escalation stopped"
    assert published[0]["incident"]["incident_id"] == "inc-1"
    assert published[0]["origin"] == "/tmp/artifacts/demo"

    published.clear()
    _publish_withheld_gate(
        _incident(
            trigger="tale_plan",
            payload={"plan_path": "/tmp/plan.md", "plan_tier": "tale"},
        ),
        predecessor=predecessor,
    )
    assert published[0]["incident"]["trigger"] == "tale_plan"
    assert published[0]["incident"]["payload"]["plan_path"] == "/tmp/plan.md"


def test_viewing_the_panel_does_not_mutate(monkeypatch: Any) -> None:
    cancelled: list[str] = []
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.cancel_incident",
        lambda incident_id, reason: cancelled.append(f"{incident_id}:{reason}"),
    )
    agent = _agent()
    agent.escalation_incident = _incident()
    app = _app([agent])
    open_escalation_panel(app, agent)
    assert len(app.screens) == 1
    modal, callback = app.screens[0]
    assert isinstance(modal, AgentActionChooserModal)
    assert modal.key_to_index == {"s": 0, "a": 1}
    assert modal.primary_label == "Ask now"
    assert app.killed == []
    assert cancelled == []
    callback(None)
    assert app.killed == []
    assert cancelled == []
    assert "viewing does not launch or change anything" in (
        modal._section_subtitles.get("escalation") or ""
    )


def test_escalation_choices_use_stop_and_ask_now_hotkeys() -> None:
    launched = _choices(_incident())
    reserved = _choices(_incident(state="reserved", successor=None))
    assert [choice.result for choice in launched] == [RESULT_STOP, RESULT_ASK_NOW]
    assert launched[0].hotkey == "s"
    assert launched[1].hotkey == "a"
    assert "stop the successor" in (launched[0].detail or "")
    assert "abort the reserved pipe" in (reserved[0].detail or "")
