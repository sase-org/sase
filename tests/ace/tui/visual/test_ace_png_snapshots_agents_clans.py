"""sase's TUI PNG visual snapshots for Agents-tab clan tree states."""

from __future__ import annotations

from datetime import datetime

import pytest
from rich.text import Text

from sase.ace.testing import AcePage
from sase.ace.tui.actions.agents._display_helpers import panel_widget_id_for_key
from sase.ace.tui.models.agent_groups import GroupingMode, build_agent_tree
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.ace.tui.widgets.agent_list import AgentList
from sase.ace.tui.widgets.agent_info_panel import AgentInfoPanel
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from sase.ace.tui.widgets.prompt_panel._identity_header import find_identity_header
from tests.ace.tui.visual._ace_agents_png_snapshot_clan_fixtures import (
    clan_queue_budget_agents,
    clan_tree_agents,
    failed_clan_incident_agents,
    multi_project_clan_agents,
    queued_clan_agents,
    running_and_monitoring_agents,
    running_clan_runtime_agents,
    wave_clan_agents,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
    assert_page_svg_styled_text_absent,
    assert_page_svg_styled_text_contains,
    page_svg_text,
    pin_agents_visual_now,
    prompt_header_and_body_text,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


async def test_queued_clan_counts_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 10)
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 24, 12, 5, 0))
    patch_startup_loaders(monkeypatch, agents=queued_clan_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert page.app._agents[0].is_clan_container is True
        panel = page.app.query_one(f"#{panel_widget_id_for_key('epic')}", AgentList)
        assert Text.from_markup(panel.border_title).plain == "▲ @epic · 2 [Q2]"
        list_rows = "\n".join(
            option.prompt.plain
            for option in panel._options  # type: ignore[union-attr]
        )
        assert "c* (QUEUED) ×2 [Q2]" in list_rows
        assert "#" not in list_rows
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        combined = prompt_header_and_body_text(prompt)
        assert "Status: QUEUED [Q2]" in combined
        assert "Queue: own limits vary: 0 ×1 · not set ×1" in combined
        assert "Status: QUEUED #" not in combined
        # The sticky header owns clan identity; the roster lives in the jump
        # panel, not the scrolling body.
        assert "CLAN MEMBERS" not in prompt.content.plain
        assert "CLAN MEMBERS" in combined
        assert "Status:" not in prompt.content.plain
        identity = find_identity_header(prompt.content)
        assert identity is not None
        assert identity.kind_label == "CLAN"
        info = page.app.query_one("#agent-info-panel", AgentInfoPanel)
        assert info._build_display_text().plain.startswith(
            "2 [0 running · 2 queued (1 c10, 1 c0)]"
        )
        status_group_keys = [
            entry.group.group_key
            for entry in build_agent_tree(
                page.app._agents,
                mode=GroupingMode.BY_STATUS,
            )
            if entry.group is not None
        ]
        assert status_group_keys == [("Queued",)]
        ace_png_visual.assert_page_png(
            page,
            "agents_queued_clan_counts_120x40",
            title="ACE queued clan counts",
        )


async def test_clan_queue_budget_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 8)
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 24, 12, 5))
    patch_startup_loaders(monkeypatch, agents=clan_queue_budget_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        assert page.app._agents[page.app.current_idx].agent_clan == "batch"
        await page.press("l")
        await page.expect_state("agent_count", 5)
        await page.press("k")
        await wait_for_visual_idle(page)

        # The visual harness disables the live machine report feed. Apply a
        # deterministic report to the visible clan tree after unfolding.
        updates = clan_queue_budget_agents()
        refresh_runner_slot_context(
            updates, effective_limit=8, is_pid_live=lambda _: True
        )
        page.app._apply_agents_capacity_row_updates(updates)
        page.app._refresh_agent_focus_detail()
        await page.press("d")
        await wait_for_visual_idle(page)

        panel = page.app.query_one(f"#{panel_widget_id_for_key('epic')}", AgentList)
        rows = "\n".join(
            option.prompt.plain
            for option in panel._options  # type: ignore[union-attr]
        )
        assert rows.count("c5 (RUNNING)") == 3
        assert "c9 (RUNNING) ×1 [R1] ▰1" in rows
        assert "c* (RUNNING)" in rows
        assert_page_svg_styled_text_contains(page, "holds 2 of the machine's 8 units")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_queue_budget_120x40",
            title="ACE clan queue budgets",
        )


async def test_running_and_monitoring_counts_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 12, 22, 9, 45, 0))
    patch_startup_loaders(monkeypatch, agents=running_and_monitoring_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        await wait_for_visual_idle(page)

        info = page.app.query_one("#agent-info-panel", AgentInfoPanel)
        assert info._build_display_text().plain.startswith(
            "5 [2 running · 3 monitoring]"
        )
        panel = page.app.query_one(f"#{panel_widget_id_for_key('epic')}", AgentList)
        assert "· 5 [R2 M3]" in Text.from_markup(panel.border_title).plain
        list_rows = "\n".join(
            option.prompt.plain
            for option in panel._options  # type: ignore[union-attr]
        )
        assert "[R1 M2]" in list_rows
        assert "5 agents · 2 running · 3 monitoring" in list_rows
        ace_png_visual.assert_page_png(
            page,
            "agents_running_and_monitoring_counts_120x40",
            title="ACE running and monitoring counts",
        )


async def test_running_clan_runtime_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 19, 9, 45, 0))
    patch_startup_loaders(monkeypatch, agents=running_clan_runtime_agents())

    async with AcePage(query='"visual-runtime-clan"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert page.app._agents[0].is_clan_container is True
        assert_page_svg_contains(page, "runtime-clan")
        assert_page_svg_contains(page, "38m")
        assert_page_svg_contains(page, "45m")
        # The collapsed clan lane must show the session's total (38m), never
        # the running coder turn's own runtime (35m) -- that single
        # absence is what fails loudly if the clan lane regresses. Scoped to
        # the live-marker-prefixed form so it doesn't false-positive on the
        # session roster detail panel, which legitimately lists the coder
        # shell's own 35m runtime alongside the clan row.
        assert_page_svg_styled_text_absent(page, "🏃‍♂️ 35m")
        ace_png_visual.assert_page_png(
            page,
            "agents_running_clan_runtime_collapsed_120x40",
            title="ACE running clan runtime collapsed",
        )

        await page.press("l")
        await page.expect_state("agent_count", 4)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "runtime-clan.family")
        assert_page_svg_contains(page, "35m")
        assert_page_svg_contains(page, "38m")
        assert_page_svg_contains(page, "45m")
        ace_png_visual.assert_page_png(
            page,
            "agents_running_clan_runtime_expanded_120x40",
            title="ACE running clan runtime expanded",
        )


async def test_clan_tree_fold_levels_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 10, 15, 0))
    patch_startup_loaders(monkeypatch, agents=clan_tree_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert page.app._agents[0].is_clan_container is True
        assert page.app._agents[0].clan_tribes == ("epic", "review")
        assert_page_svg_contains(page, "research")
        assert_page_svg_styled_text_contains(page, "[R1 W1 D1]")
        assert_page_svg_contains(page, "@epic")
        assert_page_svg_contains(page, "@review")
        # The clan has three direct lanes (session, workflow, standalone), and
        # the status buckets retain the loaded concrete session member.
        assert page.app._agent_info_metrics() == (0, 0, 1, 1, 0, 1, 3, 0, 0, 0)
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_tree_collapsed_120x40",
            title="ACE clan tree collapsed",
        )

        await page.press("l")
        await page.expect_state("agent_count", 4)
        await wait_for_visual_idle(page)
        assert page.app._agents[page.app.current_idx].agent_name == "research.family"
        assert_page_svg_contains(page, "research.family")
        assert_page_svg_contains(page, "research.audit")
        assert all(
            agent.agent_name != "research.family--code" for agent in page.app._agents
        )
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_tree_expanded_120x40",
            title="ACE clan tree expanded",
        )

        audit_index = next(
            index
            for index, agent in enumerate(page.app._agents)
            if agent.agent_name == "research.audit"
        )
        for _ in range(len(page.app._agents)):
            if page.app.current_idx == audit_index:
                break
            await page.press("j")
        assert page.app._agents[page.app.current_idx].agent_name == "research.audit"
        await page.press("l")
        await page.expect_state("agent_count", 5)
        await wait_for_visual_idle(page)
        assert any(agent.cl_name == "audit-prompt" for agent in page.app._agents)
        assert all(not agent.is_hidden_step for agent in page.app._agents)
        assert all(
            agent.agent_name != "research.family--code" for agent in page.app._agents
        )
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_tree_member_expanded_120x40",
            title="ACE clan member expanded",
        )

        await page.press("l")
        await page.expect_state("agent_count", 6)
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "setup")
        assert all(
            agent.agent_name != "research.family--code" for agent in page.app._agents
        )
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_tree_fully_expanded_120x40",
            title="ACE clan member fully expanded",
        )

        await page.press("o", "s")
        await wait_for_visual_idle(page)
        assert page.app._grouping_mode is GroupingMode.BY_STATUS
        assert page.app._panel_group.panel_keys == [None]
        status_group_keys = [
            entry.group.group_key
            for entry in build_agent_tree(
                page.app._agents,
                mode=GroupingMode.BY_STATUS,
            )
            if entry.group is not None
        ]
        assert status_group_keys == [("Running",)]
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_tree_fully_expanded_by_status_120x40",
            title="ACE clan member fully expanded by status",
        )


async def test_clan_wave_gutter_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 10)
    pin_agents_visual_now(monkeypatch, datetime(2026, 10, 15, 12, 30, 0))
    patch_startup_loaders(monkeypatch, agents=wave_clan_agents())

    async with AcePage(query='"visual-wave"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_visual_idle(page)

        epic_index = next(
            index
            for index, agent in enumerate(page.app._agents)
            if agent.is_clan_container and agent.agent_clan == "wave-epic"
        )
        for _ in range(len(page.app._agents)):
            if page.app.current_idx == epic_index:
                break
            await page.press("j")
        assert page.app._agents[page.app.current_idx].agent_clan == "wave-epic"
        await page.press("l")
        assert page.app._agents[page.app.current_idx].agent_name == "wave-epic.family"
        await page.press("l")
        await wait_for_visual_idle(page)

        panel = page.app.query_one(
            f"#{panel_widget_id_for_key('epic')}",
            AgentList,
        )
        rows = "\n".join(
            option.prompt.plain
            for option in panel._options  # type: ignore[union-attr]
        )
        assert " 1 ╭" in rows
        assert "   │ └─" in rows
        assert " ∎ ─" in rows
        assert "wave-chain" in rows
        assert "wave-cycle" in rows
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_wave_gutter_expanded_120x40",
            title="ACE layered clan wave gutters",
        )


async def test_clan_unread_count_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 10, 15, 0))
    patch_startup_loaders(monkeypatch, agents=clan_tree_agents())

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)

        unread_member = next(
            agent
            for agent in page.app._agents_with_children
            if not agent.is_clan_container
            and agent.tree_depth == 1
            and agent.status == "DONE"
        )
        page.app._unread_completed_agent_ids.add(unread_member.identity)
        page.app._manual_unread_agent_ids.add(unread_member.identity)
        page.app._refresh_agents_display(list_changed=True)
        await wait_for_visual_idle(page)

        assert_page_svg_styled_text_contains(page, "[R1 W1 U1]")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_unread_collapsed_120x40",
            title="ACE unread clan collapsed",
        )

        await page.press("l")
        await page.expect_state("agent_count", 4)
        await wait_for_visual_idle(page)
        assert page.app._agents[page.app.current_idx].agent_name == "research.family"
        assert_page_svg_styled_text_contains(page, "[R1 W1 U1]")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_unread_expanded_120x40",
            title="ACE unread clan expanded",
        )


async def test_multi_project_clan_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 10, 1, 12, 5, 0))
    patch_startup_loaders(monkeypatch, agents=multi_project_clan_agents())

    async with AcePage(query='"visual-multi"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert page.app._agents[0].is_clan_container is True
        # The one-member tie between chezmoi and sase breaks alphabetically.
        # Styled spans split the label across SVG text nodes, so use the
        # styled assertion (spaces are compacted away, punctuation remains).
        assert_page_svg_styled_text_contains(page, "bob-cli, chezmoi +1")
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        combined = prompt_header_and_body_text(prompt)
        assert "Projects: bob-cli, chezmoi, sase" in combined
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_multi_project_120x40",
            title="ACE multi-project clan",
        )


@pytest.mark.parametrize(
    ("size", "snapshot"),
    (
        ((120, 40), "agents_failed_clan_incident_by_status_collapsed_120x40"),
        ((80, 40), "agents_failed_clan_incident_by_status_collapsed_80x40"),
    ),
)
async def test_failed_clan_incident_by_status_collapsed_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    snapshot: str,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 11, 22, 12, 30, 0))
    patch_startup_loaders(monkeypatch, agents=failed_clan_incident_agents())

    async with AcePage(
        query='"visual-research"',
        size=size,
        patches=patches(),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.press("o", "s")
        await wait_for_visual_idle(page)
        assert page.app._grouping_mode is GroupingMode.BY_STATUS
        assert page.app._agents[0].is_clan_container is True
        assert_page_svg_contains(page, "research")
        assert_page_svg_contains(page, "FAILED")
        if size[0] >= 120:
            assert_page_svg_contains(page, "⊛✗ commit")
        else:
            assert "⊛✗ commit" not in page_svg_text(page)
        ace_png_visual.assert_page_png(
            page,
            snapshot,
            title="ACE failed clan incident by status collapsed",
        )
