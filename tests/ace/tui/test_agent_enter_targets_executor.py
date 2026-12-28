"""Executor coverage for Enter-on-agent targets."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from ._agent_enter_targets_helpers import (
    _EnterApp,
    _gate_row,
    _matching_action_data,
    _notification,
    _remote_agent,
)
from ._agent_unread_helpers import make_agent


def test_executor_runs_patch_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = make_agent(name="demo", raw_suffix="20260918010101")
    app = _EnterApp(agents=[agent])
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_navigation.navigate_to_patch_tab",
        lambda app_arg, patch_name, project_file: (
            calls.append((patch_name, project_file)) or True
        ),
    )
    resolution = app._agent_enter_resolution(agent)
    assert resolution.primary is not None and resolution.primary.kind == "patch"
    app._run_agent_enter_target(resolution.primary, agent_identity=agent.identity)
    assert calls == [("demo", agent.project_file)]


@pytest.mark.parametrize("paused", [True, False])
def test_enter_on_local_hijacked_agent_opens_recovery_panel(
    monkeypatch: pytest.MonkeyPatch,
    paused: bool,
) -> None:
    agent = make_agent(
        name="held-agent", status="HIJACKED", raw_suffix="20260918010101"
    )
    agent.paused_for_reboot = paused
    agent.hijack_id = "h-123"
    app = _EnterApp(agents=[agent])
    opened: list[Agent] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._hijack_recovery_panel.open_hijack_recovery_panel",
        lambda _app, row: opened.append(row),
    )

    resolution = app._agent_enter_resolution(agent)
    [target] = resolution.targets
    assert target.kind == "hijack"
    assert target.key == "hijack:h-123"
    assert target.badge == ("⏻ PAUSED · reboot" if paused else "HIJACKED")
    app._run_agent_enter_target(target, agent_identity=agent.identity)

    assert opened == [agent]


def test_enter_on_escalated_agent_opens_withheld_panel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = make_agent(name="esc-agent", raw_suffix="20260918010101")
    agent.escalation_incident = {
        "incident_id": "inc-1",
        "state": "launched",
        "trigger": "question",
        "to_rung": "@xlarge",
        "payload": {"questions_json": [{"question": "Ship it?"}]},
    }
    app = _EnterApp(agents=[agent])
    opened: list[Agent] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._escalation_panel.open_escalation_panel",
        lambda _app, row: opened.append(row),
    )

    resolution = app._agent_enter_resolution(agent)
    [target] = resolution.targets
    assert target.kind == "escalation"
    assert target.label == "View withheld questions"
    assert target.badge == "ESCALATED"
    app._run_agent_enter_target(target, agent_identity=agent.identity)

    assert opened == [agent]


def test_enter_on_voluntary_escalation_labels_payload() -> None:
    agent = make_agent(name="esc-agent", raw_suffix="20260918010101")
    agent.escalation_incident = {
        "incident_id": "inc-v",
        "state": "launched",
        "trigger": "voluntary",
        "to_rung": "@xlarge",
        "payload": {},
    }
    app = _EnterApp(agents=[agent])
    [target] = app._agent_enter_resolution(agent).targets
    assert target.kind == "escalation"
    assert target.label == "View escalation"

    agent.escalation_incident["payload"] = {
        "questions_json": [{"question": "Ship it?"}]
    }
    [questions] = app._agent_enter_resolution(agent).targets
    assert questions.label == "View withheld questions"

    agent.escalation_incident["payload"] = {
        "plan_path": "/tmp/plan.md",
        "plan_tier": "tale",
    }
    [plan] = app._agent_enter_resolution(agent).targets
    assert plan.label == "View withheld plan"


def test_enter_on_hijacked_agent_wins_over_escalation() -> None:
    agent = make_agent(
        name="held-agent", status="HIJACKED", raw_suffix="20260918010101"
    )
    agent.hijack_id = "h-123"
    agent.escalation_incident = {
        "incident_id": "inc-1",
        "state": "launched",
        "trigger": "question",
        "to_rung": "@xlarge",
    }
    app = _EnterApp(agents=[agent])
    [target] = app._agent_enter_resolution(agent).targets
    assert target.kind == "hijack"


def test_enter_on_collapsed_session_opens_occupying_monitor_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = make_agent(
        name="session", status="HIJACKED", raw_suffix="20260918010101"
    )
    container.hijack_id = "h-mon-1"
    container.hijack_record = {
        "hijack_id": "h-mon-1",
        "scope": "monitor",
        "revision": 2,
        "state": "held",
        "workspace_num": 7,
        "workspace_dir": "/tmp/project_7",
    }
    app = _EnterApp(agents=[container])
    opened: list[Agent] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._hijack_recovery_panel.open_hijack_recovery_panel",
        lambda _app, row: opened.append(row),
    )

    resolution = app._agent_enter_resolution(container)
    [target] = resolution.targets
    assert target.kind == "hijack"
    app._run_agent_enter_target(target, agent_identity=container.identity)

    assert opened == [container]


def test_enter_on_remote_hijacked_agent_shows_host_command() -> None:
    agent = make_agent(
        name="remote-held", status="HIJACKED", raw_suffix="20260918010101"
    )
    agent.fleet_origin_alias = "athena"
    app = _EnterApp(agents=[agent])

    resolution = app._agent_enter_resolution(agent)
    [target] = resolution.targets
    app._run_agent_enter_target(target, agent_identity=agent.identity)

    assert app.notifies == [
        (
            "Agent runs on athena; run `sase agent recover remote-held` there",
            "information",
        )
    ]


def test_executor_dispatches_snapshot_hit_and_refreshes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _gate_row("010101", notification_id="n-sudo")
    notification = _notification(
        "n-sudo", "SudoRequest", action_data=_matching_action_data(agent)
    )
    app = _EnterApp(notifications=[notification], agents=[agent])
    dispatched: list[str] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_dispatch.open_notification_action",
        lambda app_arg, note: dispatched.append(note.id) or True,
    )
    resolution = app._agent_enter_resolution(agent)
    assert resolution.primary is not None
    app._run_agent_enter_target(resolution.primary, agent_identity=agent.identity)
    assert dispatched == ["n-sudo"]
    assert app.refreshes == 1


def test_executor_miss_without_notification_id_toasts() -> None:
    agent = _gate_row("010101", gate_id="abcdef123456")
    app = _EnterApp(agents=[agent])
    resolution = app._agent_enter_resolution(agent)
    assert resolution.primary is not None
    app._run_agent_enter_target(resolution.primary, agent_identity=agent.identity)
    assert app.notifies == [("Gate abcdef is no longer pending", "warning")]


def test_executor_question_marker_paths() -> None:
    agent = make_agent(name="q", status="QUESTION", raw_suffix="20260918010101")
    app = _EnterApp(agents=[agent])
    resolution = app._agent_enter_resolution(agent)
    marker = next(t for t in resolution.targets if t.source == "question_marker")
    app._run_agent_enter_target(marker, agent_identity=agent.identity)
    assert app.marker_calls == [agent]
    assert app.notifies == []

    app.marker_result = False
    app._run_agent_enter_target(marker, agent_identity=agent.identity)
    assert app.notifies == [("No pending question found for this agent", "warning")]


def test_executor_hitl_and_remote_branches() -> None:
    hitl_agent = make_agent(
        name="wf", status="WAITING INPUT", raw_suffix="20260918010101"
    )
    remote_agent = _remote_agent(pending=True)
    app = _EnterApp(agents=[hitl_agent, remote_agent])

    hitl_resolution = app._agent_enter_resolution(hitl_agent)
    hitl = next(t for t in hitl_resolution.targets if t.source == "workflow_hitl")
    app._run_agent_enter_target(hitl, agent_identity=hitl_agent.identity)
    assert app.hitls == [hitl_agent]

    remote_resolution = app._agent_enter_resolution(remote_agent)
    [remote_target] = remote_resolution.targets
    app._run_agent_enter_target(remote_target, agent_identity=remote_agent.identity)
    assert app.remotes == [remote_agent]


def test_executor_gone_agent_toasts() -> None:
    agent = make_agent(name="q", status="QUESTION", raw_suffix="20260918010101")
    app = _EnterApp(agents=[])
    resolution = app._agent_enter_resolution(agent)
    marker = next(t for t in resolution.targets if t.source == "question_marker")
    app._run_agent_enter_target(marker, agent_identity=agent.identity)
    assert app.notifies == [("Agent is no longer visible", "warning")]


async def test_executor_off_thread_detail_fallback_dispatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _gate_row("010101", notification_id="n-missing")
    app = _EnterApp(agents=[agent])
    loaded = _notification("n-missing", "SudoRequest")
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_provider.read_notification_detail_for_tui",
        lambda notification_id: SimpleNamespace(
            value=SimpleNamespace(notification=loaded)
        ),
    )
    dispatched: list[str] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_dispatch.open_notification_action",
        lambda app_arg, note: dispatched.append(note.id) or True,
    )
    resolution = app._agent_enter_resolution(agent)
    assert resolution.primary is not None
    app._run_agent_enter_target(resolution.primary, agent_identity=agent.identity)
    [task] = list(app._agent_enter_async_tasks)
    await task
    await asyncio.sleep(0)
    assert dispatched == ["n-missing"]
    assert app.refreshes == 1


async def test_executor_revalidation_toast_when_target_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _gate_row("010101", notification_id="n-missing")
    app = _EnterApp(agents=[agent])
    loaded = _notification("n-missing", "SudoRequest")
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_provider.read_notification_detail_for_tui",
        lambda notification_id: SimpleNamespace(
            value=SimpleNamespace(notification=loaded)
        ),
    )
    dispatched: list[str] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_dispatch.open_notification_action",
        lambda app_arg, note: dispatched.append(note.id) or True,
    )
    resolution = app._agent_enter_resolution(agent)
    assert resolution.primary is not None
    app._run_agent_enter_target(resolution.primary, agent_identity=agent.identity)
    # The gate settles while the detail read is in flight.
    agent.gate_state = "answered"
    agent.stop_time = datetime(2026, 9, 18, 13, 0, 0)
    [task] = list(app._agent_enter_async_tasks)
    await task
    await asyncio.sleep(0)
    assert dispatched == []
    assert ("Gate gate-a is no longer pending", "warning") in app.notifies


async def test_executor_load_failure_toast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _gate_row("010101", gate_id="abcdef123456", notification_id="n-missing")
    app = _EnterApp(agents=[agent])

    def _fail(notification_id: str) -> Any:
        raise FileNotFoundError("gone")

    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_provider.read_notification_detail_for_tui",
        _fail,
    )
    resolution = app._agent_enter_resolution(agent)
    assert resolution.primary is not None
    app._run_agent_enter_target(resolution.primary, agent_identity=agent.identity)
    [task] = list(app._agent_enter_async_tasks)
    await task
    await asyncio.sleep(0)
    assert app.notifies == [
        ("Couldn't load gate abcdef; try: sase gate show abcdef", "warning")
    ]


def test_ensure_snapshot_short_circuits_when_cached() -> None:
    app = _EnterApp()
    calls: list[str] = []
    app._ensure_agent_enter_snapshot(lambda: calls.append("then"))
    assert calls == ["then"]
    assert app.stored_snapshots == []


async def test_ensure_snapshot_reads_off_pump_once() -> None:
    app = _EnterApp()
    app._notification_snapshot_cache = None
    snapshot = SimpleNamespace(notifications=[])
    app._read_notification_snapshot_from_provider = lambda **kwargs: snapshot  # type: ignore[method-assign]
    calls: list[str] = []
    app._ensure_agent_enter_snapshot(lambda: calls.append("then"))
    [task] = list(app._agent_enter_async_tasks)
    await task
    await asyncio.sleep(0)
    assert calls == ["then"]
    assert app.stored_snapshots == [snapshot]
