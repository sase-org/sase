"""sase's TUI PNG visual snapshots for the status-row launch-context cluster.

Epic sase-14y, phase 2: the launch-default model/effort and current-project
chips leave the top bar and render as one labeled cluster at the far right of
every tab's status row. These frames pin the Agents, Artifacts, and Services
rows at 120x40, plus an override-state and a compact 60x24 case.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from textual.widgets import Static

import sase.ace.tui.widgets.launch_context_source as launch_context_source
from sase.ace.testing import AcePage
from sase.ace.tui.models.agent_runner_slots import RunnerCapacitySnapshot
from sase.ace.tui.widgets.agent_info_panel import AgentInfoPanel
from sase.ace.tui.widgets import (
    AgentLoadIndicator,
    LaunchContextBar,
    LLMOverrideIndicator,
)
from sase.core.runner_slots import CapacityQueueLane
from sase.llm_provider.model_launch_settings import (
    LaunchModelSettingSnapshot,
    launch_model_setting_override_key,
)
from sase.llm_provider.temporary_override import TemporaryLLMOverride
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    pin_agents_visual_now,
)
from tests.ace.tui.visual._ace_axe_png_snapshot_fixtures import axe_bgcmd_data
from tests.ace.tui.visual._ace_model_completion_png_snapshot_fixtures import alias_row
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    agents,
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_state,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual._provider_usage_indicator_fixtures import quiet_top_bar
from tests.ace.tui.visual._ace_prompt_png_snapshot_helpers import mount_prompt_bar
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _pin_launch_default(
    monkeypatch: pytest.MonkeyPatch,
    *,
    provider: str = "claude",
    model: str = "opus-5",
    effort: str = "high",
    pacing_reason: str | None = None,
) -> None:
    """Pin the resolved launch default (and its pill label) to one provider."""

    def _snapshot(
        field: object, *_args: object, **_kwargs: object
    ) -> LaunchModelSettingSnapshot:
        return LaunchModelSettingSnapshot(
            field=field,  # type: ignore[arg-type]
            config_path=f"llm_provider.{field}",
            raw_value=f"{provider}/{model}",
            provider=provider,
            model=model,
            effort=effort,
            pacing={"sentence": pacing_reason} if pacing_reason else None,
            provenance="shipped",
            referenced_alias=None,
            override_key=launch_model_setting_override_key(field),  # type: ignore[arg-type]
        )

    monkeypatch.setattr(
        launch_context_source, "build_launch_model_setting_snapshot", _snapshot
    )
    # Pinned so the goldens do not depend on which provider plugins the
    # capturing host has installed.
    monkeypatch.setattr(
        launch_context_source,
        "format_model_directive_label",
        lambda *_args, **_kwargs: model,
    )


def _until_cleared_override() -> TemporaryLLMOverride:
    return TemporaryLLMOverride(
        provider="claude",
        model="opus-5",
        raw_model="claude/opus-5",
        created_at=100.0,
        expires_at=None,
        source="test",
        effort="high",
    )


async def _wait_for_cluster(
    page: AcePage,
    bar_id: str,
    *,
    pill: str,
) -> LaunchContextBar:
    """Wait until the named row's cluster paints the resolved model pill."""

    bar = page.app.query_one(f"#{bar_id}", LaunchContextBar)
    model_view = bar.query_one(LLMOverrideIndicator)
    await wait_for_state(
        page,
        lambda: model_view.render().plain == pill,
        description=f"resolved cluster pill {pill} on {bar_id}",
    )
    return bar


async def test_launch_context_bar_agents_row_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=agents())
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 12, 12, 3, 0))
    quiet_top_bar(monkeypatch)
    _pin_launch_default(monkeypatch)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(120, 40),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        await _wait_for_cluster(page, "launch-context-bar-agents", pill="opus-5@high")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "launch_context_bar_agents_120x40",
            title="ACE launch-context cluster on the Agents status row",
        )


async def test_usage_pacing_surfaces_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = agents()[0]
    agent.llm_provider = "claude"
    agent.model = "opus"
    agent.model_alias = "medium"
    agent.reasoning_effort = "high"
    agent.model_pacing = {
        "size": "medium",
        "sentence": "claude has 3 points to spare, so @medium steps up to its @large model.",
    }
    patch_startup_loaders(monkeypatch, agents=[agent])
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 12, 12, 3, 0))
    quiet_top_bar(monkeypatch)
    _pin_launch_default(monkeypatch, model="opus", pacing_reason="claude is on pace.")

    async with AcePage(query='"visual"', patches=patches(), size=(132, 42)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await _wait_for_cluster(page, "launch-context-bar-agents", pill="opus@high")
        await wait_for_svg_contains(page, "3 points to spare")
        bar = await mount_prompt_bar(page, "%model:@")
        rows = [
            alias_row(
                f"@{size}",
                kind="implicit_alias",
                alias_kind="role",
                target_provider=provider,
                target_model=model,
                target_effort=effort,
                provenance=f"paced · {reason}",
                pool_available=3,
                pool_total=3,
            )
            for size, provider, model, effort, reason in (
                ("xsmall", "codex", "gpt-6-luna", "medium", "own model"),
                ("small", "agy", "gemini-4-neon-xhigh", "", "stepped up"),
                ("medium", "codex", "gpt-6.3-astra", "xhigh", "stepped up"),
                ("large", "claude", "opus", "high", "first choice"),
                ("xlarge", "claude", "opus", "xhigh", "first choice"),
            )
        ]
        bar.show_file_completions(
            "@", rows, selected_index=2, completion_kind="directive_arg"
        )
        await wait_for_svg_contains(page, "stepped up")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "usage_pacing_surfaces_132x42",
            title="Current paced sizes and the selected agent's saved decision",
        )


async def test_launch_context_bar_artifacts_row_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch)
    quiet_top_bar(monkeypatch)
    _pin_launch_default(monkeypatch)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(120, 40),
    ) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await _wait_for_cluster(
            page, "launch-context-bar-artifacts", pill="opus-5@high"
        )
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "launch_context_bar_artifacts_120x40",
            title="ACE launch-context cluster on the Artifacts status row",
        )


async def test_launch_context_bar_services_row_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, axe_data=axe_bgcmd_data())
    quiet_top_bar(monkeypatch)
    _pin_launch_default(monkeypatch)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(120, 40),
    ) as page:
        await wait_for_startup(page)
        await page.press("tab")
        await page.expect_state("tab", "axe")
        await _wait_for_cluster(page, "launch-context-bar-axe", pill="opus-5@high")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "launch_context_bar_services_120x40",
            title="ACE launch-context cluster on the Services status row",
        )


async def test_launch_context_bar_override_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=agents())
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 12, 12, 3, 0))
    quiet_top_bar(monkeypatch, default_override=_until_cleared_override())
    _pin_launch_default(monkeypatch)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(120, 40),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        bar = await _wait_for_cluster(
            page, "launch-context-bar-agents", pill="CLAUDE(opus-5)@high ∞"
        )
        await wait_for_state(
            page,
            lambda: (
                bar.query_one("#launch-model-label", Static).render().plain
                == "override "
            ),
            description="override lane label",
        )
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "launch_context_bar_override_120x40",
            title="ACE launch-context cluster with an active default override",
        )


async def test_launch_context_bar_compact_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch)
    quiet_top_bar(monkeypatch)
    _pin_launch_default(monkeypatch)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(60, 24),
    ) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        bar = await _wait_for_cluster(
            page, "launch-context-bar-artifacts", pill="opus-5@high"
        )
        await wait_for_state(
            page,
            lambda: bar.density == "compact",
            description="compact cluster density",
        )
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "launch_context_bar_compact_60x24",
            title="ACE launch-context cluster compact at 60 columns",
        )


async def test_launch_context_bar_full_density_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, axe_data=axe_bgcmd_data())
    quiet_top_bar(monkeypatch)
    _pin_launch_default(monkeypatch)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(160, 40),
    ) as page:
        await wait_for_startup(page)
        await page.press("tab")
        await page.expect_state("tab", "axe")
        bar = await _wait_for_cluster(
            page, "launch-context-bar-axe", pill="opus-5@high"
        )
        await wait_for_state(
            page,
            lambda: bar.density == "full",
            description="full cluster density",
        )
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "launch_context_bar_full_density_160x40",
            title="ACE launch-context cluster full density at 160 columns",
        )


async def test_launch_context_bar_agents_full_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch, agents=agents())
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 12, 12, 3, 0))
    quiet_top_bar(monkeypatch)
    _pin_launch_default(monkeypatch)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(160, 40),
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        await _wait_for_cluster(page, "launch-context-bar-agents", pill="opus-5@high")
        page.app._agent_runner_capacity = RunnerCapacitySnapshot(
            effective_limit=10.0,
            occupied_capacity=7.0,
            source="authoritative",
        )
        page.app._update_agents_info_panel()
        load = page.app.query_one("#agent-load-indicator", AgentLoadIndicator)
        await wait_for_state(
            page,
            lambda: "7/10" in load.render().plain,
            description="pinned runner load gauge 7/10",
        )
        bar = page.app.query_one("#launch-context-bar-agents", LaunchContextBar)
        await wait_for_state(
            page,
            lambda: bar.density == "full" and load.density == "full",
            description="full right-side density at 160 columns",
        )
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "launch_context_bar_agents_full_160x40",
            title="ACE Agents status row full density with load gauge at 160 columns",
        )


@pytest.mark.parametrize(
    ("width", "breakdown", "name"),
    [
        (
            180,
            "(1 c8, 1 c12, 3 c6, 2 c5, 2 c*)",
            "launch_context_bar_queue_lanes_180x40",
        ),
        (120, "(1 c8, 8 c*)", "launch_context_bar_queue_lanes_folded_120x40"),
    ],
)
async def test_launch_context_bar_queue_lanes_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    breakdown: str,
    name: str,
) -> None:
    """A mixed queue names its budgets with room, and pools them without."""
    patch_startup_loaders(monkeypatch, agents=agents())
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 12, 12, 3, 0))
    quiet_top_bar(monkeypatch)
    _pin_launch_default(monkeypatch)

    async with AcePage(query='"visual"', patches=patches(), size=(width, 40)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 3)
        await _wait_for_cluster(page, "launch-context-bar-agents", pill="opus-5@high")
        page.app._agent_runner_capacity = RunnerCapacitySnapshot(
            effective_limit=8.0,
            occupied_capacity=6.0,
            queued_count=9,
            source="authoritative",
            queue_lanes=(
                CapacityQueueLane(None, 1, limit=8.0),
                CapacityQueueLane("1.5x", 1, True, limit=8.0, units=12.0),
                CapacityQueueLane("6", 3),
                CapacityQueueLane("5", 2),
                CapacityQueueLane("4", 1),
                CapacityQueueLane("0", 1),
            ),
        )
        page.app._update_agents_info_panel()
        panel = page.app.query_one("#agent-info-panel", AgentInfoPanel)
        await wait_for_state(
            page,
            lambda: f"9 queued {breakdown}" in panel.render_line(0).text,
            description=f"queued breakdown {breakdown}",
        )
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page, name, title=f"ACE Agents status row queue budgets at {width} columns"
        )
