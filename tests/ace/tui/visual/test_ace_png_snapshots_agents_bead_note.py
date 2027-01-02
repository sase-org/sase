"""ACE PNG snapshots of Add note on the Agents tab: its key and its dialog."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent
from sase.bead.changes.interrupt import InterruptChoice
from sase.bead.changes.outlook import NoteOutlook
from sase.bead.model import Issue
from sase.monitor_state import monitor_state_bucket
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    page_svg_text,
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
from tests.ace.tui.widgets._agent_display_helpers import make_agent

pytestmark = pytest.mark.visual


def _row(name: str, minute: int, **fields: Any) -> Agent:
    started = datetime(2026, 7, 6, 11, minute)
    return make_agent(
        **{
            "cl_name": name,
            "agent_name": name,
            "project_file": "/workspace/sase/visual_project.sase",
            "start_time": started,
            "run_start_time": started,
            "raw_suffix": f"2026070611{minute:02}00",
            "llm_provider": "codex",
            "model": "gpt-5",
            **fields,
        }
    )


def _waiting_session() -> list[Agent]:
    """Return an agent on a bead whose last turn waits on a running monitor."""
    turn = {"bead_id": "alpha-open", "agent_session": "exporter", "status": "TESTING"}
    root = _row(
        "exporter",
        50,
        agent_name="exporter--0",
        agent_session_role="root",
        role_suffix="--0",
        **turn,
    )
    monitor = _row(
        "exporter--mon",
        52,
        agent_session_role="monitor",
        role_suffix="--mon",
        parent_timestamp=root.raw_suffix,
        status_bucket=monitor_state_bucket("running"),
        monitor_id="mon-1",
        monitor_state="running",
        monitor_label="just check",
        monitor_start_status="TESTING",
        monitor_stop_status="TESTED",
        **turn,
    )
    root.followup_agents = [monitor]
    rows = [root, monitor]
    apply_status_overrides(rows)
    return rows


async def _open_agents_tab(page: AcePage, selected: str) -> None:
    await wait_for_startup(page)
    [page.app.current_idx] = [
        index for index, row in enumerate(page.app._agents) if row.cl_name == selected
    ]
    await wait_for_visual_idle(page)


@pytest.fixture
def _agents(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_startup_loaders(
        monkeypatch, agents=[*_waiting_session(), _row("reviewer", 40)]
    )
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 6, 12, 0))


@pytest.mark.usefixtures("_agents")
@pytest.mark.parametrize(
    ("selected", "offered"),
    [("exporter", True), ("reviewer", False)],
    ids=["bead", "no_bead"],
)
async def test_agents_bead_note_footer_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture, selected: str, offered: bool
) -> None:
    async with AcePage(
        query='"visual"', patches=patches(), initial_tab="agents"
    ) as page:
        await _open_agents_tab(page, selected)
        await page.press("comma")
        await wait_for_svg_contains(page, "metadata search")
        await wait_for_visual_idle(page)

        assert ("bead note" in page_svg_text(page)) is offered
        assert ("view bead" in page_svg_text(page)) is offered
        ace_png_visual.assert_page_png(
            page,
            f"agents_bead_note_footer_{'bead' if offered else 'no_bead'}_120x40",
            title="ACE Agents leader keys",
        )


@pytest.mark.usefixtures("_agents")
async def test_agents_bead_note_dialog_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.actions.bead_note_flow.find_bead_for_note",
        lambda _project, bead_id: (
            tmp_path,
            Issue(id=bead_id, title="Return JSON from the exporter"),
        ),
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.bead_note_flow.find_note_outlook",
        lambda _checkout, _issue: NoteOutlook(
            "monitoring", "exporter", "exporter sees this when its monitor finishes."
        ),
    )
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_choice",
        lambda _issue: InterruptChoice(
            "mon-1", "Stop `just check` now (8m so far)", "just check", "exporter"
        ),
    )
    async with AcePage(
        query='"visual"', patches=patches(), initial_tab="agents"
    ) as page:
        await _open_agents_tab(page, "exporter")
        await page.press("comma", "n")
        await page.expect_modal("BeadNoteModal")
        await page.press(*"Use tests/fixtures/new instead.")
        await wait_for_svg_contains(page, "8m so far")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "agents_bead_note_dialog_120x40",
            title="ACE Add note over the Agents tab",
        )
