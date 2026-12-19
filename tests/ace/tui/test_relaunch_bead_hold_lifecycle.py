"""TUI prompt and launch paths keep relaunch bead holds in sync."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sase.ace.tui.actions.agent_workflow._entry_relaunch import EntryRelaunchMixin
from sase.ace.tui.actions.agent_workflow._kill_last_launch import (
    KillAndEditLastLaunchMixin,
)
from sase.ace.tui.actions.agent_workflow._launch_records import (
    LaunchRecordContext,
    push_launch_record,
)
from sase.ace.tui.actions.agent_workflow._pending_launch import (
    begin_pending_launch,
    cancel_pending_launch,
    finish_pending_launch,
    restore_pending_launch_prompt,
)
from sase.ace.tui.actions.agent_workflow._prompt_bar_requests import (
    PromptBarRequestsMixin,
)
from sase.ace.tui.actions.agent_workflow._prompt_bar_submit import PromptBarSubmitMixin
from sase.ace.tui.actions.agent_workflow._types import (
    PromptContext,
    RelaunchOperation,
    begin_prompt_session,
    cancel_relaunch_hold_preparations,
    invalidate_prompt_session,
)
from sase.ace.tui.actions.agents._wait_relaunch import AgentWaitRelaunchMixin
from sase.ace.tui.actions.lifecycle import LifecycleMixin
from sase.ace.tui.widgets import PromptInputBar
from sase.bead.relaunch_hold import (
    acquire_relaunch_bead_holds,
    active_relaunch_held_beads,
    attach_relaunch_hold_procs,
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
    agent: Any = SimpleNamespace(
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

    app: Any = SimpleNamespace(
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


def test_invalidate_prompt_session_clears_pending_space_prefill(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("prefill retirement")
    acquire_relaunch_bead_holds(operation.operation_id, [("proj", "sase-1.2")])
    app = SimpleNamespace(_pending_space_prefill="stale prefill")
    begin_prompt_session(app, _context(), relaunch_operation=operation)

    invalidate_prompt_session(app)

    assert app._pending_space_prefill is None
    assert active_relaunch_held_beads("proj") == frozenset()

    cancel_event = threading.Event()
    app2 = SimpleNamespace(
        _pending_space_prefill="keep me",
        _relaunch_hold_prepare_cancel_events={"op": cancel_event},
    )
    cancel_relaunch_hold_preparations(app2)
    assert cancel_event.is_set()
    assert app2._pending_space_prefill == "keep me"


def test_single_running_kill_acquires_before_do_kill_and_rolls_back(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("running relaunch")
    agent: Any = SimpleNamespace(
        status="RUNNING",
        pid=12345,
        display_name="worker",
        project_file="/tmp/projects/proj/proj.sase",
        cl_name="worker",
        is_project_agent=False,
        phase_bead_id="sase-1.2",
        agent_type=SimpleNamespace(value="running"),
        workspace_num=None,
        is_workflow_child=False,
        parent_timestamp=None,
        raw_suffix=None,
        model=None,
        llm_provider=None,
        agent_name="sase-1.2",
        identity="id-1",
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agent_workflow._entry_relaunch.resolve_agent_identity",
        lambda _app, _ident: agent,
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._confirmation_sase_agents.confirmation_sase_agent_entries",
        lambda *_a, **_kw: [],
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._confirmation_sase_agents.format_confirmation_entries",
        lambda *_a, **_kw: [],
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._marking_kill.gate_decision_is_live",
        lambda _agent: False,
    )

    pushed: list[Any] = []
    kill_calls: list[bool] = []
    edit_calls: list[str] = []

    def do_kill(_agent: object, *, on_settled: object = None) -> bool:
        assert active_relaunch_held_beads("proj") == frozenset({"sase-1.2"})
        result = kill_calls.pop(0)
        return result

    app: Any = SimpleNamespace(
        _agents=[agent],
        _agents_with_children=[agent],
        _do_kill_agent=do_kill,
        _edit_and_relaunch_agent=lambda prompt, *_a, **_kw: edit_calls.append(prompt),
        push_screen=lambda _modal, cb: pushed.append(cb),
        notify=lambda *_a, **_kw: None,
    )
    kill_calls.append(False)
    EntryRelaunchMixin._finish_kill_and_edit_agent(
        app,
        agent,
        "id-1",
        "%id(sase-1.2)\nDo work",
        relaunch_operation=operation,
    )
    pushed.pop()(True)
    assert active_relaunch_held_beads("proj") == frozenset()
    assert edit_calls == []

    kill_calls.append(True)
    EntryRelaunchMixin._finish_kill_and_edit_agent(
        app,
        agent,
        "id-1",
        "%id(sase-1.2)\nDo work",
        relaunch_operation=operation,
    )
    pushed.pop()(True)
    assert active_relaunch_held_beads("proj") == frozenset({"sase-1.2"})
    assert edit_calls == ["%id(sase-1.2)\nDo work"]


def test_wait_relaunch_acquires_before_kill_and_rolls_back(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    agent: Any = SimpleNamespace(
        status="RUNNING",
        pid=22222,
        display_name="sase-1.2",
        project_file="/tmp/projects/proj/proj.sase",
        cl_name="worker",
        phase_bead_id="sase-1.2",
        identity="wait-id",
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agent_workflow._entry_relaunch.resolve_agent_identity",
        lambda _app, _ident: agent,
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._confirmation_sase_agents.confirmation_sase_agent_entries",
        lambda *_a, **_kw: [],
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._confirmation_sase_agents.format_confirmation_entries",
        lambda *_a, **_kw: [],
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._wait_relaunch.wait_spec_label",
        lambda _res: "agents",
    )

    pushed: list[Any] = []
    kill_results = [False, True]
    setup_ops: list[RelaunchOperation | None] = []
    launched: list[str] = []

    def do_kill(_agent: object, *, on_settled: object = None) -> bool:
        assert active_relaunch_held_beads("proj") == frozenset({"sase-1.2"})
        return kill_results.pop(0)

    app: Any = SimpleNamespace(
        _agents=[agent],
        _agents_with_children=[agent],
        _do_kill_agent=do_kill,
        _setup_home_prompt_context=lambda **_kw: setup_ops.append(
            _kw.get("relaunch_operation")
        ),
        _finish_agent_launch=lambda prompt, **_kw: launched.append(prompt),
        push_screen=lambda _modal, cb: pushed.append(cb),
        notify=lambda *_a, **_kw: None,
    )
    wait_result: Any = SimpleNamespace(mode="agents", names=("other",), duration=None)

    AgentWaitRelaunchMixin._confirm_wait_relaunch(
        app, agent, "wait-id", wait_result, "%wait:other\n%id(sase-1.2)\nDo work"
    )
    pushed.pop()(True)
    assert active_relaunch_held_beads("proj") == frozenset()
    assert launched == []

    AgentWaitRelaunchMixin._confirm_wait_relaunch(
        app, agent, "wait-id", wait_result, "%wait:other\n%id(sase-1.2)\nDo work"
    )
    pushed.pop()(True)
    assert active_relaunch_held_beads("proj") == frozenset({"sase-1.2"})
    assert len(setup_ops) == 1 and setup_ops[0] is not None
    assert launched == ["%wait:other\n%id(sase-1.2)\nDo work"]


def test_inflight_deferred_kill_preserves_restored_hold_when_replacing_shared_bar(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("bulk shared inflight")
    acquire_relaunch_bead_holds(
        operation.operation_id,
        [("proj", "sase-1.2"), ("proj", "sase-1.3")],
    )
    transition_relaunch_holds_to_launching(
        operation.operation_id,
        launch_id="launch-1",
        bead_ids=("sase-1.2",),
    )
    attach_relaunch_hold_procs(
        operation.operation_id,
        launch_id="launch-1",
        proc_ids=("proc-1",),
    )

    class _SharedBarApp(KillAndEditLastLaunchMixin):
        def __init__(self) -> None:
            self._prompt_context: PromptContext | None = None
            self.bar_mounted = True
            self.workers: list[Any] = []
            self.notifications: list[str] = []

        def _unmount_prompt_bar(self) -> str:
            if not self.bar_mounted:
                return ""
            self.bar_mounted = False
            invalidate_prompt_session(self, clear_context=False)
            return ""

        def _edit_and_relaunch_agent(
            self,
            _prompt: str,
            _project_file: str,
            _cl_name: str,
            _is_project_agent: bool,
            *,
            relaunch_operation: RelaunchOperation | None = None,
            **_kwargs: object,
        ) -> None:
            self._unmount_prompt_bar()
            begin_prompt_session(
                self, _context(), relaunch_operation=relaunch_operation
            )
            self.bar_mounted = True

        def run_worker(self, callback: Any, **_kwargs: object) -> None:
            self.workers.append(callback)

        def notify(self, message: str, **_kwargs: object) -> None:
            self.notifications.append(message)

    app = _SharedBarApp()
    begin_prompt_session(app, _context(), relaunch_operation=operation)
    record = push_launch_record(
        app,
        proc_ids=("proc-1",),
        prompt="%id(worker, bead=sase-1.2)\nDo work",
        context=LaunchRecordContext(
            project_file="/tmp/projects/proj/proj.sase",
            cl_name="worker",
            is_project_agent=False,
            display_name="worker",
        ),
    )
    assert record is not None
    record.relaunch_operation = operation

    app._begin_inflight_deferred_kill(record)
    assert len(app.workers) == 1
    app.workers.pop(0)()

    # Discarded sibling pane sase-1.3 is released; restored sase-1.2 stays
    # editing and is not clobbered by a stale launch proc failure.
    assert [
        (row["bead_id"], row["phase"]) for row in _targets(operation.operation_id)
    ] == [("sase-1.2", "editing")]
    assert settle_relaunch_holds_for_proc("proc-1", succeeded=False) is False
    assert active_relaunch_held_beads("proj") == frozenset({"sase-1.2"})


def test_restore_pending_launch_prompt_stash_fallback_releases_hold(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("stash fallback")
    acquire_relaunch_bead_holds(operation.operation_id, [("proj", "sase-1.2")])
    recovered: list[str] = []
    app = SimpleNamespace(
        _mounted_prompt_bar=lambda: object(),
        _edit_and_relaunch_agent=lambda *_a, **_kw: None,
        _schedule_failed_launch_prompt_recovery=lambda text, **_kw: recovered.append(
            text
        ),
        notify=lambda *_a, **_kw: None,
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
            reason="Blocked",
            explicit=False,
        )
        is False
    )
    assert recovered == ["%id(worker, bead=sase-1.2)\nDo work"]
    assert active_relaunch_held_beads("proj") == frozenset()


def test_editor_request_keeps_hold_during_suspend_and_releases_on_empty_cancel(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("ctrl-g editor")
    acquire_relaunch_bead_holds(operation.operation_id, [("proj", "sase-1.2")])
    saw_active_during_editor: list[bool] = []

    class _EditorHarness(PromptBarRequestsMixin):
        def __init__(self) -> None:
            self._prompt_context = _context()
            self.unmounted = False

        def _mounted_prompt_bar(self) -> Any:
            return None

        def _open_editor_for_agent_prompt(self, *_a: object, **_kw: object) -> None:
            saw_active_during_editor.append(
                active_relaunch_held_beads("proj") == frozenset({"sase-1.2"})
            )
            return None

        def _unmount_prompt_bar(self) -> str:
            self.unmounted = True
            return ""

        def notify(self, *_a: object, **_kw: object) -> None:
            pass

    app = _EditorHarness()
    assert app._prompt_context is not None
    begin_prompt_session(app, app._prompt_context, relaunch_operation=operation)
    app.on_prompt_input_bar_editor_requested(
        PromptInputBar.EditorRequested("%id(worker, bead=sase-1.2)\nDo work", 0, 0)
    )

    assert saw_active_during_editor == [True]
    assert app.unmounted is True
    assert active_relaunch_held_beads("proj") == frozenset()


def test_on_unmount_releases_editing_and_procless_launching_only(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    operation = RelaunchOperation("unmount cleanup")
    acquire_relaunch_bead_holds(
        operation.operation_id,
        [("proj", "sase-1.2"), ("proj", "sase-1.3"), ("proj", "sase-1.4")],
    )
    transition_relaunch_holds_to_launching(
        operation.operation_id,
        launch_id="procless",
        bead_ids=("sase-1.3",),
    )
    transition_relaunch_holds_to_launching(
        operation.operation_id,
        launch_id="durable",
        bead_ids=("sase-1.4",),
    )
    attach_relaunch_hold_procs(
        operation.operation_id,
        launch_id="durable",
        proc_ids=("proc-durable",),
    )

    cancel_event = threading.Event()
    app: Any = SimpleNamespace(
        _relaunch_hold_prepare_cancel_events={"prep": cancel_event},
        _stop_gc_policy=lambda: None,
        _stop_gc_telemetry=lambda: None,
        _stop_tui_stall_watchdog=lambda: None,
        _stop_proc_observer=lambda: None,
        _stop_live_refresh_timers=lambda: None,
        _shutdown_loader_executor=lambda: None,
    )
    LifecycleMixin.on_unmount(app)

    assert cancel_event.is_set()
    assert [
        (row["bead_id"], row["phase"], row["launch_proc_ids"])
        for row in _targets(operation.operation_id)
    ] == [("sase-1.4", "launching", ["proc-durable"])]
