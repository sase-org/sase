"""PNG snapshots for promoted task-type sections in the Agents BEAD lane."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_associated_plan import (
    _AgentPlanEnrichment,
    _plan_free_bead_summary,
)
from sase.ace.tui.models.fold_scale import AGENT_FOLD_SCALE
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.widgets.prompt_panel._agent_bead_section import (
    ResponsiveBeadSection,
    bead_detail_level,
)
from tests._bead_attachment_fixtures import attachment
from tests.ace.tui._bead_section_fixtures import bob_issue, install_bob_task_type
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


@pytest.fixture(autouse=True)
def _bob_task_type(monkeypatch: pytest.MonkeyPatch) -> None:
    install_bob_task_type(monkeypatch)


class _LaneExporter:
    """Render the redo lane alone, at rest and then expanded."""

    def __init__(self, width: int) -> None:
        self._width = width

    def export_svg(self, title: str | None = None, simplify: bool = True) -> str:
        del simplify
        console = Console(
            record=True,
            width=self._width,
            force_terminal=True,
            color_system="truecolor",
            file=StringIO(),
        )
        summary = _plan_free_bead_summary(bob_issue())
        for level in (FoldLevel.COLLAPSED, FoldLevel.EXPANDED):
            detail = bead_detail_level(level, AGENT_FOLD_SCALE)
            console.print(ResponsiveBeadSection(summary, detail=detail))
        return console.export_svg(title=title or "", unique_id="bead-sections")


@pytest.mark.parametrize("width", [80, 44])
def test_redo_bead_lane_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    width: int,
) -> None:
    ace_png_visual.assert_page_png(
        _LaneExporter(width),
        f"agents_bead_sections_redo_{width}col",
        title="BEAD lane sections",
    )


class _HintedLaneExporter:
    """Render a lane with ``v`` markers on, at rest and then expanded."""

    def export_svg(self, title: str | None = None, simplify: bool = True) -> str:
        del simplify
        console = Console(
            record=True,
            width=80,
            force_terminal=True,
            color_system="truecolor",
            file=StringIO(),
        )
        issue = bob_issue(
            fields={"bob_task": "Title\n\nNotes:\n- image-1.png\n- See trace.zip."}
        )
        files = (
            attachment("image-1.png", b"x" * 2048, image=(40, 20), visibility="public"),
            *(attachment(f"run-{number}.log") for number in range(1, 5)),
            attachment("trace.zip"),
        )
        summary = replace(_plan_free_bead_summary(issue), attachments=files)
        for level in (FoldLevel.COLLAPSED, FoldLevel.EXPANDED):
            section = ResponsiveBeadSection(
                summary, detail=bead_detail_level(level, AGENT_FOLD_SCALE)
            )
            names = section.visible_attachment_names()
            section.attachment_hints = {
                name: number for number, name in enumerate(names, start=1)
            }
            console.print(section)
        return console.export_svg(title=title or "", unique_id="bead-attachments")


def test_bead_lane_attachment_hints_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    ace_png_visual.assert_page_png(
        _HintedLaneExporter(),
        "agents_bead_sections_attachment_hints_80col",
        title="BEAD lane attachments",
    )


async def test_agents_bead_sections_resting_lane_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    issue = bob_issue()
    enrichment = _AgentPlanEnrichment("task", _plan_free_bead_summary(issue), None, ())
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-bob-redo",
        project_file="/workspace/sase/visual_project.sase",
        status="RUNNING",
        start_time=datetime(2026, 8, 1, 14, 0, 0),
        raw_suffix="20260801140000",
        agent_name=issue.id,
        step_type="bash",
        workspace_dir=str(tmp_path),
        llm_provider="codex",
        model="gpt-5",
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_display_header_summary."
        "resolve_agent_plan_enrichment",
        lambda *_args, **_kwargs: enrichment,
    )
    patch_startup_loaders(monkeypatch, agents=[agent])

    async with AcePage(query='"visual-bob-redo"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_svg_contains(page, "Bob Task:")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_bead_sections_resting_120x40",
            title="ACE agents BEAD lane sections",
        )
