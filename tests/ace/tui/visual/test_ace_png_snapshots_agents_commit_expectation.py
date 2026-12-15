"""sase's TUI PNG visual snapshots for the commit-expectation chip and line."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_commit_expectation import AgentCommitExpectation
from tests.ace.tui.visual._ace_agents_final_png_snapshot_shared import (
    goto_agents,
    make_agent,
    pin_visual_time,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual

_BLOCKED_DETAIL = "migration needs prod approval first"
_DONE_DETAIL = "fix already landed in abc123 yesterday"


def _commit_agents(tmp_path: Path) -> list[Agent]:
    """Five settled coders: two loud, two dim, and one that committed."""
    views = {
        "migrator": AgentCommitExpectation(
            status="explained",
            loud=True,
            summary=f"NO COMMIT (blocked): {_BLOCKED_DETAIL}",
            reason_kind="blocked",
            detail=_BLOCKED_DETAIL,
        ),
        "watcher": AgentCommitExpectation(
            status="unexplained",
            loud=True,
            summary="NO COMMIT (unexplained): ended at --mon stopped",
            cause="ended at --mon stopped",
        ),
        "fixer": AgentCommitExpectation(
            status="explained",
            loud=False,
            summary=f"NO COMMIT (already_done): {_DONE_DETAIL}",
            reason_kind="already_done",
            detail=_DONE_DETAIL,
        ),
        "verifier": AgentCommitExpectation(
            status="optional_none",
            loud=False,
            summary="no commit (optional)",
        ),
        "lander": AgentCommitExpectation(
            status="met",
            loud=False,
            summary="commit expectation met: 1 commit",
        ),
    }
    agents: list[Agent] = []
    for suffix, (name, view) in zip("abcde", views.items(), strict=True):
        agent = make_agent(
            tmp_path, name=name, suffix=suffix, status="DONE", summary=None
        )
        agent.commit_expectation = view
        agents.append(agent)
    return agents


async def test_agents_commit_expectation_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pin_visual_time(monkeypatch)
    patch_startup_loaders(monkeypatch, agents=_commit_agents(tmp_path))
    async with AcePage(query='"visual"', size=(160, 40), patches=patches()) as page:
        await goto_agents(page, 5)
        assert_page_svg_contains(page, "no commit: blocked")
        assert_page_svg_contains(page, "no commit: unexplained")
        assert_page_svg_contains(page, "no commit: already done")
        assert_page_svg_contains(page, "no commit: optional")
        ace_png_visual.assert_page_png(
            page,
            "agents_commit_expectation_160x40",
            title="ACE agents commit-expectation chips and detail line",
        )
