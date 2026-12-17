"""Builders for live ``AgentListEntry`` rows in drain/show tests."""

from __future__ import annotations

from typing import Any

from sase.integrations._agent_list_entry_models import AgentListEntry, AgentWaitInfo


def live_entry(**overrides: Any) -> AgentListEntry:
    """Return a list-view row with test defaults."""
    fields: dict[str, Any] = {
        "name": "sase-1yx.10",
        "project": "sase",
        "pid": 4242,
        "model": "gpt-5",
        "provider": "codex",
        "provider_badge": "C",
        "workspace_num": 3,
        "duration": "1m",
        "duration_seconds": 60,
        "started_at": None,
        "finished_at": None,
        "prompt": "Do the work",
        "status": "WAITING",
        "status_bucket": "Waiting",
        "status_glyph": "…",
        "approve": False,
        "artifacts_dir": "/tmp/sase/artifacts/ace-run/20261217120000",
        "wait": AgentWaitInfo(),
    }
    fields.update(overrides)
    return AgentListEntry(**fields)
