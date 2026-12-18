"""TUI prompt and launch paths keep relaunch bead holds in sync."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sase.ace.tui.actions.agent_workflow._entry_relaunch import EntryRelaunchMixin
from sase.ace.tui.actions.agent_workflow._pending_launch import (
    begin_pending_launch,
    cancel_pending_launch,
    finish_pending_launch,
    restore_pending_launch_prompt,
)
from sase.ace.tui.actions.agent_workflow._prompt_bar_submit import PromptBarSubmitMixin
from sase.ace.tui.actions.agent_workflow._types import (
    PromptContext,
    RelaunchOperation,
    begin_prompt_session,
    invalidate_prompt_session,
)
from sase.ace.tui.widgets import PromptInputBar
from sase.bead.relaunch_hold import (
    acquire_relaunch_bead_holds,
    active_relaunch_held_beads,
    rename_relaunch_hold_proc_id,
    settle_relaunch_holds_for_proc,
    transition_relaunch_holds_to_launching,
)


def _context() -> PromptContext:
    return PromptContext(
        project_name="proj",
        cl_name="worker",
        project_file="/tmp/projects/proj/proj.sase",
        workspace_dir="/tmp/workspace",
        workspace_num=1,
        workflow_name="ace(run)-test",
        timestamp="test",
        history_sort_key="worker",
        display_name="worker",
        update_target="",
    )


def _targets(operation_id: str) -> list[dict[str, Any]]:
    from sase.core.paths import sase_home

    path = sase_home() / "relaunch_bead_holds" / f"{operation_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))["targets"]


def test_single_dismissable_kill_acquires_before_action_and_rolls_back(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("single relaunch")
    agent = SimpleNamespace(
        status="DONE",
        pid=None,
        display_name="worker",
        project_file="/tmp/projects/proj/proj.sase",
        cl_name="worker",
        is_project_agent=False,
        phase_bead_id="sase-1.2",
    )
    initiated: list[bool] = []

    def dismiss(_agent: object, *, on_settled: object = None) -> bool:
        assert active_relaunch_held_beads("proj") == frozenset({"sase-1.2"})
        return False

    app = SimpleNamespace(
        _dismiss_done_agent=dismiss,
        _edit_and_relaunch_agent=lambda *_args, **_kwargs: None,
        notify=lambda *_args, **_kwargs: None,
    )
    EntryRelaunchMixin._finish_kill_and_edit_agent(
        app,
        agent,
        object(),
        "%id(worker, bead=sase-1.2)\nDo work",
        relaunch_operation=operation,
        on_initiated=initiated.append,
    )

    assert initiated == [False]
    assert active_relaunch_held_beads("proj") == frozenset()


def test_keep_bar_launch_transitions_only_its_pane_and_settles_after_proc(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("bulk relaunch")
    acquire_relaunch_bead_holds(
        operation.operation_id,
        [("proj", "sase-1.2"), ("proj", "sase-1.3")],
    )
    app = SimpleNamespace()
    prompt = "%id(worker, bead=sase-1.2)\nDo work"

    launch = begin_pending_launch(
        app,
        prompt=prompt,
        context=_context(),
        keep_bar=True,
        extra_payload=None,
        bulk_patches=(),
        relaunch_operation=operation,
    )
    assert {
        row["bead_id"]: row["phase"] for row in _targets(operation.operation_id)
    } == {
        "sase-1.2": "launching",
        "sase-1.3": "editing",
    }

    finish_pending_launch(
        app,
        launch,
        proc_ids=("old-proc",),
        submitted_prompts={"old-proc": prompt},
    )
    assert rename_relaunch_hold_proc_id("old-proc", "durable-proc") is True
    assert settle_relaunch_holds_for_proc("durable-proc", succeeded=True) is True
    assert {
        row["bead_id"]: row["phase"] for row in _targets(operation.operation_id)
    } == {
        "sase-1.2": "settling",
        "sase-1.3": "editing",
    }


def test_prompt_invalidation_releases_only_unsubmitted_editing_targets(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("cancel one pane")
    acquire_relaunch_bead_holds(
        operation.operation_id,
        [("proj", "sase-1.2"), ("proj", "sase-1.3")],
    )
    transition_relaunch_holds_to_launching(
        operation.operation_id,
        launch_id="submitted",
        bead_ids=("sase-1.2",),
    )
    app = SimpleNamespace()
    begin_prompt_session(app, _context(), relaunch_operation=operation)

    invalidate_prompt_session(app)

    assert [
        (row["bead_id"], row["phase"]) for row in _targets(operation.operation_id)
    ] == [("sase-1.2", "launching")]


class _CancelHarness(PromptBarSubmitMixin):
    def __init__(self) -> None:
        self._prompt_context = None
        self._plan_feedback_context = None
        self._approve_prompt_context = None
        self.saved: list[str] = []
        self.notifications: list[str] = []

    def _save_text_as_cancelled(self, text: str, **_kwargs: object) -> str:
        self.saved.append(text)
        return text

    def notify(self, message: str, **_kwargs: object) -> None:
        self.notifications.append(message)


def test_per_pane_cancel_releases_only_the_matching_editing_target(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("bulk pane cancel")
    acquire_relaunch_bead_holds(
        operation.operation_id,
        [("proj", "sase-1.2"), ("proj", "sase-1.3")],
    )
    app = _CancelHarness()
    begin_prompt_session(app, _context(), relaunch_operation=operation)

    app.on_prompt_input_bar_cancelled(
        PromptInputBar.Cancelled(
            "%id(worker, bead=sase-1.2)\nDo work",
            "prompt",
            keep_bar=True,
        )
    )

    assert active_relaunch_held_beads("proj") == frozenset({"sase-1.3"})
    assert app.saved == ["%id(worker, bead=sase-1.2)\nDo work"]


def test_cancelled_pending_launch_restores_hold_to_editing(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("restore pending relaunch")
    acquire_relaunch_bead_holds(operation.operation_id, [("proj", "sase-1.2")])
    app = SimpleNamespace(
        _edit_and_relaunch_agent=lambda *_args, **_kwargs: None,
        notify=lambda *_args, **_kwargs: None,
    )
    launch = begin_pending_launch(
        app,
        prompt="%id(worker, bead=sase-1.2)\nDo work",
        context=_context(),
        keep_bar=False,
        extra_payload=None,
        bulk_patches=(),
        relaunch_operation=operation,
    )
    cancel_pending_launch(app, launch, preserve_relaunch_hold=True)

    assert (
        restore_pending_launch_prompt(
            app,
            launch,
            reason="Launch cancelled",
            explicit=True,
        )
        is True
    )
    assert _targets(operation.operation_id)[0]["phase"] == "editing"
