"""PNG snapshot of a coder that runs under its role's share of the machine.

The planner and the gate of the session are over. The coder and the session both show
``▰4 c24*``, and the coder's header says how the 24 was worked out.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_styled_text_contains,
    page_svg_text,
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

_ROOT = "20261230140000"


def _rows() -> list[Agent]:
    """Return a session with a finished planner and gate, and a running coder."""

    def row(name: str, minute: int, role: str, **fields: object) -> Agent:
        stamp = f"2026123014{minute:02d}00"
        started = datetime(2026, 12, 30, 14, minute, 0)
        values: dict[str, object] = {
            "agent_type": AgentType.RUNNING,
            "cl_name": "visual-role-limit",
            "project_file": "/workspace/sase/visual_project.sase",
            "start_time": started,
            "run_start_time": started,
            "raw_suffix": stamp,
            "artifacts_dir": f"/workspace/sase/artifacts/ace-run/{stamp}",
            "agent_name": name,
            "agent_session": "dev-5p",
            "agent_session_role": role,
            "parent_timestamp": None if stamp == _ROOT else _ROOT,
            "llm_provider": "claude",
            "model": "opus",
            **fields,
        }
        return Agent(**values)  # type: ignore[arg-type]

    coder = row(
        "dev-5p--code",
        20,
        "code",
        status="WORKING PLAN",
        pid=6320,
        queue_weight=4.0,
        queue_weight_explicit=True,
    )
    coder.set_queue_capacity(None, multiplier=0.75, role="worker")
    root = row(
        "dev-5p--plan",
        0,
        "root",
        agent_type=AgentType.WORKFLOW,
        status="WORKING PLAN",
        pid=None,
        role_suffix="--plan",
        workflow="ace(run)-20261230_140000",
        appears_as_agent=True,
        plan_chain_root=True,
    )
    planner = row(
        "dev-5p--plan",
        0,
        "plan",
        # A step has its own name, or it would be the same row as its session.
        cl_name="plan",
        agent_type=AgentType.WORKFLOW,
        status="DONE",
        pid=None,
        role_suffix="--plan",
        stop_time=datetime(2026, 12, 30, 14, 12, 0),
        parent_workflow=root.workflow,
        parent_appears_as_agent=True,
        step_name="plan",
        step_type="agent",
        step_index=0,
        total_steps=1,
    )
    root.runtime_children.append(planner)
    rows = [
        root,
        planner,
        row(
            "dev-5p--gate",
            12,
            "gate",
            status="APPROVED",
            pid=None,
            gate_id="g123abc456def",
            gate_kind="approval",
            gate_state="answered",
            gate_start_status="APPROVE",
            gate_stop_status="APPROVED",
            gate_label="Approve the plan",
            stop_time=datetime(2026, 12, 30, 14, 20, 0),
        ),
        coder,
    ]
    apply_status_overrides(rows)
    return rows


async def test_role_share_on_a_running_coder_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 12, 30, 14, 40, 0))
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 32)
    patch_startup_loaders(monkeypatch, agents=_rows())
    async with AcePage(query='"visual"', patches=patches(), size=(180, 40)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_visual_idle(page)
        # By status, the running coder comes right under its session.
        await page.press("o")
        await page.press("s")
        await wait_for_visual_idle(page)
        await page.press("l")
        await wait_for_visual_idle(page)
        for _ in range(len(page.app._agents) + 1):
            if page.app._agents[page.app.current_idx].agent_name == "dev-5p--code":
                break
            await page.press("j")
            await wait_for_visual_idle(page)
        assert page.app._agents[page.app.current_idx].agent_name == "dev-5p--code"
        await page.press("d")
        await wait_for_visual_idle(page)

        assert_page_svg_styled_text_contains(page, "▰4 c24* (WORKING PLAN)")
        assert page_svg_text(page).count("▰4") >= 2
        assert [row.agent_name for row in page.app._agents] == [
            "dev-5p--plan",
            "dev-5p--plan",
            "dev-5p--gate",
            "dev-5p--code",
        ]
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        detail = " ".join((prompt_header_and_body_text(prompt) or "").split())
        assert (
            "Queue: holds 4 of the machine's 32 units · own limit 24* = 0.75x of the "
            "machine limit 32, from the worker role" in detail
        )
        ace_png_visual.assert_page_png(
            page,
            "agents_role_capacity_running_coder_180x40",
            title="ACE agents role capacity: running coder",
        )
