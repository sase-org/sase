"""TUI kill selection never targets a gate whose decision is running.

A gate turn with a running decision (``settling`` or a live detached
execution) records the decision run's pid. Every bulk selection must skip
that row the way it skips an active named proc: it is neither cancelled,
killed, nor dismissed, and the rest of the batch still cleans up durably.
Pending gates keep cancelling and terminal gates keep dismissing.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.actions.agents._marking_kill import (
    gate_decision_is_live,
    gate_is_waiting,
)
from sase.ace.tui.actions.cleanup_payload import agents_from_json
from sase.ace.tui.models.agent import Agent, AgentType
from tests.ace.tui.test_agent_member_scope_kill import _NOW, _App, _gate

_CREATOR_PID = 424242
_HOLDER_PID = 535353
_WORKER_PID = 646464
_GATE_SKIP_LINE = "Skipping 1 gate with a running decision"


def _running(
    cl_name: str = "alpha.creator",
    *,
    pid: int = _CREATOR_PID,
    suffix: str = "20260823120000",
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=cl_name,
        project_file="/tmp/test.sase",
        status="RUNNING",
        start_time=_NOW,
        raw_suffix=suffix,
        pid=pid,
        agent_name=cl_name,
        agent_clan="alpha",
        agent_clan_generation="gen",
    )


def _settling_gate() -> Agent:
    return _gate(state="settling", pid=_HOLDER_PID)


def _executing_gate() -> Agent:
    return _gate(state="pending", pid=_HOLDER_PID, execution_active=True)


def _payload(app: _App) -> dict[str, Any]:
    assert len(app.cleanup_payloads) == 1
    payload = app.cleanup_payloads[0]
    assert payload["transaction"] == "bulk_kill"
    return payload


def _kill_item_identities(payload: dict[str, Any]) -> list[Any]:
    return [
        agent.identity
        for agent in agents_from_json(
            [item["agent"] for item in payload.get("kill_items") or []]
        )
    ]


def _assert_gate_untouched(app: _App, gate: Agent) -> None:
    assert _HOLDER_PID not in app.signaled
    assert gate.identity in {a.identity for a in app._agents_with_children}
    assert gate.identity not in app._explicit_removals
    assert gate.identity not in app._dismissed_agents
    for payload in app.cleanup_payloads:
        assert agents_from_json(payload.get("gate_cancels")) == []
        assert gate.identity not in _kill_item_identities(payload)
        assert gate.identity not in {
            a.identity for a in agents_from_json(payload.get("dismissable"))
        }


def _description(app: _App) -> str:
    assert len(app.pushed) == 1
    return str(app.pushed[0][0].agent_description)


# -- predicate -------------------------------------------------------------


@pytest.mark.parametrize(
    ("gate", "live", "waiting"),
    [
        (_gate(), False, True),
        (_gate(state="settling"), True, False),
        (_gate(execution_active=True), True, False),
        (_gate(state="answered", execution_active=True), True, False),
        (_gate(state="answered"), False, False),
    ],
)
def test_gate_decision_is_live_splits_pending_from_running(
    gate: Agent, live: bool, waiting: bool
) -> None:
    assert gate_decision_is_live(gate) is live
    assert gate_is_waiting(gate) is waiting


def test_gate_decision_is_live_ignores_non_gate_rows() -> None:
    row = _running()
    row.gate_state = "settling"
    row.gate_execution_active = True

    assert row.is_gate is False
    assert gate_decision_is_live(row) is False


# -- marked / clan / group / panel ----------------------------------------


@pytest.mark.parametrize("make_gate", [_settling_gate, _executing_gate])
def test_marked_kill_skips_live_gate_and_kills_the_rest(make_gate: Any) -> None:
    worker = _running("alpha.worker", pid=_WORKER_PID, suffix="20260823121000")
    gate = make_gate()
    app = _App([worker, gate])
    app._marked_agents = {worker.identity, gate.identity}

    app.action_kill_agent()

    description = _description(app)
    assert _GATE_SKIP_LINE in description
    assert "Cancel" not in description
    assert "cannot be cleaned up" not in description
    assert app.signaled == [_WORKER_PID]
    payload = _payload(app)
    assert _kill_item_identities(payload) == [worker.identity]
    _assert_gate_untouched(app, gate)
    assert worker.identity in app._explicit_removals


def test_clan_kill_skips_settling_gate_and_cancels_pending_sibling() -> None:
    from sase.ace.tui.models._agent_tree import project_clan_tree

    worker = _running("alpha.worker", pid=_WORKER_PID, suffix="20260823121000")
    settling = _settling_gate()
    pending = _gate()
    pending.cl_name = "gate-two"
    pending.agent_name = "gate-two"
    pending.raw_suffix = "20260823140000"
    pending.gate_id = "gate-def456"
    roster = project_clan_tree([worker, settling, pending])
    container = next(a for a in roster if a.is_clan_container)
    app = _App(roster)
    app.current_idx = app._agents.index(container)

    app.action_kill_agent()

    description = _description(app)
    assert _GATE_SKIP_LINE in description
    assert "Cancel 1 gate" in description
    assert app.signaled == [_WORKER_PID]
    payload = _payload(app)
    assert [a.gate_id for a in agents_from_json(payload["gate_cancels"])] == [
        pending.gate_id
    ]
    assert settling.identity not in _kill_item_identities(payload)
    assert settling.identity not in app._explicit_removals
    assert pending.identity in app._explicit_removals
    assert _HOLDER_PID not in app.signaled


def test_group_kill_skips_settling_gate() -> None:
    worker = _running("alpha.worker", pid=_WORKER_PID, suffix="20260823121000")
    gate = _settling_gate()
    app = _App([worker, gate])
    group = SimpleNamespace(agent_indices=[0, 1], key=("alpha",), label="alpha")

    with patch("sase.ace.tui.models.agent_groups.banner_label", return_value="alpha"):
        app._bulk_kill_group_agents(group)  # type: ignore[arg-type]

    description = _description(app)
    assert "Group: alpha" in description
    assert _GATE_SKIP_LINE in description
    assert app.signaled == [_WORKER_PID]
    _assert_gate_untouched(app, gate)


class _PanelApp(_App):
    def __init__(self, agents: list[Agent]) -> None:
        super().__init__(agents)
        self.focus = SimpleNamespace(panel_key="alpha", collapsed=False)

    def _resolve_panel_cleanup_focus(self) -> Any:
        return self.focus

    def _agent_panel_index(self) -> Any:
        agents = list(self._agents)
        return SimpleNamespace(slice_for=lambda _key: SimpleNamespace(agents=agents))


def test_panel_kill_skips_settling_gate() -> None:
    worker = _running("alpha.worker", pid=_WORKER_PID, suffix="20260823121000")
    gate = _settling_gate()
    app = _PanelApp([worker, gate])

    app.action_kill_agent()

    description = _description(app)
    assert _GATE_SKIP_LINE in description
    assert app.signaled == [_WORKER_PID]
    _assert_gate_untouched(app, gate)


def test_panel_of_only_live_gates_warns_without_modal() -> None:
    gate = _settling_gate()
    app = _PanelApp([gate])

    app.action_kill_agent()

    assert app.pushed == []
    assert app.cleanup_payloads == []
    assert (_GATE_SKIP_LINE, "warning") in app.notifications
    _assert_gate_untouched(app, gate)


def test_marked_selection_of_only_live_gates_warns_without_modal() -> None:
    gate = _executing_gate()
    app = _App([gate])
    app._marked_agents = {gate.identity}

    app.action_kill_agent()

    assert app.pushed == []
    assert app.cleanup_payloads == []
    assert (_GATE_SKIP_LINE, "warning") in app.notifications
    _assert_gate_untouched(app, gate)


# -- tribe / custom (planner-backed) ---------------------------------------


def test_custom_selection_skips_settling_gate() -> None:
    worker = _running("alpha.worker", pid=_WORKER_PID, suffix="20260823121000")
    gate = _settling_gate()
    app = _App([worker, gate])

    app._present_custom_cleanup(
        (
            (worker.agent_type, worker.cl_name, worker.raw_suffix),
            (gate.agent_type, gate.cl_name, gate.raw_suffix),
        )
    )

    description = _description(app)
    assert _GATE_SKIP_LINE in description
    assert app.signaled == [_WORKER_PID]
    _assert_gate_untouched(app, gate)


def test_tribe_cleanup_skips_settling_gate() -> None:
    worker = _running("alpha.worker", pid=_WORKER_PID, suffix="20260823121000")
    worker.tribe = "deploy"
    gate = _settling_gate()
    gate.tribe = "deploy"
    app = _App([worker, gate])

    app._present_tribe_cleanup("deploy")

    description = _description(app)
    assert _GATE_SKIP_LINE in description
    assert app.signaled == [_WORKER_PID]
    _assert_gate_untouched(app, gate)


# -- kill-all ---------------------------------------------------------------


def _live_gate_claim_rows() -> list[Agent]:
    """Load what a live ``ace-gate`` RUNNING claim contributes to the roster."""
    from sase.ace.tui.models._loaders._running_loaders import (
        load_agents_from_running_field,
    )

    claim = SimpleNamespace(
        workspace_num=10,
        workflow="ace-gate",
        cl_name="alpha.creator",
        pid=_HOLDER_PID,
        artifacts_timestamp="20260823130000",
        pinned=False,
    )
    with (
        patch(
            "sase.ace.tui.models._loaders._running_loaders.get_claimed_workspaces",
            return_value=[claim],
        ),
        patch(
            "sase.ace.tui.models._loaders._running_loaders.is_process_running",
            return_value=True,
        ),
    ):
        return load_agents_from_running_field(
            ["/tmp/.sase/projects/myproj/myproj.sase"],
            bug_by_cl_name={},
            cl_by_cl_name={},
        )


def test_kill_all_never_signals_a_live_gate_decision() -> None:
    creator = _running()
    gate = _settling_gate()
    roster = [creator, gate, *_live_gate_claim_rows()]
    app = _App(roster)

    with patch(
        "sase.ace.tui.actions.agents._agent_tabs.bulk_scope_label_for_owner",
        return_value=None,
    ):
        app._kill_and_dismiss_all_agents_global()

    description = _description(app)
    assert _GATE_SKIP_LINE in description
    assert app.signaled == [_CREATOR_PID]
    payload = _payload(app)
    assert _kill_item_identities(payload) == [creator.identity]
    _assert_gate_untouched(app, gate)


def test_kill_all_of_only_live_gates_warns_without_modal() -> None:
    gate = _executing_gate()
    app = _App([gate])

    with patch(
        "sase.ace.tui.actions.agents._agent_tabs.bulk_scope_label_for_owner",
        return_value=None,
    ):
        app._kill_and_dismiss_all_agents_global()

    assert app.pushed == []
    assert app.cleanup_payloads == []
    assert (_GATE_SKIP_LINE, "warning") in app.notifications
    _assert_gate_untouched(app, gate)


def test_live_gate_claim_contributes_no_row() -> None:
    assert _live_gate_claim_rows() == []


def test_do_bulk_kill_drops_live_gates_from_every_bucket() -> None:
    worker = _running("alpha.worker", pid=_WORKER_PID, suffix="20260823121000")
    settling = _settling_gate()
    app = _App([worker, settling])

    assert app._do_bulk_kill_agents([worker, settling], [settling], [], [settling])

    assert app.signaled == [_WORKER_PID]
    _assert_gate_untouched(app, settling)


# -- folded session root ---------------------------------------------------


def test_focused_kill_on_folded_root_never_reaches_live_gate_member() -> None:
    root = _running("alpha.root", pid=_CREATOR_PID)
    root.agent_session = "alpha.root"
    gate = _settling_gate()
    gate.parent_timestamp = root.raw_suffix
    gate.agent_session = "alpha.root"
    # A folded session root mirrors its newest member's gate state without
    # becoming a gate itself.
    root.gate_state = gate.gate_state
    root.gate_execution_active = True
    assert root.is_gate is False
    app = _App([root])
    app._agents_with_children = [root, gate]

    app.action_kill_agent()

    assert app.signaled == [_CREATOR_PID]
    assert ("Gate is waiting for a decision", "warning") not in app.notifications
    assert len(app.cleanup_payloads) == 1
    payload = app.cleanup_payloads[0]
    assert payload["transaction"] == "single_kill"
    assert payload["agent"]["pid"] == _CREATOR_PID
    plan = payload["cleanup_plan"]
    planned = [
        item["identity"]["raw_suffix"]
        for item in [*plan["kill_items"], *plan["dismiss_items"]]
    ]
    assert planned == [root.raw_suffix]
    assert str(gate.raw_suffix) not in str(payload.get("related_agents"))
    assert str(_HOLDER_PID) not in str(payload.get("related_agents"))
    _assert_gate_untouched(app, gate)


# -- durable transaction ---------------------------------------------------


def test_mixed_batch_terminates_ordinary_rows_durably(monkeypatch: Any) -> None:
    """A settling gate in a marked batch no longer aborts the durable kill."""
    import sase.ace.dismissed_agents as dismissed_agents
    import sase.ace.tui.actions.agents._kill_member_intents as intents
    import sase.ace.tui.actions.agents._kill_transactions as transactions
    import sase.ace.tui.actions.agents._killing as killing
    from sase.ops.commands._agent_cleanup import apply_cleanup_payload_for_result

    worker = _running("alpha.worker", pid=_WORKER_PID, suffix="20260823121000")
    gate = _settling_gate()
    app = _App([worker, gate])
    app._marked_agents = {worker.identity, gate.identity}
    app.action_kill_agent()
    payload = _payload(app)

    terminated: list[list[Any]] = []

    def _refuse_running_decision(agent: Agent) -> bool:
        # ``cancel_gate_turn`` returns the record unchanged while an
        # accepted decision executes.
        return not gate_decision_is_live(agent)

    monkeypatch.setattr(
        dismissed_agents, "add_dismissed_agents", lambda added: set(added)
    )
    monkeypatch.setattr(intents, "_cancel_one_gate_turn", _refuse_running_decision)
    monkeypatch.setattr(
        transactions,
        "terminate_agents",
        lambda agents: terminated.append([a.identity for a in agents]) or [],
    )
    monkeypatch.setattr(
        killing, "dismiss_notifications_for_agents", lambda _agents: None
    )
    monkeypatch.setattr(
        killing, "persist_bulk_kill_side_effects", lambda *_a, **_k: None
    )

    ok, message, _result = apply_cleanup_payload_for_result(payload)

    assert ok is True, message
    assert terminated == [[worker.identity]]
