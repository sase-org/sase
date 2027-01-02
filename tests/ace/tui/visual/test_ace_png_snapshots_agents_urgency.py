"""PNG snapshots of an agent's urgency level.

Shows a queued worker with U2, a running planner whose worker turns take U2, the wait
modal's list of levels, and the queued worker on a narrow terminal.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from textual.widgets import Input

from sase.ace.testing import AcePage
from sase.ace.tui.modals.wait_modal import WaitModal
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from tests._urgency_helpers import LIMIT, UrgentMachine
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_styled_text_contains,
    pin_agents_visual_now,
    prompt_header_and_body_text,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_state,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual

_NOW = datetime(2026, 12, 30, 14, 40, 0)


@pytest.fixture(autouse=True)
def urgent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ace_png_visual: object
) -> None:
    del ace_png_visual  # It sets up the home directory first.
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    UrgentMachine(monkeypatch)
    pin_agents_visual_now(monkeypatch, _NOW)
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: LIMIT)
    patch_startup_loaders(monkeypatch, agents=_rows())


def _rows() -> list[Agent]:
    """Return a 32-unit machine with 27 units in use and one queued worker."""

    def row(name: str, minute: int, **fields: object) -> Agent:
        stamp = f"2026123014{minute:02d}00"
        started = datetime(2026, 12, 30, 14, minute, 0)
        values: dict[str, object] = {
            "agent_type": AgentType.RUNNING,
            "cl_name": "visual-urgency",
            "project_file": "/workspace/sase/visual_project.sase",
            "status": "RUNNING",
            "start_time": started,
            "run_start_time": started,
            "raw_suffix": stamp,
            "artifacts_dir": f"/workspace/sase/artifacts/ace-run/{stamp}",
            "agent_name": name,
            "pid": 6500 + minute,
            "llm_provider": "claude",
            "model": "opus",
            **fields,
        }
        return Agent(**values)  # type: ignore[arg-type]

    queued = row(
        "queued",
        4,
        status="WAITING",
        run_start_time=None,
        queue_weight=4.0,
        queue_weight_explicit=True,
        wait_priority=8,
        wait_priority_urgency=2,
        slot_requested_at="2026-12-30T19:36:00Z",
        agent_role="worker",
        urgency_level=2,
        urgency_source="typed",
    )
    queued.set_queue_capacity(28, explicit=True, urgency_level=2, bounded=True)
    rows = [
        # 26 + 1 = 27 units in use on a 32-unit machine.
        row(
            "busy",
            0,
            queue_weight=26.0,
            queue_weight_explicit=True,
            agent_role="worker",
        ),
        row(
            "planner",
            1,
            agent_role="planner",
            urgency_level=2,
            urgency_source="typed",
        ),
        queued,
    ]
    apply_status_overrides(rows)
    return rows


async def _open(page: AcePage) -> None:
    await wait_for_startup(page)
    await page.press("shift+tab")
    await page.expect_state("tab", "agents")
    await wait_for_visual_idle(page)


async def _select(page: AcePage, name: str) -> str:
    """Select *name*'s row and return its detail text on one line."""
    for _ in range(len(page.app._agents) + 1):
        if page.app._agents[page.app.current_idx].agent_name == name:
            break
        await page.press("j")
        await wait_for_visual_idle(page)
    assert page.app._agents[page.app.current_idx].agent_name == name
    prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
    return " ".join((prompt_header_and_body_text(prompt) or "").split())


_QUEUED_FIELD = (
    "Queue: #1 of 1 · 4m in queue "
    "waiting for 3 units to free up (needs 4, 27 in use, own limit 28) "
    "own limit 28 = U2 · Active"
)


@pytest.mark.parametrize(
    ("name", "row", "expected"),
    [
        ("queued", "w4 U2 (QUEUED #1/1)", _QUEUED_FIELD),
        (
            "planner",
            "U2 (RUNNING) planner",
            "Queue: holds 1 of the machine's 32 units worker turns: U2",
        ),
    ],
)
async def test_urgency_level_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture, name: str, row: str, expected: str
) -> None:
    async with AcePage(query='"visual"', patches=patches(), size=(180, 40)) as page:
        await _open(page)
        assert expected in await _select(page, name)
        assert_page_svg_styled_text_contains(page, row)
        await page.press("d")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            f"agents_urgency_{name}_180x40",
            title=f"ACE agents urgency level: {name}",
        )


async def test_urgency_level_narrow_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    async with AcePage(query='"visual"', patches=patches(), size=(100, 40)) as page:
        await _open(page)
        assert _QUEUED_FIELD in await _select(page, "queued")
        await page.press("d")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_urgency_narrow_100x40",
            title="ACE agents urgency level on a narrow terminal",
        )


async def test_wait_modal_urgency_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    async with AcePage(query='"visual"', patches=patches(), size=(100, 40)) as page:
        await _open(page)
        await _select(page, "queued")
        await page.press("w")
        await page.expect_modal("WaitModal")
        modal = page.app.screen
        assert isinstance(modal, WaitModal)
        await wait_for_state(
            page, lambda: modal._has_urgency, description="urgency levels loaded"
        )
        modal.query_one("#urgency-input", Input).focus()
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "wait_modal_urgency_100x40",
            title="ACE wait modal urgency levels",
        )
