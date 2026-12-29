"""ACE PNG snapshots for session panel monitor turn metadata and conversation."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from rich.text import Text

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_session_members import concrete_agent_session_turn_rows
from sase.ace.tui.widgets import AgentDetail, AgentList
from sase.ace.tui.widgets.agent_jump_panel import AgentJumpPanel
from sase.ace.tui.widgets.decks.card_block import card_block_id
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from sase.monitor.models import MONITOR_FOLLOWUP_DEGRADED_OUTCOME
from sase.monitor.presentation import HOST_COMPLETED_OUTCOME
from sase.monitor.unwrapped_log import format_unwrapped_log_line
from sase.monitor_state import monitor_state_bucket
from tests.ace.tui.visual._ace_agents_png_snapshot_agent_session_panel_fixtures import (
    _agent_session_agents,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
    page_svg_text,
    pin_agents_visual_now,
    pin_decks_paged,
    main_deck_scroll,
    prompt_header_and_body_text,
    scroll_main_section_to_top,
    select_main_card,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _monitor_state_agent(
    tmp_path: Path,
    slug: str,
    *,
    monitor_state: str,
    status: str,
    stop_status: str = "TESTED",
    exit_code: int | None = None,
    output: str = "monitor output is still pending\n",
    followup_outcome: str | None = None,
    followup_agent: str | None = None,
    followup_error: str | None = None,
    followup_degraded_reason: str | None = None,
    host_completion_status: str | None = None,
    host_completion_message: str | None = None,
    diagnostic_manifest_ref: str | None = None,
    retained_log_ref: str | None = None,
    result_ref: str | None = None,
    checkpoint_ref: str | None = None,
    budget_decision_path: str | None = None,
) -> Agent:
    artifacts_dir = tmp_path / f"monitor-{slug}"
    artifacts_dir.mkdir()
    (artifacts_dir / "live_reply.md").write_text(output, encoding="utf-8")
    started = datetime(2026, 9, 12, 12, 0, 0)
    terminal = monitor_state != "running"
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=f"visual-monitor-{slug}",
        project_file="/workspace/sase/visual_project.sase",
        status=status,
        status_bucket=monitor_state_bucket(monitor_state),
        start_time=started,
        run_start_time=started,
        stop_time=started + timedelta(minutes=4, seconds=12) if terminal else None,
        raw_suffix=f"20260912120000-{slug}",
        artifacts_dir=str(artifacts_dir),
        agent_name=f"visual-monitor-{slug}--mon",
        agent_session=f"visual-monitor-{slug}",
        agent_session_role="monitor",
        role_suffix="--mon",
        monitor_id=f"mon-{slug}-abcdef",
        monitor_state=monitor_state,
        monitor_label=f"monitor {slug}",
        monitor_start_status="TESTING",
        monitor_stop_status=stop_status,
        monitor_command="just check-full --include monitor-state-contract",
        monitor_cwd="/workspace/sase",
        monitor_reason=f"Visual contract for {slug} monitor recovery state",
        monitor_next_action="Inspect the frozen monitor result and finish the work.",
        monitor_next_model="codex/gpt-5",
        monitor_next_output="auto",
        monitor_profile="verify",
        monitor_exit_code=exit_code,
        monitor_timeout_seconds=2700.0,
        monitor_idle_timeout_seconds=600.0,
        monitor_completion_ref="host-completion:visual"
        if host_completion_status
        else None,
        monitor_followup_outcome=followup_outcome,
        monitor_followup_agent=followup_agent,
        monitor_followup_error=followup_error,
        monitor_followup_degraded_reason=followup_degraded_reason,
        monitor_host_completion_status=host_completion_status,
        monitor_host_completion_message=host_completion_message,
        monitor_diagnostic_manifest_ref=diagnostic_manifest_ref,
        monitor_retained_log_ref=retained_log_ref,
        continuation_monitor_result_ref=result_ref,
        continuation_checkpoint_ref=checkpoint_ref,
        continuation_node_ref="artifact:visual-node" if result_ref else None,
        continuation_manifest_ref="artifact:visual-manifest" if result_ref else None,
        monitor_budget_decision_path=budget_decision_path,
        llm_provider="codex",
        model="gpt-5",
    )


_MONITOR_STATE_CASES = (
    (
        "running",
        {
            "monitor_state": "running",
            "status": "TESTING",
            "output": "collecting diagnostics...\n",
        },
    ),
    (
        "host_completed",
        {
            "monitor_state": "completed",
            "status": "TESTED",
            "exit_code": 0,
            "output": "all checks passed\n",
            "followup_outcome": HOST_COMPLETED_OUTCOME,
            "host_completion_status": "completed_by_host",
            "host_completion_message": "Required checks passed in 4m12s.",
            "result_ref": "artifact:host-result",
        },
    ),
    (
        "failed_diagnostics",
        {
            "monitor_state": "failed",
            "status": "TESTED",
            "exit_code": 1,
            "output": "FAILED tests/monitor/test_delivery.py::test_case\n",
            "diagnostic_manifest_ref": "artifact:diagnostics-failed",
            "retained_log_ref": "artifact:retained-log",
            "result_ref": "artifact:failed-result",
            "checkpoint_ref": "local:continuation/checkpoints/failed.yml",
        },
    ),
    (
        "timeout",
        {
            "monitor_state": "timeout",
            "status": "TESTED",
            "exit_code": 124,
            "output": "timed out waiting for quiet shard\n",
            "result_ref": "artifact:timeout-result",
            "checkpoint_ref": "local:continuation/checkpoints/timeout.yml",
        },
    ),
    (
        "interrupted",
        {
            "monitor_state": "stopped",
            "status": "INTERRUPTED",
            "stop_status": "INTERRUPTED",
            "exit_code": -15,
            "output": "collecting diagnostics...\n",
            "followup_outcome": "launched",
            "followup_agent": "visual-monitor--1",
            "result_ref": "artifact:interrupted-result",
        },
    ),
    (
        "lost",
        {
            "monitor_state": "lost",
            "status": "TESTED",
            "output": "last retained line before reboot\n",
            "result_ref": "artifact:lost-result",
        },
    ),
    (
        "degraded",
        {
            "monitor_state": "completed",
            "status": "TESTED",
            "exit_code": 0,
            "output": "checks passed, workspace fallback used\n",
            "followup_outcome": MONITOR_FOLLOWUP_DEGRADED_OUTCOME,
            "followup_degraded_reason": "original workspace claim unavailable",
            "result_ref": "artifact:degraded-result",
        },
    ),
    (
        "needs_attention",
        {
            "monitor_state": "completed",
            "status": "TESTED",
            "exit_code": 0,
            "output": "checks passed, continuation could not launch\n",
            "followup_outcome": "not-launchable",
            "followup_error": "context_budget_exceeded; run monitor resume with checkpoint",
            "result_ref": "artifact:attention-result",
            "checkpoint_ref": "local:continuation/checkpoints/attention.yml",
            "budget_decision_path": "/workspace/sase/.sase/monitor-budget.json",
        },
    ),
)


@pytest.mark.parametrize(("width", "height"), [(90, 40), (120, 40)])
@pytest.mark.parametrize(("slug", "overrides"), _MONITOR_STATE_CASES)
async def test_monitor_state_detail_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    slug: str,
    overrides: dict[str, object],
    width: int,
    height: int,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 9, 12, 12, 6, 0))
    pin_decks_paged(monkeypatch)
    agent = _monitor_state_agent(tmp_path, slug, **overrides)  # type: ignore[arg-type]
    patch_startup_loaders(monkeypatch, agents=[agent])

    async with AcePage(
        query=f'"visual-monitor-{slug}"',
        size=(width, height),
        patches=patches(),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert page.app._agents[page.app.current_idx].is_monitor
        assert_page_svg_contains(page, f"visual-monitor-{slug}")
        if width >= 120:
            await scroll_main_section_to_top(page, "monitor")
            assert_page_svg_contains(page, "MONITOR")
            assert_page_svg_contains(page, slug)
            assert_page_svg_contains(page, "Why")
            assert_page_svg_contains(page, "Now" if slug == "running" else "Result")
            assert_page_svg_contains(page, "Then")
        # At 90 columns the agent list squeezes the detail column to 0-19
        # cells, so no Main section can be targeted or matched as text; that
        # squeezed layout (task sase-18p) is what the 90-column snapshots capture.
        ace_png_visual.assert_page_png(
            page,
            f"agents_monitor_state_{slug}_{width}x{height}",
            title=f"ACE monitor detail {slug} {width}x{height}",
        )


async def test_agent_session_panel_turns_monitor_metadata_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 18, 13, 8, 0))
    pin_decks_paged(monkeypatch)
    patch_startup_loaders(
        monkeypatch,
        agents=_agent_session_agents(
            tmp_path,
            member_count=2,
            with_content=False,
            with_monitor=True,
            monitor_command=(
                "just check-full --include visual --include slow "
                "--include every-family-turn-metadata-case"
            ),
            monitor_reason=(
                "Full-suite verification before landing the family turn "
                "metadata renderer"
            ),
        ),
    )

    async with AcePage(
        query='"visual-family-root"',
        size=(120, 40),
        patches=patches(),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        container = page.app._agents[page.app.current_idx]
        assert container.is_agent_session_container_row is True
        turns = concrete_agent_session_turn_rows(container)
        assert [turn.is_monitor for turn in turns] == [False, False, True]
        monitor = turns[2]
        assert monitor.parent_timestamp != container.raw_suffix
        jump_map = page.app._member_jump_maps[container.identity]
        assert [target.number for target in jump_map.targets] == ["0", "1", "2"]
        assert jump_map.targets[2].member_identity == monitor.identity
        assert_page_svg_contains(page, "3 turns")
        assert_page_svg_contains(page, "⚙")
        assert_page_svg_contains(page, "SESSION TURNS")
        combined = prompt_header_and_body_text(
            page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        )
        # The fixture's label is not the command's first word, so it names the lane.
        assert "⚙ just check\n" in combined
        assert "↳ Full-suite verification before landing" in combined
        ace_png_visual.assert_page_png(
            page,
            "agents_session_panel_turns_monitor_120x40",
            title="ACE session panel turn metadata with monitor",
        )

        await page.press(".")
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "SESSION TURNS")
        # The root turn is at the top of the expanded roster; the monitor
        # lane is below it and needs a separate scroll before its metadata
        # can be asserted.
        assert_page_svg_contains(page, "--plan")
        # The expanded roster wraps past the jump panel's rows; scroll it to the
        # end so the monitor lane's command is on screen.
        page.app.query_one("#agent-jump-panel", AgentJumpPanel).scroll_end(
            animate=False, immediate=True
        )
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "--mon")
        assert_page_svg_contains(page, "⚙ MONITOR")
        # The longer MONITOR TURN label wraps the lane's command descriptor
        # across rows, so match it insensitive to the wrap boundary.
        roster_text = page_svg_text(page, title="ACE session turns roster scroll check")
        # Neighboring panels' │ border runs interleave the wrapped lane
        # text in SVG reading order, so drop them before matching.
        lane_text = " ".join(roster_text.replace("│", " ").split())
        assert "just check" in lane_text
        ace_png_visual.assert_page_png(
            page,
            "agents_session_panel_turns_monitor_roster_120x40",
            title="ACE session panel SESSION TURNS roster with monitor",
        )

        await page.press("2")
        await page.wait_for(
            lambda _state: page.app._agents[page.app.current_idx].is_monitor
        )
        assert page.app._agents[page.app.current_idx].identity == monitor.identity


async def test_agent_session_conversation_monitor_phase_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 18, 13, 8, 0))
    pin_decks_paged(monkeypatch)
    patch_startup_loaders(
        monkeypatch,
        agents=_agent_session_agents(
            tmp_path,
            member_count=2,
            with_content=False,
            with_monitor=True,
        ),
    )

    async with AcePage(query='"visual-family"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        container = page.app._agents[page.app.current_idx]
        assert container.is_agent_session_container_row is True
        turns = concrete_agent_session_turn_rows(container)
        assert turns[-1].is_monitor is True
        monitor_block_id = card_block_id(turns[-1].identity)
        await select_main_card(page, "reply")
        detail = page.app.query_one("#agent-detail-panel", AgentDetail)
        panel = detail.deck_area.panel(0)
        await page.wait_for(
            lambda _state: panel.main_view.active_block_id("reply") == monitor_block_id
        )
        assert panel.main_view.active_card_id == "reply"
        await page.wait_for(lambda _state: panel.main_view.is_bottom_pin_settled)
        assert_page_svg_contains(page, "MONITOR")
        # Reply intentionally lands at the newest block's bottom; scroll to
        # its top so the monitor divider remains visible in the snapshot.
        await page.press("g")
        await page.wait_for(lambda _state: main_deck_scroll(page).scroll_y == 0)
        await wait_for_visual_idle(page)
        assert panel.main_view.active_block_id("reply") == monitor_block_id
        assert_page_svg_contains(page, "MONITOR TURN")
        panel = page.app.query_one("#agent-list-panel", AgentList)
        assert "⚙1" in Text.from_markup(panel.border_title).plain
        ace_png_visual.assert_page_png(
            page,
            "agents_session_conversation_monitor_120x40",
            title="ACE session conversation with monitor phase",
        )


async def test_running_wait_explains_itself_at_both_folds_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The wait that prompted this panel, from its owning session's Reply card."""
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 18, 13, 11, 53))
    pin_decks_paged(monkeypatch)
    agents = _agent_session_agents(
        tmp_path,
        member_count=2,
        with_content=False,
        with_monitor=True,
        monitor_command=(
            "until ssh -o BatchMode=yes -o ConnectTimeout=15 athena "
            '"test -f /mnt/hercules/backup/home/hourly/backup.txt"; do\n'
            "  sleep 60\n"
            "done\n"
            "ls -l /mnt/hercules/backup/home/hourly\n"
            "echo ready\n"
        ),
        monitor_reason=(
            "Wait for athena's first scheduled hourly backup after the root-cron "
            "install to finish"
        ),
    )
    [monitor] = [
        turn for turn in concrete_agent_session_turn_rows(agents[0]) if turn.is_monitor
    ]
    monitor.status = monitor.monitor_start_status = "WAITING BACKUP"
    monitor.monitor_stop_status = "BACKUP DONE"
    monitor.status_bucket = monitor_state_bucket("running")
    monitor.monitor_state = "running"
    monitor.monitor_exit_code = None
    monitor.monitor_label = "athena hourly backup"
    monitor.monitor_timeout_seconds = 10800.0
    monitor.monitor_next_model = "opus@high"
    monitor.monitor_next_action = "Continue the approved backup plan.\n" + "\n".join(
        f"{step}. Verify backup step {step}." for step in range(1, 9)
    )
    monitor.stop_time = None
    monitor.run_start_time = monitor.start_time
    log = Path(monitor.artifacts_dir or "") / "live_reply.md"
    log.write_text(format_unwrapped_log_line("no verify profile"), encoding="utf-8")
    patch_startup_loaders(monkeypatch, agents=agents)

    async with AcePage(
        query='"visual-family-root"',
        size=(190, 50),
        patches=patches(),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_visual_idle(page)
        block_id = card_block_id(monitor.identity)
        await select_main_card(page, "reply")
        detail = page.app.query_one("#agent-detail-panel", AgentDetail)
        panel = detail.deck_area.panel(0)
        await page.wait_for(
            lambda _state: panel.main_view.active_block_id("reply") == block_id
        )
        await page.wait_for(lambda _state: panel.main_view.is_bottom_pin_settled)
        await wait_for_visual_idle(page)
        # The first view, before any scrolling, already answers the questions.
        for words in (
            "athena hourly backup",
            "WAITING BACKUP",
            "Why",
            "gives up after 3h, at 16:04",
            "Planned follow-up on opus@high",
            "zz to show",
            "No output yet.",
            "sase monitor show",
        ):
            assert_page_svg_contains(page, words)
        ace_png_visual.assert_page_png(
            page,
            "agents_session_monitor_wait_preview_190x50",
            title="ACE session reply with a running wait, folded",
        )

        await page.press("z", "z")
        await wait_for_visual_idle(page)
        await page.wait_for(lambda _state: panel.main_view.is_bottom_pin_settled)
        assert_page_svg_contains(page, "Details")
        assert_page_svg_contains(page, "running unwrapped (no verify profile)")
        assert "zz to show" not in page_svg_text(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_session_monitor_wait_expanded_190x50",
            title="ACE session reply with a running wait, expanded",
        )


async def test_failed_session_needs_attention_callout_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Session detail NEEDS ATTENTION callout for the incident fixture."""
    from tests.ace.tui.visual._ace_agents_png_snapshot_agent_session_fixtures import (
        failed_session_incident_agents,
    )

    pin_agents_visual_now(monkeypatch, datetime(2026, 11, 22, 12, 30, 0))
    pin_decks_paged(monkeypatch)
    patch_startup_loaders(monkeypatch, agents=failed_session_incident_agents())

    async with AcePage(
        query='"visual-incident"',
        size=(160, 50),
        patches=patches(),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        container = page.app._agents[page.app.current_idx]
        assert container.is_agent_session_container_row is True
        assert container.failure_focus is not None
        await select_main_card(page, "context")
        assert_page_svg_contains(page, "SESSION")
        assert_page_svg_contains(page, "NEEDS ATTENTION")
        assert_page_svg_contains(page, "readopt")
        assert_page_svg_contains(page, "R retry")
        ace_png_visual.assert_page_png(
            page,
            "agents_session_panel_needs_attention_160x50",
            title="ACE session panel NEEDS ATTENTION callout",
        )
