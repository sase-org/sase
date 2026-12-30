"""WORKSPACES lane memory-read status marker PNG visual snapshots."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.opened_workspaces import OpenedWorkspaceDisplayEvent
from sase.memory.read_log import MemoryReadEvent
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget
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

_BOB = "gh_demo__bob-cli"
_FLEET = "gh_demo__fleet"
_DEV = "gh_demo__dev"


@pytest.fixture(autouse=True)
def _pin_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = ProjectTagCatalog(
        targets=(
            ProjectTagTarget(_BOB, "bob-cli", accent="#CA545A"),
            ProjectTagTarget(_FLEET, "fleet", accent="#6F8312"),
            ProjectTagTarget(_DEV, "dev", accent="#1485A1"),
        )
    )
    monkeypatch.setattr(
        "sase.ace.tui.memory_project_chip.peek_project_tag_catalog", lambda: catalog
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_opened_workspaces.peek_project_tag_catalog",
        lambda: catalog,
    )
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 12, 50, 0))
    pin_memory_reads_timezone(monkeypatch)


def _bob_read(bob_dir: str) -> MemoryReadEvent:
    event = make_memory_read_event(
        canonical_path="AGENTS.md",
        timestamp="2026-07-17T12:41:07+00:00",
        reason="Change the capture queue from a dev plan",
        resolved_path="",
        selectors=("AGENTS.md",),
        resolved_targets=("AGENTS.md",),
    )
    return replace(
        event,
        project="dev",
        target_project=_BOB,
        target_kind="project",
        target_root=bob_dir,
    )


@pytest.mark.parametrize("width", [120, 70])
async def test_workspaces_memory_markers_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
) -> None:
    base = "/home/visual/.local/state/sase/workspaces/acme/dev/dev_3"
    bob_dir = f"{base}/sase/repos/external/projects/bob-cli"
    core_dir = f"{base}/sase/repos/linked/sase-core"
    fleet_dir = f"{base}/sase/repos/external/projects/fleet"
    nvim_dir = "/home/visual/.local/state/sase/workspaces/acme/dev/dev_19/sase/repos/linked/sase-nvim"
    plans_dir = f"{base}/sase/repos/plans"

    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual",
        project_file="/workspace/dev/dev.sase",
        status="DONE",
        start_time=datetime(2026, 7, 17, 12, 39, 0),
        stop_time=datetime(2026, 7, 17, 12, 48, 0),
        raw_suffix="20260717123900",
        agent_name="capture.review",
        workspace_dir=base,
        step_type="bash",
        llm_provider="codex",
        model="gpt-5",
        step_output={
            "meta_commits": [
                {
                    "sha": "abcdef1234567890",
                    "message": "fix(core): keep target query order stable",
                    "repo_name": "sase-core",
                    "repo_kind": "linked",
                    "cwd": core_dir,
                }
            ]
        },
    )
    workspaces = [
        OpenedWorkspaceDisplayEvent(
            name="bob-cli",
            workspace_dir=bob_dir,
            reason="Change the capture queue",
            opened_at="2026-07-17T12:40:58+00:00",
            kind="external",
            memory_prompted=True,
            memory_target_project=_BOB,
        ),
        OpenedWorkspaceDisplayEvent(
            name="sase-core",
            workspace_dir=core_dir,
            reason="Update target query sorting",
            opened_at="2026-07-17T12:42:10+00:00",
            kind="linked",
            memory_prompted=True,
            memory_target_project="sase-core",
        ),
        OpenedWorkspaceDisplayEvent(
            name="fleet",
            workspace_dir=fleet_dir,
            reason="Check alert routing config",
            opened_at="2026-07-17T12:44:20+00:00",
            kind="external",
            memory_prompted=True,
            memory_target_project=_FLEET,
        ),
        OpenedWorkspaceDisplayEvent(
            name="sase-nvim",
            workspace_dir=nvim_dir,
            reason="Compare syntax highlight groups",
            opened_at="2026-07-17T12:45:05+00:00",
            kind="linked",
            observed=True,
            workspace_num=19,
            memory_prompted=True,
            memory_target_project="sase-nvim",
        ),
        OpenedWorkspaceDisplayEvent(
            name="sase--plans",
            workspace_dir=plans_dir,
            reason="Inspect archived plan text",
            opened_at="2026-07-17T12:46:00+00:00",
            kind="linked",
            memory_prompted=False,
        ),
    ]
    patch_startup_loaders(
        monkeypatch,
        agents=[agent],
        memory_reads=[_bob_read(bob_dir)],
        opened_workspaces=workspaces,
    )
    async with AcePage(query='"visual"', patches=patches(), size=(width, 40)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await choose_agent_metadata_view(page)
        await page.press("Z")
        await wait_for_svg_contains(page, "memory read 12:41")
        await wait_for_svg_contains(page, "memory not read")
        await wait_for_svg_contains(page, "sase--plans")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            f"agents_workspaces_memory_markers_{width}x40",
            title="ACE WORKSPACES lane memory-read status markers",
        )
