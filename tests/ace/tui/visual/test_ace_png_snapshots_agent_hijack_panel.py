"""80×24 PNG snapshots for the Agent Hijack recovery panel."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

from rich.text import Text

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.actions.agents import (
    _hijack_pending_panel as pending_panel,
    _hijack_recovery_panel_impl as panel_helpers,
    _hijack_recovery_preview as preview_helpers,
)
from sase.ace.tui.actions.agents._hijack_recovery_reboot import reboot_pause
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.modals.agent_action_chooser_modal import AgentActionChooserModal
from sase.ace.tui.widgets import reboot_line
from tests.ace.tui._reboot_fixtures import NOW, status, summary
from tests.ace.tui.visual._ace_png_snapshot_helpers import wait_for_visual_idle
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _svg_text(page: Any) -> str:
    root = ElementTree.fromstring(page.export_svg(title="recovery panel assertion"))
    return "\n".join(
        "".join(element.itertext())
        for element in root.iter()
        if element.tag.rsplit("}", 1)[-1] == "text"
    ).replace("\xa0", " ")


def _record(*, state: str = "held") -> dict[str, Any]:
    return {
        "hijack_id": "visual-hijack-1",
        "agent_name": "visual-recovery",
        "artifacts_dir": "/workspace/artifacts/visual-recovery",
        "revision": 3,
        "state": state,
        "workspace_num": 4,
        "workspace_dir": "/workspace/project_4",
        "model_alias": "large",
        "provider": "claude",
        "model": "opus",
        "effort": "high",
        "run_duration_seconds": 2820,
        "last_tool": "Bash just check",
        "last_tool_age_seconds": 1320,
        "repo_diffs": [
            {
                "repo": "/workspace/project_4",
                "files_changed": 5,
                "insertions": 212,
                "deletions": 31,
            }
        ],
        "snapshots": [{"repo": "/workspace/project_4", "reference": "snapshot-visual"}],
    }


def _agent(record: dict[str, Any], *, name: str = "visual-recovery") -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-recovery",
        project_file="/workspace/project.sase",
        status="HIJACKED",
        start_time=datetime(2026, 11, 3, 10, 0, 0),
        workspace_num=4,
        workspace_dir="/workspace/project_4",
        raw_suffix="20261103100000",
        agent_name=name,
        llm_provider="claude",
        model="opus",
        hijack_id="visual-hijack-1",
        hijack_record=record,
        hijack_expired=record["state"] == "expired",
    )


def _preview(*, switch: bool = False, restart_disabled: bool = False) -> Any:
    actions = {
        "escalate": SimpleNamespace(
            label="Switch" if switch else "Escalate",
            detail="already @xlarge" if switch else "@large → @xlarge",
            target="codex/gpt-6.1-sol@xhigh" if switch else "claude/opus@xhigh",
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
        "restart": SimpleNamespace(
            label="Restart",
            detail="same prompt, same name, fresh workspace",
            target=None,
            available=not restart_disabled,
            reason=(
                "unavailable: fan-out prompt; use Edit" if restart_disabled else None
            ),
        ),
        "edit": SimpleNamespace(
            label="Edit",
            detail="edit the prompt; nothing is released until submit",
            target=None,
            available=True,
            reason=None,
        ),
    }
    return SimpleNamespace(
        state="held",
        actions=tuple(actions.values()),
        action=lambda name: actions.get(name),
        header={
            "model_display": "claude/opus@high",
            "run_duration_display": "47m",
            "hijacked_ago": "3m ago",
            "files_changed": 5,
            "insertions": 212,
            "deletions": 31,
            "last_tool": "Bash just check",
            "last_tool_age": "22m",
        },
    )


def _monitor_record(*, state: str = "held") -> dict[str, Any]:
    record = _record(state=state)
    record["scope"] = "monitor"
    return record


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
    return SimpleNamespace(
        state="held",
        actions=tuple(actions.values()),
        action=lambda name: actions.get(name),
        header={
            "model_display": "claude/opus@high",
            "run_duration_display": "47m",
            "hijacked_ago": "3m ago",
            "files_changed": 5,
            "insertions": 212,
            "deletions": 31,
            "last_tool": "Bash just check",
            "last_tool_age": "22m",
            "suppressed_followup_kind": "monitor_followup",
            "suppressed_followup_ref": "/workspace/descriptor.json",
        },
    )


async def _capture_panel(
    ace_png_visual: AcePngSnapshotFixture,
    *,
    snapshot_name: str,
    record: dict[str, Any],
    resolved: bool,
    switch: bool = False,
    restart_disabled: bool = False,
    long_name: bool = False,
    monitor_preview: Any | None = None,
    monitor_missing_followup: bool = False,
) -> None:
    name = (
        "visual-recovery-" + "very-long-agent-name-that-needs-ellipsis-in-the-title"
        if long_name
        else "visual-recovery"
    )
    agent = _agent(record, name=name)
    app = SimpleNamespace(_resolve_agent_cl_name=lambda _agent: "visual-recovery")
    choices = panel_helpers._initial_choices(app, agent, record)
    header = panel_helpers._header_from_record(record)
    primary = (
        "hijack:escalate" if any(c.result == "hijack:escalate" for c in choices) else ""
    )
    if resolved:
        if monitor_preview is not None:
            preview = monitor_preview
        else:
            preview = _preview(switch=switch, restart_disabled=restart_disabled)
        choices = preview_helpers._apply_preview(choices, preview)
        header = preview_helpers._preview_header(preview.header, record)
        if record["state"] == "expired":
            primary = ""
        elif monitor_missing_followup:
            primary = "hijack:rerun"
    modal = AgentActionChooserModal(
        choices,
        title=f"⏏ Recover {name}",
        title_badge=panel_helpers._title_badge(agent, record),
        header=header,
        section_subtitles={
            "hijack_keep": "next turn runs in workspace #4",
        },
        primary_result=primary,
        initial_index=0,
        arm_delay_seconds=0.3,
        footer_text="j/k move · ⏎ select · Esc decide later",
    )
    if resolved:
        if monitor_missing_followup:
            preferred = "hijack:rerun"
        else:
            preferred = (
                "hijack:continue"
                if switch and restart_disabled
                else ("" if record["state"] == "expired" else "hijack:escalate")
            )
        modal.update_choices(choices, primary_result=primary, selected_result=preferred)
    async with AcePage(size=(80, 24)) as page:
        page.app.push_screen(modal, lambda _result: None)
        await page.expect_modal("AgentActionChooserModal")
        visible_section = (
            "START OVER" if record["state"] == "expired" else "KEEP THE WORK"
        )
        await page.wait_for(lambda _screen: visible_section in _svg_text(page))
        await wait_for_visual_idle(page)
        visible_text = _svg_text(page)
        assert "PATCH" in visible_text
        assert "j/k move" in visible_text
        ace_png_visual.assert_page_png(
            page,
            snapshot_name,
            title=f"Agent Hijack recovery panel · {snapshot_name}",
        )


async def test_agent_hijack_panel_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    await _capture_panel(
        ace_png_visual,
        snapshot_name="agent_hijack_panel_80x24",
        record=_record(),
        resolved=True,
    )


async def test_agent_hijack_monitor_panel_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    await _capture_panel(
        ace_png_visual,
        snapshot_name="agent_hijack_monitor_panel_80x24",
        record=_monitor_record(),
        resolved=True,
        monitor_preview=_monitor_preview(),
    )


async def test_agent_hijack_monitor_panel_missing_followup_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    await _capture_panel(
        ace_png_visual,
        snapshot_name="agent_hijack_monitor_panel_missing_followup_80x24",
        record=_monitor_record(),
        resolved=True,
        monitor_preview=_monitor_preview(followup_available=False),
        monitor_missing_followup=True,
    )


async def test_agent_hijack_panel_switch_disabled_restart_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    await _capture_panel(
        ace_png_visual,
        snapshot_name="agent_hijack_panel_switch_disabled_restart_80x24",
        record=_record(),
        resolved=True,
        switch=True,
        restart_disabled=True,
    )


async def test_agent_hijack_panel_pending_preview_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    await _capture_panel(
        ace_png_visual,
        snapshot_name="agent_hijack_panel_pending_80x24",
        record=_record(),
        resolved=False,
    )


async def test_agent_hijack_panel_expired_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    await _capture_panel(
        ace_png_visual,
        snapshot_name="agent_hijack_panel_expired_80x24",
        record=_record(state="expired"),
        resolved=True,
    )


async def test_agent_hijack_panel_long_name_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    await _capture_panel(
        ace_png_visual,
        snapshot_name="agent_hijack_panel_long_name_80x24",
        record=_record(),
        resolved=True,
        long_name=True,
    )


@pytest.mark.parametrize("case", ("continue", "warning"))
async def test_reboot_pause_panel_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    monkeypatch.setattr(reboot_line, "local_now", lambda: NOW)
    record = {**_record(), "origin": "reboot", "restart_id": "boot-b"}
    agent = _agent(record)
    row = status(
        "visual-recovery",
        "paused",
        action="resume",
        finishing=case == "warning",
        save_state="failed" if case == "warning" else "verified",
        save_reason="the snapshot could not be read back"
        if case == "warning"
        else None,
    )
    host = SimpleNamespace(
        _resolve_agent_cl_name=lambda _agent: "visual-recovery",
        _reboot_summary=replace(
            summary("settled", row), rows=((record["artifacts_dir"], row),)
        ),
    )
    pause = reboot_pause(host, record)
    modal = panel_helpers._recovery_modal(host, agent, record, pause)
    monkeypatch.setattr(
        preview_helpers, "_cached_preview_for_record", lambda _record: _preview()
    )
    async with AcePage(size=(80, 24)) as page:
        page.app.push_screen(modal, lambda _result: None)
        await page.expect_modal("AgentActionChooserModal")
        preview_helpers.schedule_preview(page.app, modal, record, pause)
        await page.wait_for(lambda _screen: not modal.choices[0].pending)
        await wait_for_visual_idle(page)
        name = f"reboot_recovery_{case}_80x24"
        ace_png_visual.assert_page_png(page, name, title=f"ACE {name}")


_INSTRUCT_BAR_TEXT = (
    "%model:claude/opus@high\n"
    "#fork:visual-recovery\n"
    "\n"
    "**Hijack continuation.** The user stopped `visual-recovery` "
    "(`claude/opus@high`) because it stopped making progress. "
    "Inspect `git status` and `git diff` before acting.\n"
    "\n"
    "Do the task.\n"
)


async def _capture_pending_chooser(
    ace_png_visual: AcePngSnapshotFixture,
    *,
    snapshot_name: str,
    force_eligible: bool,
) -> None:
    record = {
        "hijack_id": "visual-pending-1",
        "agent_name": "visual-pending",
        "state": "latched",
        "boundary": "handoff",
        "workspace_num": 4,
        "target_key": "visual:session",
        "latched_at": 1_000_000,
    }
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-pending",
        project_file="/workspace/project.sase",
        status="RUNNING",
        start_time=datetime(2026, 11, 3, 10, 0, 0),
        workspace_num=4,
        workspace_dir="/workspace/project_4",
        raw_suffix="20261103100000",
        agent_name="visual-pending",
        llm_provider="claude",
        model="opus",
        hijack_id="visual-pending-1",
        hijack_overlay="pending",
        hijack_record=record,
    )
    now = 1_000_120.0 if force_eligible else 1_000_010.0
    choices = pending_panel._pending_hijack_choices(record, now=now)
    header = Text()
    header.append("after handoff", style="bold")
    header.append(" · workspace #4", style="dim")
    subtitles = {"hijack_keep": "the occupant keeps running"}
    if force_eligible:
        subtitles["hijack_fresh"] = pending_panel._FORCE_WARNING
    modal = AgentActionChooserModal(
        choices,
        title=f"⏏ Pending hijack · {agent.agent_name}",
        title_badge="PENDING",
        header=header,
        section_subtitles=subtitles,
        primary_result=pending_panel._CANCEL_RESULT,
        initial_index=0,
        footer_text="j/k move · ⏎ select · Esc leave pending",
    )
    async with AcePage(size=(80, 24)) as page:
        page.app.push_screen(modal, lambda _result: None)
        await page.expect_modal("AgentActionChooserModal")
        await page.wait_for(lambda _screen: "Cancel hijack" in _svg_text(page))
        await wait_for_visual_idle(page)
        visible_text = _svg_text(page)
        assert "Cancel hijack" in visible_text
        if force_eligible:
            assert "Hijack now" in visible_text
            assert "effect uncertain" in visible_text
        else:
            assert "Hijack now" not in visible_text
        ace_png_visual.assert_page_png(
            page,
            snapshot_name,
            title=f"Agent Hijack pending chooser · {snapshot_name}",
        )


async def test_agent_hijack_pending_chooser_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        "sase.agent.hijack.core.hijack_latch_force_eligibility",
        lambda _record, now: {"eligible": now >= 1_000_120},
    )
    await _capture_pending_chooser(
        ace_png_visual,
        snapshot_name="agent_hijack_pending_chooser_80x24",
        force_eligible=False,
    )


async def test_agent_hijack_pending_force_chooser_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        "sase.agent.hijack.core.hijack_latch_force_eligibility",
        lambda _record, now: {"eligible": now >= 1_000_120},
    )
    await _capture_pending_chooser(
        ace_png_visual,
        snapshot_name="agent_hijack_pending_force_chooser_80x24",
        force_eligible=True,
    )


async def test_agent_hijack_instruct_bar_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: Any,
) -> None:
    from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
    from tests.ace.tui.visual._ace_png_snapshot_helpers import (
        patches,
        patch_startup_loaders,
        wait_for_startup,
        wait_for_state,
    )

    patch_startup_loaders(monkeypatch)
    async with AcePage(query='"visual"', patches=patches(), size=(80, 24)) as page:
        await wait_for_startup(page)
        await page.app.mount(
            PromptInputBar(
                initial_value=_INSTRUCT_BAR_TEXT,
                initial_cursor=(2, 0),
                id="prompt-input-bar",
            )
        )
        bar = page.app.query_one("#prompt-input-bar", PromptInputBar)
        await wait_for_state(
            page,
            lambda: bar.active_text_area().has_focus,
            description="instruct-bar focus",
        )
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agent_hijack_instruct_bar_80x24",
            title="Agent Hijack pre-filled Instruct bar",
        )
