"""PNG snapshots for the readable OUTPUT VARIABLES layout on one agent."""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent import Agent, AgentType
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
    pin_agents_visual_now,
    pin_decks_paged,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _agent() -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-readable-vars",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 12, 23, 9, 0, 0),
        stop_time=datetime(2026, 12, 23, 9, 9, 0),
        raw_suffix="20261223090000",
        agent_name="visual-readable-vars",
        output_variables={
            "NO_COMMIT_REASON": (
                "non_repository_work: the bead was a question; its answer was "
                "written to the Bob task with sase bob answer and no repository "
                "files needed to change"
            ),
            "artifacts": [
                {
                    "kind": "markdown",
                    "label": "research:202612/athena_root_disk_failure_forecast.md",
                    "ref": "file:explicit:c0f7db2a9551672a4b0f9160",
                }
            ],
            "grill_notes": [
                "Corrected the evidence to describe the installed Bob dry runs and "
                "editor checks, since no build, test or committed capture verified "
                "the checkout.",
                "Marked the change as breaking because an already successful "
                "`--clip` tag command would write clipboard content and change "
                "`JSON` kind.",
                "Clarified no-op edits.",
            ],
            "status": "ok",
        },
        llm_provider="codex",
        model="gpt-5",
    )


@pytest.mark.parametrize(("width", "height"), [(120, 40), (220, 40)])
async def test_agent_output_variables_readable_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    height: int,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 12, 23, 9, 9, 0))
    pin_decks_paged(monkeypatch)
    patch_startup_loaders(monkeypatch, agents=[_agent()])

    async with AcePage(
        query='"visual"', size=(width, height), patches=patches()
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "Corrected the evidence")
        ace_png_visual.assert_page_png(
            page,
            f"agents_output_variables_readable_{width}x{height}",
            title="ACE agents readable output variables",
        )
