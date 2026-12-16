"""Exit proof: killing a gate's creator never kills its live decision.

Each test builds one real fixture world (see
:mod:`tests.gate_turn._kill_guard_exit_world`). It has a live creator turn
and a settling gate whose decision run, option command (``sleep 120``), and
parented follow-up are real processes.

The creator is killed by every path:

* ``sase agent kill`` by agent name and by session name;
* every TUI selection, through its immediate SIGTERM and then its durable
  cleanup payload, applied through ``apply_cleanup_payload_for_result`` as
  ``sase agent persist-cleanup`` applies it.

After each kill the creator's own tree is gone, and the decision run, option
command, and follow-up are still running. Then the gate's own paths are
exercised. A pending sibling gate cancels through ``cancel_gate_turn``
without signalling anything. The explicit gate-member kill stops the decision
run and its option command, and nothing else.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.actions.agents._kill_processes import AgentKillProcessMixin
from sase.ace.tui.actions.cleanup_payload import agents_from_json
from sase.ace.tui.models.agent import Agent, AgentType
from sase.agent.process_tree import process_is_running
from sase.agent.running import kill_named_agent
from sase.ops.commands._agent_cleanup import apply_cleanup_payload_for_result
from tests._agent_process_tree_helpers import reap as reap
from tests._agent_process_tree_helpers import scratch_key as scratch_key
from tests._agent_process_tree_helpers import wait_until_gone
from tests._kill_named_agent_dismiss_helpers import (
    _isolated_dismissed_index as _isolated_dismissed_index,
)
from tests.ace.tui.test_agent_member_scope_kill import _App
from tests.gate_turn._kill_guard_exit_world import (
    CL_NAME,
    CREATOR_TS,
    GATE_ID,
    LANE,
    PROJECT,
    SIBLING_GATE_ID,
    SIBLING_LANE,
    GateKillWorld,
    build_world,
    gate_claim_pids,
    read_meta,
    rebuild_artifact_index,
    stage_pending_sibling_gate,
)

_NOW = datetime(2026, 12, 15, 12, 0, 0)


@pytest.fixture
def world(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[GateKillWorld]:
    built = build_world(tmp_path, scratch_key, reap, monkeypatch)
    with patch("pathlib.Path.home", return_value=built.home):
        rebuild_artifact_index()
        yield built


def _alive(pids: dict[str, int]) -> dict[str, bool]:
    return {name: process_is_running(pid) for name, pid in pids.items()}


def _assert_creator_killed_and_gate_untouched(world: GateKillWorld) -> None:
    wait_until_gone(*world.creator_side.values())
    assert all(_alive(world.gate_side).values())
    assert world.pids["decision"] in gate_claim_pids(world)
    assert read_meta(world.gate_dir)["gate_state"] == "settling"
    assert not (world.gate_dir / "done.json").exists()


@pytest.mark.parametrize(
    "kill",
    [
        pytest.param(lambda: kill_named_agent(LANE, exact_name=True), id="agent"),
        pytest.param(lambda: kill_named_agent(LANE), id="session"),
    ],
)
def test_cli_creator_kill_leaves_the_decision_running(
    world: GateKillWorld, kill: Callable[[], Any]
) -> None:
    result = kill()
    assert result.success is True, result
    assert result.artifacts_dir == str(world.creator_dir)
    assert result.pid == world.pids["creator"]
    _assert_creator_killed_and_gate_untouched(world)


class _TuiApp(_App):
    """The kill harness with the real immediate SIGTERM stage."""

    def _kill_agent_process_group(self, agent: Agent) -> bool:
        if agent.pid is not None:
            self.signaled.append(agent.pid)
        return AgentKillProcessMixin._kill_agent_process_group(self, agent)


class _PanelTuiApp(_TuiApp):
    def _resolve_panel_cleanup_focus(self) -> Any:
        return SimpleNamespace(panel_key=LANE, collapsed=False)

    def _agent_panel_index(self) -> Any:
        agents = list(self._agents)
        return SimpleNamespace(slice_for=lambda _key: SimpleNamespace(agents=agents))


def _creator_row(world: GateKillWorld) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=CL_NAME,
        project_file=str(world.project_file),
        status="RUNNING",
        start_time=_NOW,
        raw_suffix=CREATOR_TS,
        pid=world.pids["creator"],
        artifacts_dir=str(world.creator_dir),
        agent_name=LANE,
        agent_session=LANE,
        agent_clan="alpha",
        agent_clan_generation="gen",
    )


def _gate_row(world: GateKillWorld, *, artifacts_dir: Path | None = None) -> Agent:
    directory = artifacts_dir or world.gate_dir
    meta = read_meta(directory)
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=CL_NAME,
        project_file=str(world.project_file),
        status="GATED",
        start_time=_NOW,
        raw_suffix=directory.name,
        pid=int(meta["pid"]) if meta.get("pid") else world.pids["option"],
        artifacts_dir=str(directory),
        agent_name=str(meta.get("name") or f"{LANE}--gate"),
        agent_session=str(meta.get("agent_session") or LANE),
        agent_clan="alpha",
        agent_clan_generation="gen",
    )
    agent.agent_session_role = str(meta.get("agent_session_role") or "gate")
    agent.role_suffix = "--gate"
    agent.gate_id = str(meta.get("gate_id") or GATE_ID)
    agent.gate_kind = str(meta.get("gate_kind") or "custom")
    agent.gate_state = str(meta.get("gate_state") or "pending")
    agent.gate_execution_active = bool(meta.get("gate_execution_active"))
    assert agent.is_gate is True
    return agent


def _rows(world: GateKillWorld) -> list[Agent]:
    return [_creator_row(world), _gate_row(world)]


def _focused(world: GateKillWorld) -> _TuiApp:
    app = _TuiApp(_rows(world))
    app.action_kill_agent()
    return app


def _focused_folded_root(world: GateKillWorld) -> _TuiApp:
    """The session root mirrors its newest member's live gate decision."""
    creator, gate = _rows(world)
    creator.gate_state = gate.gate_state
    creator.gate_execution_active = True
    assert creator.is_gate is False
    app = _TuiApp([creator])
    app._agents_with_children = [creator, gate]
    app.action_kill_agent()
    return app


def _marked(world: GateKillWorld) -> _TuiApp:
    creator, gate = _rows(world)
    app = _TuiApp([creator, gate])
    app._marked_agents = {creator.identity, gate.identity}
    app.action_kill_agent()
    return app


def _group(world: GateKillWorld) -> _TuiApp:
    app = _TuiApp(_rows(world))
    group = SimpleNamespace(agent_indices=[0, 1], key=(LANE,), label=LANE)
    with patch("sase.ace.tui.models.agent_groups.banner_label", return_value=LANE):
        app._bulk_kill_group_agents(group)  # type: ignore[arg-type]
    return app


def _clan(world: GateKillWorld) -> _TuiApp:
    from sase.ace.tui.models._agent_tree import project_clan_tree

    roster = project_clan_tree(_rows(world))
    container = next(a for a in roster if a.is_clan_container)
    app = _TuiApp(roster)
    app.current_idx = app._agents.index(container)
    app.action_kill_agent()
    return app


def _panel(world: GateKillWorld) -> _TuiApp:
    app = _PanelTuiApp(_rows(world))
    app.action_kill_agent()
    return app


def _tribe(world: GateKillWorld) -> _TuiApp:
    rows = _rows(world)
    for agent in rows:
        agent.tribe = "deploy"
    app = _TuiApp(rows)
    app._present_tribe_cleanup("deploy")
    return app


def _custom(world: GateKillWorld) -> _TuiApp:
    rows = _rows(world)
    app = _TuiApp(rows)
    app._present_custom_cleanup(
        tuple((a.agent_type, a.cl_name, a.raw_suffix) for a in rows)
    )
    return app


def _kill_all(world: GateKillWorld) -> _TuiApp:
    app = _TuiApp(_rows(world))
    with patch(
        "sase.ace.tui.actions.agents._agent_tabs.bulk_scope_label_for_owner",
        return_value=None,
    ):
        app._kill_and_dismiss_all_agents_global()
    return app


_TUI_PATHS: dict[str, Callable[[GateKillWorld], _TuiApp]] = {
    "focused": _focused,
    "focused-folded-root": _focused_folded_root,
    "marked": _marked,
    "group": _group,
    "clan": _clan,
    "panel": _panel,
    "tribe": _tribe,
    "custom": _custom,
    "kill-all": _kill_all,
}


@pytest.mark.parametrize("path", list(_TUI_PATHS))
def test_tui_creator_kill_leaves_the_decision_running(
    world: GateKillWorld, path: str
) -> None:
    app = _TUI_PATHS[path](world)
    assert world.pids["creator"] in app.signaled
    assert all(severity != "error" for _m, severity in app.notifications)
    assert len(app.cleanup_payloads) == 1
    payload = app.cleanup_payloads[0]
    assert agents_from_json(payload.get("gate_cancels")) == []
    ok, message, _ = apply_cleanup_payload_for_result(payload)
    assert ok is True, message
    _assert_creator_killed_and_gate_untouched(world)


def _cancel_from_cli(world: GateKillWorld, sibling_dir: Path) -> None:
    result = kill_named_agent(f"{SIBLING_LANE}--gate")
    assert result.success is True, result
    assert result.status == "gate_cancelled"
    assert result.artifacts_dir == str(sibling_dir)


def _cancel_from_tui(world: GateKillWorld, sibling_dir: Path) -> None:
    sibling = _gate_row(world, artifacts_dir=sibling_dir)
    sibling.project_file = str(world.project_file)
    sibling.gate_id = SIBLING_GATE_ID
    app = _TuiApp([sibling])
    app.action_kill_agent()
    assert app.signaled == []
    assert len(app.cleanup_payloads) == 1
    payload = app.cleanup_payloads[0]
    assert [a.gate_id for a in agents_from_json(payload["gate_cancels"])] == [
        SIBLING_GATE_ID
    ]
    ok, message, _ = apply_cleanup_payload_for_result(payload)
    assert ok is True, message


@pytest.mark.parametrize(
    "cancel",
    [
        pytest.param(_cancel_from_cli, id="cli"),
        pytest.param(_cancel_from_tui, id="tui"),
    ],
)
def test_pending_sibling_gate_cancels_and_signals_nothing(
    world: GateKillWorld,
    scratch_key: str,
    cancel: Callable[[GateKillWorld, Path], None],
) -> None:
    from sase.gate_turn.store import read_gate_turn_marker

    sibling_dir = stage_pending_sibling_gate(world, scratch_key)
    record = read_gate_turn_marker(PROJECT, str(sibling_dir))
    assert record is not None and not record.is_terminal
    cancel(world, sibling_dir)
    record = read_gate_turn_marker(PROJECT, str(sibling_dir))
    assert record is not None and record.is_terminal
    assert record.gate_state == "stopped"
    assert all(_alive(world.creator_side).values())
    assert all(_alive(world.gate_side).values())
    assert world.pids["decision"] in gate_claim_pids(world)


def test_explicit_gate_member_kill_stops_only_the_decision(
    world: GateKillWorld,
) -> None:
    result = kill_named_agent(f"{LANE}--gate")
    assert result.success is True, result
    assert result.pid == world.pids["decision"]
    wait_until_gone(world.pids["decision"], world.pids["option"])
    assert all(_alive(world.creator_side).values())
    assert process_is_running(world.pids["followup"])
