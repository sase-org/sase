"""Shared builders for the ``sase plan approve`` CLI approval tests.

Not a conftest so files opt in by importing the helpers directly. Names are
public so the ``test_plan_approve_cli*`` split modules can share them without
importing ``_``-prefixed names across files.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from sase.ace.tui.models.agent import Agent, AgentType
from sase.core.time import get_timezone
from sase.notifications.models import Notification
from sase.notifications.store import append_notification
from tests.plan_validation_helpers import VALID_EPIC_PLAN

_LIVE_AGENT_TS = "20260613120000"


def make_response_dir(root: Path, name: str = "plan_approval") -> Path:
    path = root / "agent" / name
    path.mkdir(parents=True)
    (path / "plan_request.json").write_text("{}", encoding="utf-8")
    return path


def write_plan_file(root: Path, name: str = "plan.md") -> Path:
    path = root / name
    path.write_text(VALID_EPIC_PLAN, encoding="utf-8")
    return path


def append_plan_notification(
    notification_id: str,
    plan_file: Path,
    response_dir: Path,
    *,
    project_dir: Path | None = None,
    agent_project_file: Path | None = None,
    agent_cl_name: str = "demo-cl",
    agent_name: str = "planner",
    agent_timestamp: str | None = _LIVE_AGENT_TS,
) -> None:
    action_data = {
        "response_dir": str(response_dir),
        "agent_cl_name": agent_cl_name,
        "agent_name": agent_name,
    }
    if project_dir is not None:
        action_data["project_dir"] = str(project_dir)
    if agent_project_file is not None:
        action_data["agent_project_file"] = str(agent_project_file)
    if agent_timestamp:
        action_data["agent_timestamp"] = agent_timestamp
    append_notification(
        Notification(
            id=notification_id,
            timestamp=datetime.now(get_timezone()).isoformat(),
            sender="plan",
            files=[str(plan_file)],
            action="PlanApproval",
            action_data=action_data,
        )
    )


def _live_agent() -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-cl",
        project_file="/tmp/demo-project.sase",
        status="PLAN",
        start_time=None,
        raw_suffix=_LIVE_AGENT_TS,
        agent_name="planner",
        workspace_dir="/work/demo-project",
    )


@pytest.fixture(autouse=True)
def visible_plan_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.main.plan_candidates._load_live_plan_agents_for_notifications",
        lambda notifications: (_live_agent(),),
    )
