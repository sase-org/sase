"""Shared fixtures for settlement followup tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.turns.followup import FollowupLaunchResult

__all__ = ["fake_launcher", "write_response"]


def write_response(
    bundle_path: Path,
    selected_option_ids: tuple[str, ...],
    *,
    result: dict[str, Any] | None = None,
) -> None:
    response = {
        "selected_option_ids": list(selected_option_ids),
        "source": "test",
        "responded_at_unix": 1_787_000_000.0,
        "result": result or {},
        "option_results": [],
    }
    (bundle_path / "response.json").write_text(
        json.dumps(response, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def fake_launcher(
    artifacts_dir: str, meta: dict[str, Any], **kwargs: Any
) -> FollowupLaunchResult:
    """Mimic a real launcher's side effect of persisting the agent field.

    ``settle_turn_claim_and_followup`` only records the launch *outcome*
    itself -- persisting the agent name is the launcher's own job (done via
    ``record_followup_launched``), so a fake standing in for a real launcher
    must do it too, or ``gate_followup_agent`` never reaches ``meta``/disk.
    """
    del kwargs
    from sase.axe.run_agent_helpers_artifacts import update_meta_field

    meta["gate_followup_agent"] = "lane--1"
    update_meta_field(artifacts_dir, "gate_followup_agent", "lane--1")
    return FollowupLaunchResult(launched=True, agent_name="lane--1")
