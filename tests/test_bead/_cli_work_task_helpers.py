"""Shared fixture for the standalone task-bead ``sase bead work`` tests."""

from __future__ import annotations

import pytest

from sase.bead.work import VCSLaunchContext


@pytest.fixture(autouse=True)
def task_vcs_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )
