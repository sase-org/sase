"""Project labels in agent and clan memory reads and the note card."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals.memory_panel import MemoryPanel
from sase.ace.tui.models.agent import Agent, AgentType
from sase.memory.read_log import (
    MemoryReadEvent,
    MemoryReaderCount,
    MemoryReadPathSummary,
)
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget
from tests.ace.tui.modals.memory_panel_test_helpers import (
    install_fixed_load,
    memory_note,
    scope_ref,
    scope_snapshot,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_clan_fixtures import epic_clan_agents
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    choose_agent_metadata_view,
    pin_agents_visual_now,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture
from tests.ace.tui.widgets._agent_memory_reads_helpers import (
    make_memory_read_event,
    pin_memory_reads_timezone,
)

pytestmark = pytest.mark.visual

_BOB = "gh_demo__bob"
_DEV = "gh_demo__dev"
_SASE = "gh_demo__sase"


@pytest.fixture(autouse=True)
def _pin_projects(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = ProjectTagCatalog(
        targets=(
            ProjectTagTarget(_BOB, "bob-cli", accent="#CA545A"),
            ProjectTagTarget(_DEV, "dev", accent="#1485A1"),
            ProjectTagTarget(_SASE, "sase", accent="#6F8312"),
        )
    )
    monkeypatch.setattr(
        "sase.ace.tui.memory_project_chip.peek_project_tag_catalog", lambda: catalog
    )
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 12, 15, 0))
    pin_memory_reads_timezone(monkeypatch)


def _read(target: str | None, path: str, reason: str, minute: int) -> MemoryReadEvent:
    event = make_memory_read_event(
        canonical_path=path,
        timestamp=f"2026-07-17T12:{minute:02d}:00+00:00",
        reason=reason,
    )
    return replace(
        event,
        project="dev",
        target_project=target,
        target_kind="project" if target else None,
        target_root=f"/workspace/{target}" if target else None,
    )


@pytest.mark.parametrize("width", [120, 70])
async def test_memory_projects_lane_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual",
        project_file="/workspace/dev/dev.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 17, 12, 0, 0),
        raw_suffix="20260717120000",
        agent_name="capture.review",
        step_type="bash",
        llm_provider="codex",
        model="gpt-5",
    )
    events = [
        _read(_BOB, "cli_rules.md", "Check the capture command flags", 14),
        _read(
            _BOB,
            "workflows/capture_queue_background_processing_and_retry_rules.md",
            "Review retry behavior",
            12,
        ),
        _read(None, "cli_rules.md", "Check local flags", 10),
    ]
    patch_startup_loaders(monkeypatch, agents=[agent], memory_reads=events)
    async with AcePage(query='"visual"', patches=patches(), size=(width, 40)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await choose_agent_metadata_view(page)
        await page.press("Z")
        await wait_for_svg_contains(page, "bob-cli")
        await wait_for_svg_contains(page, "Check local flags")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            f"agents_memory_projects_{width}x40",
            title="ACE MEMORY lane with local and foreign reads",
        )


async def test_memory_projects_clan_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [
        _read(_BOB, "cli_rules.md", "Check capture flags", 12),
        _read(_SASE, "cli_rules.md", "Check launch flags", 11),
    ]
    patch_startup_loaders(monkeypatch, agents=epic_clan_agents(), memory_reads=events)
    async with AcePage(query='"visual"', patches=patches(), size=(120, 50)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_svg_contains(page, "CLAN")
        await page.press("z", "z", "z", "z")
        await wait_for_svg_contains(page, "bob-cli")
        await wait_for_svg_contains(page, "cli_rules.md")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_memory_projects_120x50",
            title="ACE clan reads of same-named notes",
        )


async def test_memory_projects_card_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch)
    monkeypatch.setattr(
        "sase.ace.tui.modals.memory_panel_rendering_card.format_relative_time",
        lambda _: "2h ago",
    )
    ref = scope_ref(_BOB, "bob-cli")
    note = memory_note(
        "cli_rules",
        description="Command conventions for the capture queue.",
        body="Use the same flags for capture and replay.",
    )
    summary = MemoryReadPathSummary(
        canonical_path="cli_rules.md",
        read_count=57,
        distinct_agent_count=24,
        last_read_at="2026-07-17T10:14:00+00:00",
        last_agent="capture.review",
        last_reason="Check the capture command flags",
        owner=_BOB,
        last_reader_project=_DEV,
        foreign_read_count=15,
        foreign_readers=(MemoryReaderCount(_DEV, 9), MemoryReaderCount(_SASE, 6)),
    )
    snapshot = scope_snapshot(ref, (note,), read_summaries={"cli_rules.md": summary})
    install_fixed_load(monkeypatch, (ref,), {_BOB: snapshot})
    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        page.app.push_screen(MemoryPanel(initial_note=note.relative_path))
        await page.expect_modal("MemoryPanel")
        await wait_for_svg_contains(page, "from other projects")
        await wait_for_svg_contains(page, "capture.review")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "memory_panel_project_reads_120x40",
            title="ACE Memory card with foreign readers",
        )
