"""Every cleanup path reads a settled monitor by its state, not its label.

The rows keep the custom label ``TESTED`` and a stale PID, so any path that
looked the raw status up would kill them.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest

from sase.ace.tui.actions.agent_workflow._entry_relaunch import EntryRelaunchMixin
from sase.ace.tui.actions.agent_workflow._kill_last_launch_deferred import (
    _split_deferred_kill_targets,
)
from sase.ace.tui.actions.agents import AgentsMixin
from sase.ace.tui.modals import AgentCleanupCustomModal
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_panel_index import build_agent_panel_index
from sase.ace.tui.models.agent_status import DISMISSABLE_STATUSES
from sase.ace.tui.widgets import KeybindingFooter
from tests._monitor_ended_session_helpers import monitor_ended_rows
from tests.ace.tui._kill_and_edit_last_launch_helpers import _FakeAgent
from tests.ace.tui.test_agent_bulk_kill_edit import (
    _FakeAgent as _FakeMarkedAgent,
    _FakeBulkEditApp,
)
from tests.ace.tui.test_kill_and_edit_last_launch_bulk import _BulkSetApp


def _running() -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="busy",
        project_file="/tmp/projects/proj/proj.sase",
        status="RUNNING",
        start_time=None,
        raw_suffix="busy",
        pid=99,
        agent_name="busy",
    )


class _App(AgentsMixin):
    def __init__(self, agents: list[Agent]) -> None:
        self.current_tab = "agents"
        self.current_idx = 0
        self._agents = list(agents)
        self._agents_with_children = list(agents)
        self._marked_agents = set()
        self._current_group_key = None
        self.pushed: list[tuple[Any, Any]] = []
        self.bulk = Mock()
        self.dismissed = Mock()

    def notify(self, message: str, severity: str = "information") -> None:
        raise AssertionError(message)

    def push_screen(self, screen: Any, callback: Any = None) -> None:
        self.pushed.append((screen, callback))

    def _do_bulk_kill_agents(self, *args: Any, **kwargs: Any) -> bool:
        self.bulk(*args, **kwargs)
        return True

    def _do_dismiss_all(self, agents: list[Agent]) -> None:
        self.dismissed(agents)

    def _get_focused_group(self) -> None:
        return None


@pytest.mark.parametrize(
    "action", ["_kill_and_dismiss_all_agents", "_kill_and_dismiss_all_agents_global"]
)
def test_kill_and_dismiss_all_dismisses_the_settled_rows(action: str) -> None:
    root, monitor = monitor_ended_rows(state="failed")
    busy = _running()
    app = _App([root, monitor, busy])

    getattr(app, action)()
    ((modal, confirm),) = app.pushed
    assert "Kill: 1 sase agent" in modal.agent_description
    assert "Dismiss: 1 sase agent" in modal.agent_description
    confirm(True)

    app.bulk.assert_called_once_with([busy], [root, monitor], [], [])


def test_counts_filters_and_dismiss_all_done_agree() -> None:
    failed, failed_monitor = monitor_ended_rows("failed", state="failed")
    passed, passed_monitor = monitor_ended_rows("passed")
    launching, launching_monitor = monitor_ended_rows(
        "launching", monitor_followup_outcome="launched"
    )
    recovering, recovering_monitor = monitor_ended_rows(
        "recovering", agent_type=AgentType.WORKFLOW
    )
    finished = [failed, failed_monitor, passed, passed_monitor, launching_monitor]
    unfinished = [launching, recovering, recovering_monitor]
    rows = [*finished, *unfinished]
    app = _App(rows)

    state = app._build_agent_cleanup_panel_state()
    assert state.all_completed_count == state.panel_completed_count == len(finished)
    assert state.all_running_count == len(unfinished)
    assert state.all_failed_count == 2
    index = build_agent_panel_index(rows, dismissable_statuses=DISMISSABLE_STATUSES)
    assert index.completed_count == len(finished)

    app._dismiss_all_done_agents()
    app.pushed[-1][1](True)
    app.dismissed.assert_called_once_with(finished)

    modal = AgentCleanupCustomModal(
        candidates=rows, targets=rows, focused_panel_label="@default"
    )
    modal.action_filter_done()
    assert modal._filtered_agents == finished
    modal.action_filter_failed()
    assert modal._filtered_agents == [failed, failed_monitor]
    modal.action_filter_running()
    assert modal._filtered_agents == unfinished
    assert "tested" in modal._search_text(failed)


def test_waiting_filter_ignores_a_settled_label() -> None:
    root, monitor = monitor_ended_rows(state="failed", label="WAITING")
    modal = AgentCleanupCustomModal(
        candidates=[root, monitor], targets=[root, monitor], focused_panel_label="@x"
    )

    modal.action_filter_waiting()

    assert modal._filtered_agents == []


@pytest.mark.parametrize("label", ["TESTED", "WAITING INPUT"])
def test_footer_offers_dismiss_for_a_session_with_a_stop_label(label: str) -> None:
    footer = KeybindingFooter()
    ended, _ = monitor_ended_rows(state="failed", label=label)
    launching, _ = monitor_ended_rows(label=label, monitor_followup_outcome="launched")

    assert ("x", "dismiss") in footer._compute_agent_bindings(ended)
    assert ("x", "kill") in footer._compute_agent_bindings(launching)


def test_focused_kill_and_edit_dismisses_without_a_kill_dialog() -> None:
    root, monitor = monitor_ended_rows(state="failed")
    app: Any = _App([root, monitor])
    app._dismiss_done_agent = Mock(return_value=True)
    app._do_kill_agent = Mock()
    app._edit_and_relaunch_agent = Mock()

    EntryRelaunchMixin._finish_kill_and_edit_agent(app, root, root.identity, "do work")

    assert app.pushed == []
    app._dismiss_done_agent.assert_called_once()
    app._do_kill_agent.assert_not_called()
    app._edit_and_relaunch_agent.assert_called_once()


def _settle(row: Any) -> Any:
    """Give a duck-typed row the fields of a session that shows a stop label."""
    row.status = "TESTED"
    row.status_bucket = "Failed"
    row.pid = 4242
    row.monitor_state = "failed"
    row.monitor_stop_status = "TESTED"
    return row


def test_marked_and_last_launch_rechecks_split_the_same_way() -> None:
    ended: Any = _settle(_FakeMarkedAgent("ended", "e", "Work", agent_name="ended"))
    busy: Any = _FakeMarkedAgent("busy", "b", "Work", agent_name="busy")
    marked: Any = _FakeBulkEditApp([ended, busy])
    marked._marked_agents = {ended.identity, busy.identity}
    marked._marked_agent_order = [ended.identity, busy.identity]
    marked._bulk_kill_marked_agents_and_edit()
    marked.pushed_callbacks[-1](True)
    assert marked.bulk_kill_calls == [([busy], [ended])]

    last_ended: Any = _settle(_FakeAgent("ended"))
    last_busy: Any = _FakeAgent("busy", status="RUNNING", pid=111)
    last: Any = _BulkSetApp([last_ended, last_busy])
    last._kill_and_edit_last_launch_set([last_ended, last_busy])
    last.pushed_callbacks[-1](True)
    assert last.bulk_kill_calls == [([last_busy], [last_ended])]


def test_deferred_split_keeps_its_admission_and_pidless_exceptions() -> None:
    ended, monitor = monitor_ended_rows(state="failed")
    launching, _ = monitor_ended_rows("next", monitor_followup_outcome="launched")
    busy = _running()
    waiting = _running()
    waiting.status = "WAITING"
    pidless = _running()
    pidless.pid = None

    killable, dismissable = _split_deferred_kill_targets(
        [ended, monitor, launching, busy, waiting, pidless]
    )

    assert [id(row) for row in killable] == [id(launching), id(busy)]
    assert [id(row) for row in dismissable] == [
        id(ended),
        id(monitor),
        id(waiting),
        id(pidless),
    ]
