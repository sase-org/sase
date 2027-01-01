"""PNG snapshots of turns that asked for a role while they ran.

Every golden shows the same rows, one per moment. Each one selects another row, so
its header shows that moment's ``Role:`` field.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from sase.core.agent_scan_wire_markers import finalizer_status_from_mapping
from sase.core.runner_slots.role_grant import (
    GRANT_HANDED_ON,
    GRANT_QUEUED,
    GRANTED_AT_ONCE,
)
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
_ENDED = "2026-12-30T19:31:00+00:00"
_REASON = "Run cargo test to confirm the claim race"


def _grant(how: str, **fields: object) -> dict[str, object]:
    return {
        "role": "worker",
        "weight": 4.0,
        "how": how,
        "reason": _REASON,
        "requested_at": _ASKED,
        "granted_at": None,
        "ended_at": None,
        **fields,
    }


def _rows(*, reason: str = _REASON) -> list[Agent]:
    """Return one turn for each moment, and a coder that never asked."""

    def row(name: str, minute: int, **fields: object) -> Agent:
        stamp = f"2026123014{minute:02d}00"
        started = datetime(2026, 12, 30, 14, minute, 0)
        values: dict[str, object] = {
            "agent_type": AgentType.RUNNING,
            "cl_name": "visual-roles",
            "project_file": "/workspace/sase/visual_project.sase",
            "status": "RUNNING",
            "start_time": started,
            "run_start_time": started,
            "raw_suffix": stamp,
            "artifacts_dir": f"/workspace/sase/artifacts/ace-run/{stamp}",
            "agent_name": name,
            "pid": 6300 + minute,
            "llm_provider": "claude",
            "model": "opus",
            **fields,
        }
        return Agent(**values)  # type: ignore[arg-type]

    heavy = {"queue_weight": 4.0, "queue_weight_explicit": True}
    finalizing = row("no-room", 1, role_grant=_grant(GRANT_HANDED_ON))
    finalizing.finalizer_status = finalizer_status_from_mapping(
        {
            "schema_version": 1,
            "phase": "executing",
            "instances": [{"id": "commit", "status": "running"}],
        }
    )
    asked = row(
        "in-line",
        2,
        status="DONE",
        pid=None,
        agent_session="in-line",
        agent_session_role="root",
        stop_time=datetime(2026, 12, 30, 14, 3, 0),
        role_grant=_grant(GRANT_HANDED_ON, ended_at=_ASKED),
    )
    rows = [
        row(
            "granted",
            0,
            **heavy,
            role_grant=_grant(GRANTED_AT_ONCE, granted_at=_ASKED, reason=reason),
        ),
        finalizing,
        asked,
        row(
            "in-line--worker",
            3,
            **heavy,
            status="WAITING",
            run_start_time=None,
            agent_session="in-line",
            agent_session_role="worker",
            parent_timestamp=asked.raw_suffix,
            slot_requested_at="2026-12-30T19:37:00Z",
            role_grant=_grant(GRANT_QUEUED),
        ),
        row(
            "turn-over",
            4,
            status="DONE",
            pid=None,
            stop_time=datetime(2026, 12, 30, 14, 31, 0),
            role_grant=_grant(GRANTED_AT_ONCE, granted_at=_ASKED, ended_at=_ENDED),
        ),
        row("plain-coder", 5, **heavy),
    ]
    apply_status_overrides(rows)
    return rows


def _pin(monkeypatch: pytest.MonkeyPatch, rows: list[Agent]) -> None:
    pin_agents_visual_now(monkeypatch, _NOW)
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 10)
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
    ("name", "row", "story"),
    [
        (
            "granted",
            "▰4 (RUNNING) ↑worker granted",
            f"Role: worker · asked and granted 14:02 · until this turn ends “{_REASON}” "
            "Queue: holds 4 of the machine's 10 units",
        ),
        (
            "no-room",
            "▰1 (FINALIZING) ↑worker ⊛",
            f"Role: worker · asked 14:02 · next turn waits for 4 units “{_REASON}” "
            "Queue: holds 1 of the machine's 10 units",
        ),
        (
            "in-line",
            "w4 (QUEUED #1/1) ↑worker",
            f"Role: worker · asked 14:02 · starts by itself when 4 units fit “{_REASON}” "
            "Queue: #1 of 1 · 3m in queue waiting for 3 units to free up",
        ),
        (
            "turn-over",
            "(DONE) turn-over",
            f"Role: worker · granted 14:02 · ended 14:31 “{_REASON}”",
        ),
        ("plain-coder", "▰4 (RUNNING) plain-coder", "Queue: holds 4 of the machine's"),
    ],
)
async def test_each_role_moment_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    row: str,
    story: str,
) -> None:
    _pin(monkeypatch, _rows())
    async with AcePage(query='"visual"', patches=patches(), size=(180, 40)) as page:
        await _open(page)
        detail = await _select(page, name)
        assert story in detail
        assert ("Role:" in detail) is (name != "plain-coder")
        assert_page_svg_styled_text_contains(page, row)
        await page.press("d")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            f"agents_role_grant_{name.replace('-', '_')}_180x40",
            title=f"ACE agents role request: {name}",
        )


@pytest.mark.parametrize(
    ("size", "reason", "snapshot"),
    [
        ((80, 32), _REASON, "agents_role_grant_narrow_80x32"),
        (
            (150, 40),
            f"{_REASON}, then run the whole workspace suite once more with the "
            "hermetic environment, because the first run may have read a stale "
            "index, and finish the plan with what both runs say",
            "agents_role_grant_long_reason_150x40",
        ),
    ],
)
async def test_role_field_wraps_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    reason: str,
    snapshot: str,
) -> None:
    _pin(monkeypatch, _rows(reason=reason))
    async with AcePage(query='"visual"', patches=patches(), size=size) as page:
        await _open(page)
        assert f"“{reason}”" in await _select(page, "granted")
        await page.press("d")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page, snapshot, title="ACE agents role request wraps"
        )
