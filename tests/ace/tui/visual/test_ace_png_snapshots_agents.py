"""sase's TUI PNG visual snapshots for general Agents-tab list states.

Session and clan list snapshots live in the sibling ``*_agent_sessions`` and
``*_clans`` modules. Agents-tab modal and detail snapshots live in the other
``test_ace_png_snapshots_agents_*`` modules.
"""

from __future__ import annotations

from datetime import datetime
from importlib import import_module

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent_workspace_retention import AgentWorkspaceRetention
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.agent_detail import AgentDetail
from sase.ace.tui.widgets.agent_header_panel import AgentHeaderPanel
from sase.ace.tui.widgets.agent_info_panel import AgentInfoPanel
from sase.ace.tui.widgets.agent_load_indicator import AgentLoadIndicator
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from sase.workspace_provider.retention_record import WorkspaceRetentionRecord
from tests.ace.tui.visual._ace_agents_png_snapshot_fixtures import (
    capacity_budget_accent_agents,
    output_variable_agent_session_agents,
    plan_handoff_status_agents,
    reserved_tribe_wait_agents,
    runner_slot_queue_window_agents,
    runner_slot_wait_agents,
    multiplier_queue_agents,
    queued_session_turn_agents,
    weighted_runner_capacity_agents,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
    assert_page_svg_styled_text_contains,
    pin_agents_visual_now,
    pin_decks_paged,
    prompt_header_and_body_text,
    select_navigable_main_card,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    agents,
    agents_with_stopped_status,
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _hijack_rendering_agents() -> list[Agent]:
    """Fixed rows for hijacked, pending-stop, pending-recovery, and failed-stop UX."""
    started = datetime(2026, 11, 3, 10, 0, 0)
    common = {
        "agent_type": AgentType.RUNNING,
        "project_file": "/workspace/sase/visual_project.sase",
        "start_time": started,
        "workspace_num": 4,
        "llm_provider": "codex",
        "model": "gpt-6.1-sol",
        "raw_suffix": "20261103100000",
    }
    hijacked = Agent(
        **common,
        cl_name="visual-hijacked",
        status="HIJACKED",
        agent_name="visual.hijacked",
        stop_time=started,
        hijack_diff_summary="5 files +212 −31",
    )
    paused = Agent(
        **common,
        cl_name="visual-paused",
        status="HIJACKED",
        agent_name="visual.paused",
        stop_time=started,
        paused_for_reboot=True,
    )
    expired = Agent(
        **common,
        cl_name="visual-expired",
        status="HIJACKED",
        agent_name="visual.expired",
        stop_time=started,
        hijack_expired=True,
    )
    hijacking = Agent(
        **common,
        cl_name="visual-hijacking",
        status="RUNNING",
        agent_name="visual.hijacking",
        hijack_overlay="hijacking",
    )
    recovering = Agent(
        **common,
        cl_name="visual-recovering",
        status="HIJACKED",
        agent_name="visual.recovering",
        stop_time=started,
        hijack_overlay="recovering",
    )
    stop_failed = Agent(
        **common,
        cl_name="visual-stop-failed",
        status="RUNNING",
        agent_name="visual.stop-failed",
        hijack_stop_failed=True,
    )
    return [hijacked, paused, expired, hijacking, recovering, stop_failed]


def _pending_hijack_rendering_agents() -> list[Agent]:
    """Fixed rows for pending latch overlays on a member and a session container."""
    started = datetime(2026, 11, 3, 10, 0, 0)
    common = {
        "agent_type": AgentType.RUNNING,
        "project_file": "/workspace/sase/visual_project.sase",
        "start_time": started,
        "workspace_num": 4,
        "llm_provider": "codex",
        "model": "gpt-6.1-sol",
    }
    pending_record = {
        "hijack_id": "visual-pending-1",
        "state": "latched",
        "boundary": "handoff",
        "workspace_num": 4,
    }
    pending_member = Agent(
        **common,
        cl_name="visual-pending",
        status="RUNNING",
        agent_name="visual.pending",
        raw_suffix="20261103100000",
        hijack_overlay="pending",
        hijack_id="visual-pending-1",
        hijack_record=pending_record,
    )
    session_record = {
        "hijack_id": "visual-pending-session",
        "state": "latched",
        "boundary": "retry",
        "workspace_num": 5,
    }
    session = Agent(
        **common,
        cl_name="visual-pending-session",
        status="RUNNING",
        agent_name="visual.pending-session",
        raw_suffix="20261103100100",
        agent_session="visual.pending-session",
        agent_session_role="root",
        hijack_overlay="pending",
        hijack_id="visual-pending-session",
        hijack_record=session_record,
    )
    member = Agent(
        **common,
        cl_name="visual-pending-session--1",
        status="RUNNING",
        agent_name="visual.pending-session--1",
        raw_suffix="20261103100101",
        parent_timestamp=session.raw_suffix,
        agent_session="visual.pending-session",
        agent_session_role="code",
        hijack_overlay="pending",
        hijack_id="visual-pending-session",
        hijack_record=session_record,
    )
    session.followup_agents = [member]
    return [pending_member, session, member]


async def test_agent_hijack_rows_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.ace.tui.visual._glyph_audit import bundled_codepoints

    pin_agents_visual_now(monkeypatch, datetime(2026, 11, 3, 10, 5, 0))
    patch_startup_loaders(monkeypatch, agents=_hijack_rendering_agents())

    async with AcePage(query='"visual"', size=(200, 40), patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 6)
        await wait_for_visual_idle(page)

        for _ in range(len(page.app._agents) + 1):
            selected = page.app._get_selected_agent()
            if (
                selected is not None
                and selected.status == "HIJACKED"
                and selected.agent_name == "visual.hijacked"
            ):
                break
            await page.press("j")
            await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "⏏ HIJACKED")
        assert ord("⏻") in bundled_codepoints()
        assert_page_svg_contains(page, "⏻ PAUSED · reboot")
        assert_page_svg_contains(page, "workspace released")
        assert_page_svg_contains(page, "HIJACKING…")
        assert_page_svg_contains(page, "RECOVERING…")
        assert_page_svg_contains(page, "⏏ stop failed")

        detail = page.app.query_one("#agent-detail-panel", AgentDetail)
        assert detail.toggle_header_expanded() is True
        await wait_for_visual_idle(page)
        header = detail.query_one("#agent-header-panel", AgentHeaderPanel)
        header.scroll_to(y=header.max_scroll_y, animate=False)
        await wait_for_visual_idle(page)

        assert_page_svg_styled_text_contains(page, "Workspace held: hijacked")
        assert_page_svg_contains(page, "⏎ recover")
        ace_png_visual.assert_page_png(
            page,
            "agents_hijack_rendering_200x40",
            title="ACE agents hijack row rendering",
        )


async def test_agent_hijack_pending_rows_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 11, 3, 10, 5, 0))
    patch_startup_loaders(monkeypatch, agents=_pending_hijack_rendering_agents())

    async with AcePage(query='"visual"', size=(200, 40), patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "HIJACK PENDING")
        assert_page_svg_contains(page, "after handoff")
        assert_page_svg_contains(page, "after retry")
        ace_png_visual.assert_page_png(
            page,
            "agents_hijack_pending_200x40",
            title="ACE agents pending hijack row rendering",
        )


async def test_agent_list_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "agents_list_120x40",
            title="ACE agents list",
        )


async def test_agent_reverted_indicator_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = agents()
    rows[0].reverted = True
    patch_startup_loaders(monkeypatch, agents=rows)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "↺")
        ace_png_visual.assert_page_png(
            page,
            "agents_reverted_indicator_120x40",
            title="ACE agents reverted indicator",
        )


async def test_agent_stopped_status_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=agents_with_stopped_status())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 4)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "Ø STOPPED")
        ace_png_visual.assert_page_png(
            page,
            "agents_stopped_status_120x40",
            title="ACE agents stopped status",
        )


async def test_agent_plan_handoff_status_colors_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=plan_handoff_status_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 4)
        await wait_for_visual_idle(page)

        for status in (
            "PLAN APPROVED",
            "TALE APPROVED",
            "WORKING PLAN",
            "WORKING TALE",
        ):
            assert_page_svg_contains(page, status)
        ace_png_visual.assert_page_png(
            page,
            "agents_plan_handoff_status_colors_120x40",
            title="ACE agents plan handoff status colors",
        )


def _unwrapped(text: str) -> str:
    """Join lines that the panel wrapped or padded to its width."""
    return " ".join(text.split())


async def test_runner_slot_wait_rows_and_queue_detail_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 12, 12, 3, 0))
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 10)
    patch_startup_loaders(monkeypatch, agents=runner_slot_wait_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        await wait_for_visual_idle(page)

        for _ in range(len(page.app._agents) + 1):
            selected = (
                page.app._agents[page.app.current_idx]
                if 0 <= page.app.current_idx < len(page.app._agents)
                else None
            )
            if selected is not None and selected.agent_name == "global-cap":
                break
            await page.press("j")
            await wait_for_visual_idle(page)
        selected = page.app._agents[page.app.current_idx]
        assert selected.agent_name == "global-cap"
        assert selected.status == "QUEUED"
        assert selected.runner_slot_queue_position == 1
        assert selected.runner_slot_queue_size == 2
        assert_page_svg_contains(page, "drain-barrier")
        assert_page_svg_contains(page, "global-cap")
        assert_page_svg_contains(page, "dependency-wait")
        assert_page_svg_contains(page, "Queue #1/2")
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        prompt_text = prompt_header_and_body_text(prompt) or ""
        assert (
            "Queue: #1 of 2 · 3m in queue "
            "ready to start (needs 1, 0 in use, machine limit 10)"
        ) in _unwrapped(prompt_text)
        assert "QUEUE · 2 waiting · 0 of 10 units in use" in prompt_text
        info = page.app.query_one("#agent-info-panel", AgentInfoPanel)
        assert info._build_display_text().plain.startswith(
            "3 [0 running · 2 queued (1 c10, 1 c0) · 1 waiting]"
        )
        load = page.app.query_one("#agent-load-indicator", AgentLoadIndicator)
        assert "0/10" in load.render().plain
        ace_png_visual.assert_page_png(
            page,
            "agents_runner_slot_waits_120x40",
            title="ACE agents runner slot waits",
        )

        await page.press("o", "s")
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "Queued")
        assert_page_svg_contains(page, "Waiting")
        ace_png_visual.assert_page_png(
            page,
            "agents_runner_slot_waits_by_status_120x40",
            title="ACE agents runner slot waits by status",
        )


async def test_reserved_tribe_wait_row_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=reserved_tribe_wait_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "WAITING")
        assert_page_svg_contains(page, "!")
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        prompt_text = prompt_header_and_body_text(prompt) or ""
        assert "Wait: [tribes] @default ! (reserved - never resolves)" in prompt_text
        assert "(next launch)" not in prompt_text
        ace_png_visual.assert_page_png(
            page,
            "agents_reserved_tribe_wait_120x40",
            title="ACE agents reserved tribe wait",
        )


async def test_runner_slot_queue_window_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = runner_slot_queue_window_agents()
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 25, 12, 12, 0))
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 10)
    patch_startup_loaders(monkeypatch, agents=rows)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 9)
        await wait_for_visual_idle(page)

        for _ in range(len(rows) + 1):
            selected = (
                page.app._agents[page.app.current_idx]
                if 0 <= page.app.current_idx < len(page.app._agents)
                else None
            )
            if selected is not None and selected.agent_name == "queue-middle":
                break
            await page.press("j")
            await wait_for_visual_idle(page)
        selected = page.app._agents[page.app.current_idx]
        assert selected.agent_name == "queue-middle"
        assert selected.runner_slot_queue_position == 6
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        prompt_text = prompt_header_and_body_text(prompt) or ""
        assert (
            "Queue: #6 of 9 · 6m in queue "
            "fits now, waiting its turn (needs 1, 0 in use, machine limit 10)"
        ) in _unwrapped(prompt_text)
        assert "QUEUE · 9 waiting · 0 of 10 units in use" in prompt_text
        assert "c0" in prompt_text
        assert "p1" in prompt_text
        assert "… +2 more" in prompt_text
        assert "… +1 more" in prompt_text
        ace_png_visual.assert_page_png(
            page,
            "agents_runner_slot_queue_window_120x40",
            title="ACE agents runner slot queue window",
        )


async def test_weighted_runner_capacity_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = weighted_runner_capacity_agents()
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 30, 12, 8, 0))
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 3)
    patch_startup_loaders(monkeypatch, agents=rows)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "weighted-family")
        assert_page_svg_contains(page, "default-capacity")
        assert_page_svg_contains(page, "light-queue")
        assert_page_svg_contains(page, "heavy-queue")
        assert_page_svg_styled_text_contains(page, "3/3")
        assert_page_svg_styled_text_contains(page, "w2")
        assert_page_svg_styled_text_contains(page, "w0.25")
        ace_png_visual.assert_page_png(
            page,
            "agents_weighted_runner_capacity_120x40",
            title="ACE agents weighted runner capacity",
        )

        for _ in range(len(page.app._agents) + 1):
            selected = (
                page.app._agents[page.app.current_idx]
                if 0 <= page.app.current_idx < len(page.app._agents)
                else None
            )
            if selected is not None and selected.agent_name == "light-queue":
                break
            await page.press("j")
            await wait_for_visual_idle(page)
        selected = page.app._agents[page.app.current_idx]
        assert selected.agent_name == "light-queue"
        assert selected.status == "QUEUED"
        assert selected.runner_slot_queue_position == 1
        assert selected.runner_slot_queue_size == 2
        assert selected.runner_occupied_capacity == 3.0
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        prompt_text = prompt_header_and_body_text(prompt) or ""
        assert (
            "waiting for 0.25 units to free up (needs 0.25, 3 in use, machine limit 3)"
        ) in _unwrapped(prompt_text)
        assert "QUEUE · 2 waiting · 2 blocked · 3 of 3 units in use" in prompt_text

    async with AcePage(query='"visual"', patches=patches(), size=(80, 32)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.press("l")
        await wait_for_visual_idle(page)
        await select_navigable_main_card(page, "reply")

        assert_page_svg_contains(page, "weighted-family--code")
        assert_page_svg_contains(page, "weighted-family--gate")
        assert_page_svg_styled_text_contains(page, "w2")
        assert_page_svg_styled_text_contains(page, "w0.25")
        ace_png_visual.assert_page_png(
            page,
            "agents_weighted_runner_capacity_expanded_80x32",
            title="ACE weighted runner capacity expanded",
        )


async def test_multiplier_capacity_units_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``0.6x`` waiter reads as 12 of 20 units in its row, header and ladder."""
    rows = multiplier_queue_agents()
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 30, 12, 8, 0))
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 20)
    patch_startup_loaders(monkeypatch, agents=rows)

    async with AcePage(query='"visual"', patches=patches(), size=(180, 40)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 6)
        await wait_for_visual_idle(page)

        for _ in range(len(rows) + 1):
            selected = page.app._agents[page.app.current_idx]
            if selected.agent_name == "scaled-first":
                break
            await page.press("j")
            await wait_for_visual_idle(page)
        selected = page.app._agents[page.app.current_idx]
        assert selected.agent_name == "scaled-first"
        assert selected.status == "QUEUED"
        assert selected.runner_occupied_capacity == 16.0
        assert selected.runner_admission_limit == 12.0
        entry = page.app._agent_runner_capacity.queue[0]
        assert entry.identity == selected.identity
        assert entry.parked is True

        assert_page_svg_styled_text_contains(page, "c12* (QUEUED")
        info = page.app.query_one("#agent-info-panel", AgentInfoPanel)
        assert "3 queued (2 c12, 1 c3)" in info.render_line(0).text
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        prompt_text = prompt_header_and_body_text(prompt) or ""
        assert (
            "waiting for 5 units to free up (needs 1, 16 in use, own limit 12*) "
            "12* = 0.6x of the machine limit 20" in _unwrapped(prompt_text)
        )
        ladder = prompt_text.split("QUEUE · 3 waiting", 1)[1]
        row = next(line for line in ladder.splitlines() if "scaled-first" in line)
        assert "c12*" in row
        assert row.endswith(" · waiting for 5 units")
        assert_page_svg_contains(page, "Queue #1/3")
        assert_page_svg_contains(page, "waiting for 5 units")
        await page.press("d")
        await wait_for_visual_idle(page)
        assert_page_svg_styled_text_contains(page, "12* = 0.6x of the machine limit 20")
        ace_png_visual.assert_page_png(
            page,
            "agents_multiplier_capacity_units_180x40",
            title="ACE agents multiplier capacity units",
        )


async def test_queued_session_turn_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session whose coder is queued reads as one place and one reason."""
    pin_agents_visual_now(monkeypatch, datetime(2026, 12, 30, 12, 50, 0))
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 32)
    patch_startup_loaders(monkeypatch, agents=queued_session_turn_agents())

    async with AcePage(query='"visual"', patches=patches(), size=(180, 40)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_visual_idle(page)
        for _ in range(len(page.app._agents) + 1):
            if page.app._agents[page.app.current_idx].agent_session == "queue-field":
                break
            await page.press("j")
            await wait_for_visual_idle(page)
        selected = page.app._agents[page.app.current_idx]
        assert selected.is_agent_session_container_row
        assert (selected.status, selected.capacity_state) == ("QUEUED", "waiting")

        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        prompt_text = prompt_header_and_body_text(prompt) or ""
        assert (
            "Queue: #2 of 2 · 2h49m in queue waiting for 11 units to free up "
            "(needs 4, 23 in use, own limit 16)"
        ) in _unwrapped(prompt_text)
        assert_page_svg_contains(page, "Queue #2/2")
        await page.press("d")
        await wait_for_visual_idle(page)
        assert_page_svg_styled_text_contains(page, "Queue: #2 of 2 · 2h49m in queue")
        ace_png_visual.assert_page_png(
            page,
            "agents_queued_session_turn_180x40",
            title="ACE agents queued session turn",
        )


async def test_capacity_budget_accent_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover a quiet c1, a gold c100 bypass admit, and the red global header."""
    rows = capacity_budget_accent_agents()
    pin_agents_visual_now(monkeypatch, datetime(2026, 8, 3, 9, 5, 0))
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 1)
    patch_startup_loaders(monkeypatch, agents=rows)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_visual_idle(page)

        load = page.app.query_one("#agent-load-indicator", AgentLoadIndicator)
        rendered = load.render()
        assert "2/1" in rendered.plain
        start = rendered.plain.index("2/1")
        covering = [
            span
            for span in rendered.spans
            if span.start <= start and span.end >= start + len("2/1")
        ]
        assert len(covering) == 1
        # Over capacity paints the inverted chip (background set), never a
        # foreground wash. Exact chip colors are pinned by the unit tests and
        # this golden itself.
        assert covering[0].style.background is not None

        assert_page_svg_styled_text_contains(page, "c1")
        assert_page_svg_styled_text_contains(page, "c100")
        ace_png_visual.assert_page_png(
            page,
            "agents_capacity_budget_accent_120x40",
            title="ACE agents capacity budget accent",
        )

        for _ in range(len(page.app._agents) + 1):
            selected = (
                page.app._agents[page.app.current_idx]
                if 0 <= page.app.current_idx < len(page.app._agents)
                else None
            )
            if selected is not None and selected.agent_name == "capacity-gold":
                break
            await page.press("j")
            await wait_for_visual_idle(page)
        selected = page.app._agents[page.app.current_idx]
        assert selected.agent_name == "capacity-gold"
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        prompt_text = prompt_header_and_body_text(prompt) or ""
        assert "Queue: holds 1 of the machine's 1 unit · own limit 100" in _unwrapped(
            prompt_text
        )


async def test_agent_output_variables_multi_agent_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 8, 9, 9, 0))
    pin_decks_paged(monkeypatch)
    patch_startup_loaders(monkeypatch, agents=output_variable_agent_session_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "build_report")
        assert_page_svg_contains(page, "answer_path")
        assert_page_svg_contains(page, "coverage updated")
        assert_page_svg_contains(page, "approval captured")
        ace_png_visual.assert_page_png(
            page,
            "agents_output_variables_multi_agent_120x40",
            title="ACE agents output variables multi agent",
        )


async def test_agents_selected_row_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        initial_idx = page.app.current_idx
        for _ in range(8):
            await page.press("j")
            if page.app.current_idx != initial_idx:
                break
        else:
            raise AssertionError("j navigation did not move off the initial agent row")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "agents_selected_row_120x40",
            title="ACE agents selected row",
        )


async def test_agents_workspace_retention_detail_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Prime the resolver before background refresh work can import it concurrently.
    import_module("sase.core.wait_dependency_resolution")
    patch_startup_loaders(monkeypatch, agents=agents())

    async with AcePage(query='"visual"', size=(200, 40), patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)

        selected = page.app._agents[0]
        selected.workspace_retention = AgentWorkspaceRetention(
            record=WorkspaceRetentionRecord(
                path="/artifacts/diagnostics/workspace_retention.json",
                payload={
                    "kind": "terminal_workspace_retention",
                    "disposition": "retain",
                    "workspace_num": 17,
                    "workspace_dir": "/work/held-workspace",
                    "workflow": "ace-monitor",
                    "terminal_reason": "stopped after carrying uncommitted work",
                    "affected_repo_ids": ["sase", "sase-core"],
                    "snapshot_paths": ["/artifacts/worktree.diff"],
                    "turn_id": "turn-123",
                    "monitor_state": "failed",
                    "monitor_next_action": "Report the result.",
                },
            ),
            held_claim_ttl_days=14,
        )
        page.app.current_idx = 0
        page.app._refresh_agents_display(list_changed=True)
        detail = page.app.query_one("#agent-detail-panel", AgentDetail)
        detail.update_display(
            selected,
            attempt_number=page.app.current_attempt_number,
        )
        await wait_for_visual_idle(page)

        # The collapsed header shows the hold marker; expand to show the full
        # recovery record in the header detail.
        assert detail.toggle_header_expanded() is True
        await wait_for_visual_idle(page)
        header = detail.query_one("#agent-header-panel", AgentHeaderPanel)
        header.scroll_to(y=header.max_scroll_y, animate=False)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "Workspace held: stranded work")
        assert_page_svg_contains(page, "stopped after carrying uncommitted work")
        assert_page_svg_contains(page, "sase-core")
        assert_page_svg_contains(page, "Resume with")
        assert_page_svg_contains(page, "expires after 14 days")
        ace_png_visual.assert_page_png(
            page,
            "agents_workspace_retention_detail_200x40",
            title="ACE agents held workspace recovery details",
        )
