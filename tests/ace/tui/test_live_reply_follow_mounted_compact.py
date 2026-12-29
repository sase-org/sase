"""A compact running row keeps its live Reply across roster replacements."""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models import _projected_record as projected_record
from sase.ace.tui.models._projected_record_load import _ProjectedSelectionDetail
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from sase.core.agent_scan_wire import AgentArtifactRecordWire, AgentMetaWire
from tests.ace.tui._live_reply_follow_mounted_helpers import (
    reply_card_text,
    wait_for_page,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_visual_idle,
)


def _claim_merged_agent(artifacts_dir: Path) -> Agent:
    """Return a running row as the list leaves it after folding in its claim."""
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="compact-stream",
        project_file="/tmp/compact-stream.sase",
        status="RUNNING",
        start_time=datetime(2026, 10, 3, 12, 0, 0),
        raw_suffix="20261003120000-compact",
        agent_name="compact-stream",
        pid=12345,
        workspace_num=7,
        artifacts_dir=str(artifacts_dir),
        record_shape="list",
        index_record_dir=str(artifacts_dir),
    )


@pytest.mark.asyncio
async def test_compact_running_reply_follows_through_roster_replacement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    artifacts_dir = tmp_path / "compact"
    artifacts_dir.mkdir()
    (artifacts_dir / "01_prompt.md").write_text("Stream it.\n", encoding="utf-8")
    reply = artifacts_dir / "live_reply.md"
    reply.write_text("opening words.\n", encoding="utf-8")
    reads: list[str | None] = []

    def load(artifact_dir: str | None, _requests: Any) -> _ProjectedSelectionDetail:
        reads.append(artifact_dir)
        return _ProjectedSelectionDetail(
            record=AgentArtifactRecordWire(
                project_name="compact-stream",
                project_dir="/tmp",
                project_file="/tmp/compact-stream.sase",
                workflow_dir_name="ace-run",
                artifact_dir=str(artifacts_dir),
                timestamp="20261003120000",
                agent_meta=AgentMetaWire(name="compact-stream"),
            )
        )

    monkeypatch.setattr(projected_record, "load_projected_selection_detail", load)
    roster = [_claim_merged_agent(artifacts_dir)]
    patch_startup_loaders(monkeypatch, agents=roster)

    async with AcePage(query='"compact-stream"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)
        panel = page.query_one_widget("#agent-prompt-panel", AgentPromptPanel)

        async def follow(text: str) -> None:
            await wait_for_page(
                page, lambda: panel._live_reply_source is not None, "live reply source"
            )
            with reply.open("a", encoding="utf-8") as handle:
                handle.write(f"{text}\n")
            panel._live_reply_last_probe = time.monotonic() - 2
            panel.maybe_probe_live_reply_drift()
            await wait_for_page(
                page, lambda: text in reply_card_text(page), f"reply shows {text!r}"
            )

        await follow("before the refresh.")
        assert reads == [str(artifacts_dir)]
        selected = page.app._agents[page.app.current_idx]
        assert (selected.record_shape, selected.pid) == ("full", 12345)
        assert selected.workspace_num == 7

        # A refresh replaces the row with an equal one that is compact again.
        config_generation = panel._live_reply_config_generation
        roster[:] = [_claim_merged_agent(artifacts_dir)]
        page.app._schedule_agents_async_refresh(source="test")
        await wait_for_page(
            page,
            lambda: page.app._agents[page.app.current_idx] is not selected,
            "replacement row",
        )
        assert "before the refresh." in reply_card_text(page)
        await wait_for_page(page, lambda: len(reads) >= 2, "replacement detail")
        await wait_for_page(
            page,
            lambda: panel._live_reply_config_generation > config_generation,
            "the full render to follow the replacement",
        )
        assert "before the refresh." in reply_card_text(page)
        await follow("after the refresh.")
        assert "before the refresh." in reply_card_text(page)
