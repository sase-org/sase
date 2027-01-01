"""PNG snapshots of ``%queue(..., role=...)`` in the deck header's ``Queue:`` field.

Shows a planner with a saved worker line, the same planner while borrowing
``worker``, a queued coder using the line, and the planner on a narrow terminal.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from sase.core.runner_slots.role_grant import GRANTED_AT_ONCE
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_styled_text_contains,
    pin_agents_visual_now,
    prompt_header_and_body_text,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual

_NOW = datetime(2026, 12, 30, 14, 40, 0)
# The visual suite runs on New York time.
_ASKED = "2026-12-30T19:02:00+00:00"
_QUEUE_ROLES = {"worker": {"queue_capacity_multiplier": 0.5, "priority": 20}}


def _grant() -> dict[str, object]:
    return {
        "role": "worker",
        "weight": 4.0,
        "how": GRANTED_AT_ONCE,
        "reason": "Run cargo test to confirm the claim race",
        "requested_at": _ASKED,
        "granted_at": _ASKED,
        "ended_at": None,
    }


def _rows() -> list[Agent]:
    """Return a 32-unit machine with 23 units in use and one queued coder."""

    def row(name: str, minute: int, **fields: object) -> Agent:
        stamp = f"2026123014{minute:02d}00"
        started = datetime(2026, 12, 30, 14, minute, 0)
        values: dict[str, object] = {
            "agent_type": AgentType.RUNNING,
            "cl_name": "visual-queue-roles",
            "project_file": "/workspace/sase/visual_project.sase",
            "status": "RUNNING",
            "start_time": started,
            "run_start_time": started,
            "raw_suffix": stamp,
            "artifacts_dir": f"/workspace/sase/artifacts/ace-run/{stamp}",
            "agent_name": name,
            "pid": 6400 + minute,
            "llm_provider": "claude",
            "model": "opus",
            **fields,
        }
        return Agent(**values)  # type: ignore[arg-type]

    coder_root = row(
        "queued-coder",
        2,
        status="DONE",
        pid=None,
        agent_session="queued-coder",
        agent_session_role="root",
        stop_time=datetime(2026, 12, 30, 14, 3, 0),
        agent_role="planner",
        queue_roles=_QUEUE_ROLES,
    )
    rows = [
        # 18 + 1 + 4 = 23 units in use on a 32-unit machine.
        row(
            "busy",
            0,
            queue_weight=18.0,
            queue_weight_explicit=True,
            agent_role="worker",
        ),
        row(
            "planner",
            1,
            agent_role="planner",
            queue_roles=_QUEUE_ROLES,
        ),
        row(
            "borrowing",
            3,
            queue_weight=4.0,
            queue_weight_explicit=True,
            agent_role="worker",
            role_grant=_grant(),
            queue_roles=_QUEUE_ROLES,
        ),
        coder_root,
        row(
            "queued-coder--code",
            4,
            status="WAITING",
            run_start_time=None,
            agent_session="queued-coder",
            agent_session_role="code",
            parent_timestamp=coder_root.raw_suffix,
            queue_weight=4.0,
            queue_weight_explicit=True,
            queue_capacity_multiplier=0.5,
            queue_capacity_explicit=True,
            wait_priority=20,
            wait_priority_explicit=True,
            slot_requested_at="2026-12-30T19:36:00Z",
            agent_role="worker",
            queue_roles=_QUEUE_ROLES,
        ),
    ]
    apply_status_overrides(rows)
    return rows


def _pin(monkeypatch: pytest.MonkeyPatch, rows: list[Agent]) -> None:
    pin_agents_visual_now(monkeypatch, _NOW)
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 32)
    patch_startup_loaders(monkeypatch, agents=rows)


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


@pytest.mark.parametrize(
    ("name", "row", "expected", "absent"),
    [
        (
            "planner",
            "▰1 (RUNNING) planner",
            "Queue: holds 1 of the machine's 32 units "
            "worker turns: own limit 16* = 0.5x of the machine limit 32 · priority 20",
            "Role:",
        ),
        (
            "borrowing",
            "▰4 (RUNNING) ↑worker borrowing",
            "Role: worker · asked and granted 14:02 · until this turn ends "
            "“Run cargo test to confirm the claim race” "
            "Queue: holds 4 of the machine's 32 units",
            "worker turns:",
        ),
        (
            "queued-coder",
            "w4 c16* (QUEUED #1/1 p20)",
            "Queue: #1 of 1 · 4m in queue · priority 20 "
            "waiting for 11 units to free up (needs 4, 23 in use, own limit 16*) "
            "16* = 0.5x of the machine limit 32",
            "worker turns:",
        ),
    ],
)
async def test_queue_role_views_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    row: str,
    expected: str,
    absent: str,
) -> None:
    _pin(monkeypatch, _rows())
    async with AcePage(query='"visual"', patches=patches(), size=(180, 40)) as page:
        await _open(page)
        detail = await _select(page, name)
        assert expected in detail
        assert absent not in detail
        assert_page_svg_styled_text_contains(page, row)
        await page.press("d")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            f"agents_queue_roles_{name.replace('-', '_')}_180x40",
            title=f"ACE agents queue role line: {name}",
        )


async def test_queue_role_planner_narrow_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pin(monkeypatch, _rows())
    async with AcePage(query='"visual"', patches=patches(), size=(120, 40)) as page:
        await _open(page)
        detail = await _select(page, "planner")
        assert (
            "worker turns: own limit 16* = 0.5x of the machine limit 32 · priority 20"
            in detail
        )
        await page.press("d")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_queue_roles_narrow_120x40",
            title="ACE agents queue role line wraps",
        )
