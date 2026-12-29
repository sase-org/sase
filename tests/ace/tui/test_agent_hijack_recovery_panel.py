"""Agent Hijack recovery-panel choices and durable actions."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import App

from sase.ace.testing.wait import wait_for
from sase.ace.tui.actions.agents import (
    _hijack_recovery_panel as panel,
    _hijack_recovery_panel_impl as panel_helpers,
    _hijack_recovery_preview as preview_helpers,
)
from sase.ace.tui.actions.agent_durable import submit_agent_recovery
from sase.ace.tui.actions.agents._hijack_recovery_actions import submit_recovery_action
from sase.ace.tui.actions.agents._hijack_recovery_reboot import (
    pause_wording,
    reboot_pause,
)
from sase.ace.tui.modals.agent_action_chooser_modal import AgentActionChooserModal
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets import reboot_line

from ._reboot_fixtures import NOW, status, summary


def _agent(
    *, state: str = "held", expired: bool = False, scope: str | None = None
) -> Agent:
    record: dict[str, Any] = {
        "hijack_id": "h-123",
        "agent_name": "sase-demo.1",
        "artifacts_dir": "/tmp/agent-artifacts",
        "revision": 4,
        "state": state,
        "workspace_num": 4,
        "workspace_dir": "/tmp/project_4",
        "model_alias": "large",
        "provider": "claude",
        "model": "opus",
        "effort": "high",
        "run_duration_seconds": 2820,
        "last_tool": "Bash just check",
        "last_tool_age_seconds": 1320,
        "repo_diffs": [
            {
                "repo": "/tmp/project_4",
                "files_changed": 5,
                "insertions": 212,
                "deletions": 31,
            }
        ],
        "snapshots": [{"repo": "/tmp/project_4", "reference": "snapshot-123"}],
    }
    if scope is not None:
        record["scope"] = scope
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="feature",
        project_file="/tmp/project.sase",
        status="HIJACKED",
        start_time=datetime(2026, 11, 3, 10, 0, 0),
        workspace_num=4,
        workspace_dir="/tmp/project_4",
        raw_suffix="20261103100000",
        agent_name="sase-demo.1",
        llm_provider="claude",
        model="opus",
        hijack_id="h-123",
        hijack_expired=expired,
        hijack_record=record,
    )
    return agent


class _App:
    def __init__(self) -> None:
        self.notifications: list[tuple[str, str]] = []
        self.submissions: list[dict[str, Any]] = []

    def _resolve_agent_cl_name(self, _agent: Agent) -> str:
        return "feature"

    def _find_agent_enter_patch_summary(self, _patch_name: str) -> None:
        return None

    def _submit_durable_proc(self, *args: Any, **kwargs: Any) -> object:
        self.submissions.append({"args": args, **kwargs})
        return object()

    def notify(self, message: str, *, severity: str = "information") -> None:
        self.notifications.append((message, severity))


def test_panel_choices_are_grouped_and_patch_is_last() -> None:
    agent = _agent()
    app = _App()

    choices = panel_helpers._initial_choices(app, agent, agent.hijack_record or {})

    assert [choice.hotkey for choice in choices] == [
        "u",
        "c",
        "i",
        "r",
        "e",
        "v",
        "t",
        "d",
        "p",
    ]
    assert [choice.section for choice in choices] == [
        "hijack_keep",
        "hijack_keep",
        "hijack_keep",
        "hijack_fresh",
        "hijack_fresh",
        "hijack_other",
        "hijack_other",
        "hijack_other",
        "patch",
    ]
    assert all(choice.pending for choice in choices if choice.hotkey in {"u", "c", "r"})
    assert choices[-1].result == "patch:feature"
    assert choices[-1].action_target == "feature"


def test_expired_panel_has_release_actions_without_keep_work_primary() -> None:
    agent = _agent(state="expired", expired=True)
    choices = panel_helpers._initial_choices(_App(), agent, agent.hijack_record or {})

    hotkeys = {choice.hotkey for choice in choices}
    assert hotkeys == {"r", "e", "v", "t", "d", "p"}
    assert all(choice.section != "hijack_keep" for choice in choices)
    assert panel_helpers._title_badge(agent, agent.hijack_record or {}).endswith(
        "released"
    )


def test_preview_updates_target_and_disabled_reasons() -> None:
    agent = _agent()
    choices = panel_helpers._initial_choices(_App(), agent, agent.hijack_record or {})
    actions = {
        "escalate": SimpleNamespace(
            label="Switch",
            detail="already @xlarge",
            target="codex/gpt-6.1-sol@xhigh",
            available=False,
            reason="no different model available",
        ),
        "continue": SimpleNamespace(
            label="Continue",
            detail="same model",
            target="claude/opus@high",
            available=True,
            reason=None,
        ),
    }
    preview = SimpleNamespace(state="held", action=lambda name: actions.get(name))

    updated = preview_helpers._apply_preview(choices, preview)

    assert updated[0].glyph == "↔"
    assert updated[0].disabled_reason == "no different model available"
    assert updated[1].action_target == "claude/opus@high"
    assert not updated[1].pending


def test_cached_preview_is_keyed_by_hijack_revision(monkeypatch: Any) -> None:
    record = {"hijack_id": "h-cache", "revision": 9}
    preview = object()
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "sase.agent.hijack.preview.hijack_recovery_preview",
        lambda current: calls.append(current) or preview,
    )

    assert preview_helpers._cached_preview_for_record(record) is preview
    assert preview_helpers._cached_preview_for_record(record) is preview
    assert len(calls) == 1


def test_recovery_action_submission_pins_revision_and_model() -> None:
    app = _App()
    submit_agent_recovery(
        app,
        name="sase-demo.1",
        hijack_id="h-123",
        expected_revision=4,
        action="escalate",
        model="claude/opus@xhigh",
        cl_name="feature",
        project_file="/tmp/project.sase",
        display_name="Recover sase-demo.1",
    )

    [submission] = app.submissions
    assert submission["operation"] == "agent.persist-recover"
    assert submission["request"] == {
        "name": "sase-demo.1",
        "expected_hijack_id": "h-123",
        "expected_revision": 4,
        "action": "escalate",
        "model": "claude/opus@xhigh",
    }
    assert submission["concurrency_keys"] == ("agent-hijack-recovery:h-123",)


def test_monitor_choices_show_rerun_without_llm_actions() -> None:
    agent = _agent(scope="monitor")
    choices = panel_helpers._initial_choices(_App(), agent, agent.hijack_record or {})

    assert [choice.hotkey for choice in choices] == ["u", "c", "r", "v", "t", "d", "p"]
    assert [choice.section for choice in choices] == [
        "hijack_keep",
        "hijack_keep",
        "hijack_keep",
        "hijack_other",
        "hijack_other",
        "hijack_other",
        "patch",
    ]
    results = {choice.result for choice in choices}
    assert "hijack:rerun" in results
    assert not results & {"hijack:restart", "hijack:edit", "hijack:instruct"}
    assert all(choice.pending for choice in choices if choice.hotkey in {"u", "c", "r"})


def test_monitor_expired_choices_keep_view_shell_dismiss() -> None:
    agent = _agent(state="expired", expired=True, scope="monitor")
    choices = panel_helpers._initial_choices(_App(), agent, agent.hijack_record or {})

    hotkeys = {choice.hotkey for choice in choices}
    assert hotkeys == {"v", "t", "d", "p"}
    assert all(choice.section != "hijack_keep" for choice in choices)


def test_monitor_resolving_disables_dismiss_before_preview() -> None:
    agent = _agent(state="resolving", scope="monitor")
    choices = panel_helpers._initial_choices(_App(), agent, agent.hijack_record or {})

    dismiss = next(choice for choice in choices if choice.hotkey == "d")
    assert dismiss.disabled_reason == "already being resolved"


def _monitor_preview(
    *,
    followup_available: bool = True,
    rerun_available: bool = True,
) -> Any:
    followup_reason = (
        None
        if followup_available
        else "recorded monitor follow-up is missing; cannot Continue or Escalate"
    )
    rerun_reason = (
        None
        if rerun_available
        else "monitor command is unavailable; cannot Re-run command"
    )
    actions = {
        "escalate": SimpleNamespace(
            label="Escalate",
            detail="@large → @xlarge · claude/opus@xhigh",
            target="claude/opus@xhigh",
            available=followup_available,
            reason=followup_reason,
        ),
        "continue": SimpleNamespace(
            label="Continue",
            detail="same model · claude/opus@high",
            target="claude/opus@high",
            available=followup_available,
            reason=followup_reason,
        ),
        "rerun": SimpleNamespace(
            label="Re-run command",
            detail="same command in the held workspace",
            target=None,
            available=rerun_available,
            reason=rerun_reason,
        ),
        "view": SimpleNamespace(
            label="View",
            detail="open the recovery snapshot",
            target=None,
            available=True,
            reason=None,
        ),
        "shell": SimpleNamespace(
            label="Shell",
            detail="open a shell in the held workspace",
            target=None,
            available=True,
            reason=None,
        ),
        "dismiss": SimpleNamespace(
            label="Dismiss",
            detail="snapshot first, then workspace released",
            target=None,
            available=True,
            reason=None,
        ),
    }
    return SimpleNamespace(state="held", action=lambda name: actions.get(name))


def test_monitor_preview_disables_followup_but_keeps_rerun() -> None:
    agent = _agent(scope="monitor")
    choices = panel_helpers._initial_choices(_App(), agent, agent.hijack_record or {})

    updated = preview_helpers._apply_preview(
        choices, _monitor_preview(followup_available=False)
    )
    by_hotkey = {choice.hotkey: choice for choice in updated}

    assert (
        by_hotkey["u"].disabled_reason
        == "recorded monitor follow-up is missing; cannot Continue or Escalate"
    )
    assert (
        by_hotkey["c"].disabled_reason
        == "recorded monitor follow-up is missing; cannot Continue or Escalate"
    )
    assert by_hotkey["r"].disabled_reason is None
    assert by_hotkey["r"].label == "Re-run command"
    assert not by_hotkey["r"].pending


def test_monitor_preview_disables_rerun_without_command() -> None:
    agent = _agent(scope="monitor")
    choices = panel_helpers._initial_choices(_App(), agent, agent.hijack_record or {})

    updated = preview_helpers._apply_preview(
        choices, _monitor_preview(rerun_available=False)
    )
    rerun = next(choice for choice in updated if choice.hotkey == "r")

    assert (
        rerun.disabled_reason == "monitor command is unavailable; cannot Re-run command"
    )


def test_monitor_preview_preserves_escalate_switch_label() -> None:
    agent = _agent(scope="monitor")
    choices = panel_helpers._initial_choices(_App(), agent, agent.hijack_record or {})
    actions = {
        "escalate": SimpleNamespace(
            label="Switch",
            detail="already @xlarge",
            target="codex/gpt-6.1-sol@xhigh",
            available=True,
            reason=None,
        ),
        "continue": SimpleNamespace(
            label="Continue",
            detail="same model",
            target="claude/opus@high",
            available=True,
            reason=None,
        ),
    }
    preview = SimpleNamespace(state="held", action=lambda name: actions.get(name))

    updated = preview_helpers._apply_preview(choices, preview)
    escalate = next(choice for choice in updated if choice.hotkey == "u")

    assert escalate.glyph == "↔"
    assert escalate.label == "Switch"


def test_monitor_rerun_routes_through_durable_recovery(
    monkeypatch: Any,
) -> None:
    agent = _agent(scope="monitor")
    submitted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agent_durable.submit_agent_recovery",
        lambda _app, **kwargs: submitted.append(kwargs) or True,
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._hijack_recovery_panel_impl.agent_by_identity",
        lambda _app, _identity: agent,
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._roster_generation.notify_roster_status_mutation",
        lambda _app: None,
    )

    captured: dict[str, Any] = {}

    class _FakeModal:
        def __init__(self, choices: Any, **_kwargs: Any) -> None:
            self.choices = choices
            self.is_mounted = False
            self.selected_index = 0

        def update_choices(self, choices: Any, **_kwargs: Any) -> None:
            self.choices = choices

        def update_header(self, _header: Any) -> None:
            pass

    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._hijack_recovery_panel_impl.AgentActionChooserModal",
        _FakeModal,
    )

    app = _App()
    app._agents_with_children = [agent]  # type: ignore[attr-defined]
    app._refresh_agents_display = lambda **_kwargs: None  # type: ignore[attr-defined]
    app.push_screen = lambda modal, callback: captured.update(  # type: ignore[attr-defined]
        modal=modal, callback=callback
    )

    panel.open_hijack_recovery_panel(app, agent)
    captured["callback"]("hijack:rerun")

    assert [item["action"] for item in submitted] == ["rerun"]
    assert submitted[0]["hijack_id"] == "h-123"
    assert submitted[0]["expected_revision"] == 4
    assert submitted[0]["model"] is None


def test_monitor_restart_choice_is_refused(monkeypatch: Any) -> None:
    agent = _agent(scope="monitor")
    submitted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agent_durable.submit_agent_recovery",
        lambda _app, **kwargs: submitted.append(kwargs) or True,
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._hijack_recovery_panel_impl.agent_by_identity",
        lambda _app, _identity: agent,
    )

    captured: dict[str, Any] = {}

    class _FakeModal:
        def __init__(self, choices: Any, **_kwargs: Any) -> None:
            self.choices = choices
            self.is_mounted = False
            self.selected_index = 0

        def update_choices(self, choices: Any, **_kwargs: Any) -> None:
            self.choices = choices

        def update_header(self, _header: Any) -> None:
            pass

    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._hijack_recovery_panel_impl.AgentActionChooserModal",
        _FakeModal,
    )

    app = _App()
    app.push_screen = lambda modal, callback: captured.update(  # type: ignore[attr-defined]
        modal=modal, callback=callback
    )

    panel.open_hijack_recovery_panel(app, agent)
    captured["callback"]("hijack:restart")

    assert submitted == []
    assert any(
        "unavailable for monitor recovery" in message
        for message, _severity in app.notifications
    )


def test_x_dismiss_uses_snapshot_gated_recovery_proc(
    monkeypatch: Any,
) -> None:
    agent = _agent()
    app = _App()
    app._agents_with_children = [agent]
    app._refresh_agents_display = lambda **_kwargs: None
    submitted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._roster_generation.notify_roster_status_mutation",
        lambda _app: None,
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agent_durable.submit_agent_recovery",
        lambda _app, **kwargs: submitted.append(kwargs) or True,
    )

    assert panel.dismiss_hijacked_agent(app, agent)
    assert agent.hijack_overlay == "recovering"
    assert submitted[0]["action"] == "dismiss"
    assert submitted[0]["expected_revision"] == 4
    assert submitted[0]["hijack_id"] == "h-123"


# --- A restart paused the agent ----------------------------------------------


def _reboot_agent(**record: Any) -> Agent:
    agent = _agent()
    assert agent.hijack_record is not None
    agent.hijack_record.update(origin="reboot", restart_id="boot-b", **record)
    # The row status can be older than the record.
    agent.paused_for_reboot = False
    return agent


def _reboot_app(monkeypatch: Any, **status_fields: Any) -> _App:
    monkeypatch.setattr(reboot_line, "local_now", lambda: NOW)
    app = _App()
    row = replace(
        status(
            "sase-demo.1", "paused", "was cut off", action="resume", command="resume"
        ),
        **status_fields,
    )
    view = summary("settled", row)
    app._reboot_summary = replace(  # type: ignore[attr-defined]
        view, rows=(("/tmp/agent-artifacts", row),)
    )
    return app


def _modal(app: _App, agent: Agent) -> AgentActionChooserModal:
    record = dict(agent.hijack_record or {})
    return panel_helpers._recovery_modal(app, agent, record, reboot_pause(app, record))


def _selected(modal: AgentActionChooserModal) -> str | None:
    index = modal.selected_index
    return None if index is None else modal.choices[index].label


def _all_text(modal: AgentActionChooserModal) -> str:
    parts = [modal._title_text, modal._title_badge or "", str(modal._header)]
    parts += [choice.detail or "" for choice in modal.choices]
    return "\n".join(parts)


def test_reboot_pause_suggests_continue_and_says_why(monkeypatch: Any) -> None:
    modal = _modal(_reboot_app(monkeypatch), _reboot_agent())
    assert modal._title_text == "⏻ Continue sase-demo.1"
    assert modal._title_badge == "⏻ PAUSED · reboot · ws #4"
    text = _all_text(modal)
    assert "athena restarted at 10:37 while this agent was working." in text
    assert "stays paused" in text and "hijack" not in text.lower()
    assert _selected(modal) == "Continue" and modal.primary_label == "Continue"
    # Every way out is still there.
    assert [c.hotkey for c in modal.choices] == list("ucirevtdp")


@pytest.mark.parametrize(
    ("fields", "warning"),
    [
        ({"finishing": True}, "Check for an unfinished commit"),
        ({"save_state": "failed", "save_reason": "disk full"}, "disk full"),
    ],
)
def test_a_warning_is_shown_and_nothing_is_suggested(
    monkeypatch: Any, fields: dict[str, Any], warning: str
) -> None:
    modal = _modal(_reboot_app(monkeypatch, **fields), _reboot_agent())
    assert warning in str(modal._header)
    assert _selected(modal) is None
    assert modal.guidance_text == "Esc decide later · or press a key"


def test_without_the_restart_record_nothing_is_suggested(monkeypatch: Any) -> None:
    agent = _reboot_agent(save_result={"state": "failed", "reason": "disk full"})
    modal = _modal(_App(), agent)
    assert "paused for an earlier restart of this machine" in str(modal._header)
    assert "disk full" in str(modal._header)
    assert _selected(modal) is None and modal._title_text.startswith("⏻ Continue")


def test_called_off_and_older_restarts_are_told_apart(monkeypatch: Any) -> None:
    app = _reboot_app(monkeypatch)
    view = app._reboot_summary  # type: ignore[attr-defined]
    app._reboot_summary = replace(view, kind="called_off")  # type: ignore[attr-defined]
    assert "for a reboot of athena that was called off" in str(
        _modal(app, _reboot_agent())._header
    )
    app._reboot_summary = replace(view, restart_id="boot-c")  # type: ignore[attr-defined]
    assert "for an earlier restart of athena" in str(
        _modal(app, _reboot_agent())._header
    )


def test_a_released_reboot_pause_has_nothing_to_continue(monkeypatch: Any) -> None:
    modal = _modal(_reboot_app(monkeypatch), _reboot_agent(state="expired"))
    assert modal._title_text == "⏻ Recover sase-demo.1"
    assert _selected(modal) is None


def test_personal_and_unclear_hijacks_look_as_before(monkeypatch: Any) -> None:
    app = _reboot_app(monkeypatch)
    for origin in (
        {},
        {"origin": "person"},
        {"origin": "reboot"},  # It does not name a restart.
        {"origin": "person", "restart_id": "boot-b"},
    ):
        agent = _agent()
        assert agent.hijack_record is not None
        agent.hijack_record.update(origin, hijacked_at="2026-05-09T10:00:00+00:00")
        modal = _modal(app, agent)
        assert modal._title_text == "⏏ Recover sase-demo.1"
        assert modal._title_badge == "HIJACKED · ws #4"
        assert _selected(modal) == "Escalate" and modal.primary_label == "Escalate"
        text = _all_text(modal)
        assert "stays hijacked" in text and "hijacked " in str(modal._header)
        assert "restarted" not in text


@pytest.mark.parametrize("warned", [False, True])
async def test_enter_follows_the_suggestion(monkeypatch: Any, warned: bool) -> None:
    """The preview arrives later and must not suggest something else."""
    preview = SimpleNamespace(
        state="held",
        header={"model_display": "claude/opus@high", "hijacked_ago": "3m ago"},
        action=lambda name: (
            SimpleNamespace(
                label=name.title(),
                detail="",
                target="claude/opus@high",
                available=True,
                reason=None,
            )
            if name in {"escalate", "continue"}
            else None
        ),
    )
    monkeypatch.setattr(
        preview_helpers, "_cached_preview_for_record", lambda record: preview
    )
    host = _reboot_app(monkeypatch, finishing=warned)
    record = dict(_reboot_agent().hijack_record or {})
    pause = reboot_pause(host, record)
    modal = panel_helpers._recovery_modal(host, _reboot_agent(), record, pause)
    modal._arm_delay_seconds = 0.0
    chosen: list[str | None] = []
    app: App[None] = App()
    async with app.run_test() as pilot:
        app.push_screen(modal, chosen.append)
        await pilot.pause()
        preview_helpers.schedule_preview(app, modal, record, pause)
        await wait_for(pilot, lambda: not modal.choices[1].pending)
        header = str(modal._header)
        assert "paused 3m ago" in header and "athena restarted" in header
        assert ("unfinished commit" in header) == warned
        await pilot.press("enter")
        await pilot.pause()
        assert chosen == ([] if warned else ["hijack:continue"])
        if warned:
            await pilot.press("j", "j", "enter")
            await pilot.pause()
            assert chosen == ["hijack:continue"]


def test_toasts_keep_the_words_of_whoever_stopped_the_agent() -> None:
    reboot = {"origin": "reboot", "restart_id": "boot-b"}
    for text, expected in (
        ("The hijack was already resolved.", "The pause was already resolved."),
        ("Hijack recovery did not complete.", "Pause recovery did not complete."),
        ("No prompt; stays hijacked", "No prompt; stays paused"),
        ("Started fix-hijack--2 in place", "Started fix-hijack--2 in place"),
    ):
        assert pause_wording(text, reboot) == expected
        assert pause_wording(text, {"origin": "person"}) == text


def test_completion_toast_of_a_reboot_pause(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._roster_generation.notify_roster_status_mutation",
        lambda _app: None,
    )
    app = _App()
    agent = _reboot_agent()
    record = dict(agent.hijack_record or {})
    assert submit_recovery_action(app, agent, record, action="continue")
    app.submissions[0]["on_complete"](
        SimpleNamespace(
            success=False, payload=None, message="Hijack recovery did not complete."
        )
    )
    assert app.notifications == [("Pause recovery did not complete.", "error")]
