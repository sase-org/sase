"""Beads pane task launch refuses active dependency blockers."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from sase.ace.tui.actions._artifacts_beads_launch import (
    ArtifactsBeadsLaunchActionsMixin,
)
from sase.ace.tui.actions._proc_action_types import TrackedProcResult
from sase.ace.tui.widgets.artifacts.beads_list import BeadRow
from sase.bead.model import Status
from sase.bead.task_launch import TaskLaunchBlocked
from tests.ace.tui._artifacts_beads_helpers import snapshot


def _ready_row(tmp_path: Any) -> tuple[Any, BeadRow]:
    value = snapshot(tmp_path)
    ready = next(item.issue for item in value.tasks if item.issue.id == "alpha-ready")
    ready.status = Status.READY
    row = BeadRow(
        kind="task",
        row_id="task:alpha-ready",
        project="alpha",
        issue=ready,
    )
    return value, row


def _capture_launch_task(tmp_path: Any) -> Any:
    value, row = _ready_row(tmp_path)
    captured: dict[str, Any] = {}

    class _LaunchApp(ArtifactsBeadsLaunchActionsMixin):
        def notify(self, message: str, severity: str | None = None) -> None:
            del message, severity

        def _submit_beads_task(self, pane: Any, **kwargs: Any) -> None:
            del pane
            captured.update(kwargs)

        def _selected_bead(self) -> tuple[Any, BeadRow]:
            return SimpleNamespace(snapshot=value), row

    app = _LaunchApp()
    app.action_beads_launch_work()
    return captured["task"]


def test_task_launch_worker_returns_teaching_message_when_blocked(
    tmp_path: Any,
) -> None:
    task = _capture_launch_task(tmp_path)
    blocked = TaskLaunchBlocked("alpha-ready", ["sase-1"])
    with patch(
        "sase.bead.task_launch.submit_task_launch_for_project",
        side_effect=blocked,
    ):
        result = task()

    assert isinstance(result, TrackedProcResult)
    assert result.success is False
    assert "alpha-ready waits on sase-1" in result.message
    assert "sase bead dep rm" in result.message
    assert result.error is not None
    assert "sase bead dep rm" in result.error


def test_task_launch_worker_submits_when_unblocked(tmp_path: Any) -> None:
    task = _capture_launch_task(tmp_path)
    launched = SimpleNamespace(proc_id="proc-1")
    with (
        patch(
            "sase.bead.task_launch.submit_task_launch_for_project",
            return_value=launched,
        ),
        patch("sase.bead.task_gate.cancel_task_triage") as cancel,
    ):
        result = task()

    assert isinstance(result, TrackedProcResult)
    assert result.success is True
    assert result.payload == "proc-1"
    cancel.assert_called_once_with("alpha", "alpha-ready", reason="launched_from_ace")
