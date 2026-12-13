"""Shared support for the private TUI key seam test modules."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from sase.ace.tui._app_watchers_footprint import FootprintTuiMixin
from sase.ace.tui.models.agent import Agent, AgentType
from tests.footprint._tui_recorder import TuiRecorder, bundled_registry

Hits = Counter[tuple[str, str]]


@pytest.fixture()
def hits(monkeypatch: pytest.MonkeyPatch) -> Hits:
    """Count every ``tui:`` hit the running app records."""
    counted: Hits = Counter()

    def count(_self: object, feature_id: str, via: str) -> None:
        if feature_id.startswith("tui:"):
            counted[(feature_id, via)] += 1

    monkeypatch.setattr(FootprintTuiMixin, "_footprint_bump", count)
    return counted


def agent(name: str) -> Agent:
    result = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/footprint.sase",
        status="DONE",
        start_time=None,
        response_path=f"/workspace/chats/{name}.md",
        project_display_name="SASE",
    )
    result.presented_agent_name = name
    return result


def pane_stub(owner: type, recorder: TuiRecorder, scope: str, **attributes: Any) -> Any:
    """Build *owner* without mounting it, with its actions stubbed out."""

    def nothing(_self: object) -> None: ...

    actions = {
        name: nothing
        for name in dir(owner)
        if name.startswith("action_") and callable(getattr(owner, name))
    }
    stub_type = type(
        owner.__name__, (owner,), {**actions, "app": recorder, **attributes}
    )
    pane = stub_type.__new__(stub_type)
    pane.__dict__["_keymaps"] = getattr(bundled_registry(), scope)
    return pane
