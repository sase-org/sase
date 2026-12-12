"""80×24 PNG snapshots for the Agents-tab withheld-escalation panel."""

from __future__ import annotations

from datetime import datetime
from xml.etree import ElementTree

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.actions.agents import _escalation_panel as panel
from sase.ace.tui.actions.agents._escalation_actions import RESULT_ASK_NOW
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_escalation_presentation import withheld_boundary_header
from sase.ace.tui.modals.agent_action_chooser_modal import AgentActionChooserModal
from tests.ace.tui.visual._ace_png_snapshot_helpers import wait_for_visual_idle
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _svg_text(page: AcePage) -> str:
    root = ElementTree.fromstring(page.export_svg(title="escalation panel assertion"))
    return "\n".join(
        "".join(element.itertext())
        for element in root.iter()
        if element.tag.rsplit("}", 1)[-1] == "text"
    ).replace("\xa0", " ")


def _incident() -> dict[str, object]:
    return {
        "incident_id": "visual-esc-1",
        "state": "launched",
        "trigger": "question",
        "to_rung": "@xlarge",
        "successor": "visual-escalated",
        "predecessor": "visual-asker",
        "payload": {
            "questions_json": [
                {
                    "question": "Ship the withheld questions now?",
                    "options": [{"label": "Yes"}, {"label": "Not yet"}],
                }
            ]
        },
    }


def _agent() -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-escalated",
        project_file="/workspace/project.sase",
        status="RUNNING",
        start_time=datetime(2026, 12, 12, 10, 0, 0),
        workspace_num=4,
        workspace_dir="/workspace/project_4",
        raw_suffix="20261212100000",
        agent_name="visual-escalated",
        llm_provider="claude",
        model="opus",
        escalation_incident=_incident(),
    )


async def test_agent_escalation_panel_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
) -> None:
    incident = _incident()
    agent = _agent()
    modal = AgentActionChooserModal(
        panel._choices(incident),
        title=panel._title(agent, incident),
        header=withheld_boundary_header(incident),
        section_subtitles={
            "escalation": "viewing does not launch or change anything",
        },
        primary_result=RESULT_ASK_NOW,
        initial_index=1,
        arm_delay_seconds=0.3,
        footer_text="j/k move · ⏎ select · s stop · a ask now · Esc",
    )
    async with AcePage(size=(80, 24)) as page:
        page.app.push_screen(modal, lambda _result: None)
        await page.expect_modal("AgentActionChooserModal")
        await page.wait_for(lambda _screen: "ESCALATION" in _svg_text(page))
        await wait_for_visual_idle(page)
        visible_text = _svg_text(page)
        assert "Ask now" in visible_text
        assert "Stop" in visible_text
        assert "Ship the withheld questions now?" in visible_text
        assert "viewing does not launch or change anything" in visible_text
        ace_png_visual.assert_page_png(
            page,
            "agent_escalation_panel_80x24",
            title="Agents-tab withheld escalation panel · agent_escalation_panel_80x24",
        )
