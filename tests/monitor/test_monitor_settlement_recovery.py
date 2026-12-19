"""A settlement its supervisor never finished is finished exactly once.

Kills the supervisor right after each settlement write, then reconciles from
every kind of reader. Whatever had already happened must not happen again.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import sase.monitor.settlement_recovery as recovery_module
from sase.ace.hooks.processes import is_process_running
from sase.monitor.continuation_delivery import _ContinuationDeliveryFencedError
from sase.monitor.store import list_monitors, reconcile_dead_supervisors
from sase.monitor.store_lane import active_monitor_for_lane

from ._settlement_recovery import (
    BOUNDARIES,
    CHILD_NAME,
    COMMAND_OUTCOMES,
    CommandOutcome,
    Settlement,
    SupervisorDied,
    make_settlement,
)
from ._fixtures import POLL_TIMEOUT

COMPLETED, FAILED, _TIMED_OUT = COMMAND_OUTCOMES

_every_outcome = pytest.mark.parametrize(
    "outcome", COMMAND_OUTCOMES, ids=lambda outcome: outcome.state
)


@pytest.fixture
def settlement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settlement:
    return make_settlement(tmp_path, monkeypatch)


def _sweep() -> list[str]:
    return [record.monitor_state for record in reconcile_dead_supervisors()]


def _assert_settled_once(
    settlement: Settlement, outcome: CommandOutcome, *, followup_outcome: str
) -> None:
    """Assert one settlement with *outcome*'s facts, and that no reader repeats it."""
    meta = settlement.meta
    done = settlement.done
    assert meta["monitor_settled"] is True
    assert isinstance(meta["stopped_at"], str)
    assert done["monitor_state"] == meta["monitor_state"] == outcome.state
    assert done["monitor_exit_code"] == outcome.exit_code
    assert done["monitor_followup_outcome"] == followup_outcome
    assert meta["monitor_followup_outcome"] == followup_outcome
    if meta.get("monitor_followup_agent"):
        assert done.get("monitor_followup_agent") == meta["monitor_followup_agent"]
    assert done["response_path"]
    assert settlement.workflow_status == "completed"

    spawned = len(settlement.spawns)
    if settlement.delivery["disposition"] == "dispatching":
        # A listing rightly fences a receiver whose process is gone, so let the
        # fake child take its delivery first.
        settlement.child_adopts()
    before = settlement.files()
    assert active_monitor_for_lane("proj", "acme") is None
    assert _sweep() == []
    [listed] = list_monitors(project="proj")
    assert listed.is_terminal
    assert settlement.files() == before
    assert len(settlement.spawns) == spawned


@_every_outcome
@pytest.mark.parametrize("boundary", ["final-state", "chat", "delivery-reserved"])
def test_a_settlement_that_had_not_dispatched_launches_its_followup(
    boundary: str, outcome: CommandOutcome, settlement: Settlement
) -> None:
    settlement.finish_and_die(outcome, boundary)
    assert settlement.spawns == []
    assert settlement.meta.get("monitor_settled") is False

    assert _sweep() == [outcome.state]

    assert len(settlement.spawns) == 1
    assert settlement.meta["monitor_followup_agent"] == CHILD_NAME
    assert settlement.delivery["reserved_identity"] == CHILD_NAME
    assert settlement.done["monitor_elapsed_seconds"] == 12.5
    assert settlement.done.get("monitor_timeout_kind") == outcome.timeout_kind
    # The recorded command result stands: recovery is not a command failure.
    assert "error" not in settlement.done
    assert "monitor_followup_error" not in settlement.done
    _assert_settled_once(settlement, outcome, followup_outcome="launched")


@_every_outcome
def test_a_supervisor_that_recorded_nothing_still_settles_as_failed(
    outcome: CommandOutcome, settlement: Settlement
) -> None:
    settlement.finish_and_die(outcome, "nothing")

    assert _sweep() == ["failed"]

    assert len(settlement.spawns) == 1
    assert settlement.done["error"].startswith(
        "monitor supervisor died without reporting"
    )
    _assert_settled_once(
        settlement, CommandOutcome("failed", None), followup_outcome="launched"
    )


@_every_outcome
@pytest.mark.parametrize("child_spawned", [False, True], ids=["no-child", "child"])
def test_an_unproven_dispatch_is_deferred_then_fenced(
    child_spawned: bool, outcome: CommandOutcome, settlement: Settlement
) -> None:
    """Without evidence of a child, none is launched, and a late one is refused."""
    settlement.child_registers = False
    settlement.finish_and_die(
        outcome, "spawned" if child_spawned else "delivery-dispatching"
    )
    assert settlement.delivery["disposition"] == "dispatching"

    before = settlement.files()
    assert _sweep() == []
    assert settlement.files() == before

    settlement.wait_out_the_dispatch()
    assert _sweep() == [outcome.state]

    assert len(settlement.spawns) == int(child_spawned)
    assert settlement.delivery["disposition"] == "needs_attention"
    error = settlement.done["monitor_followup_error"]
    assert CHILD_NAME in error
    assert "sase monitor resume abc123 -m MODEL" in error
    assert "error" not in settlement.done
    _assert_settled_once(settlement, outcome, followup_outcome="not-launchable")
    if child_spawned:
        with pytest.raises(_ContinuationDeliveryFencedError):
            settlement.child_adopts()


@_every_outcome
@pytest.mark.parametrize(
    "boundary", ["spawned", "receipt", "agent-name", "outcome", "settled", "done"]
)
def test_a_proven_launch_is_recorded_and_never_repeated(
    boundary: str, outcome: CommandOutcome, settlement: Settlement
) -> None:
    settlement.finish_and_die(outcome, boundary)
    done_path = Path(settlement.artifacts_dir) / "done.json"
    written = done_path.read_bytes() if done_path.exists() else None
    assert (written is not None) == (boundary == "done")

    assert _sweep() == [outcome.state]

    assert len(settlement.spawns) == 1
    assert settlement.meta["monitor_followup_agent"] == CHILD_NAME
    if written is not None:
        assert done_path.read_bytes() == written
    _assert_settled_once(settlement, outcome, followup_outcome="launched")


def test_every_boundary_is_covered() -> None:
    assert set(BOUNDARIES) == {
        "nothing",
        "final-state",
        "chat",
        "delivery-reserved",
        "delivery-dispatching",
        "spawned",
        "receipt",
        "agent-name",
        "outcome",
        "settled",
        "done",
    }


def test_a_child_that_adopts_during_the_wait_is_kept(settlement: Settlement) -> None:
    settlement.child_registers = False
    settlement.finish_and_die(FAILED, "spawned")
    assert _sweep() == []

    settlement.child_adopts()
    settlement.wait_out_the_dispatch()

    assert _sweep() == ["failed"]
    assert settlement.delivery["disposition"] == "acknowledged"
    _assert_settled_once(settlement, FAILED, followup_outcome="launched")


def test_a_lane_reader_recovers_the_settlement_too(settlement: Settlement) -> None:
    settlement.finish_and_die(FAILED, "final-state")

    assert active_monitor_for_lane("proj", "acme") is None

    assert len(settlement.spawns) == 1
    _assert_settled_once(settlement, FAILED, followup_outcome="launched")


def test_concurrent_readers_settle_once(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement.finish_and_die(FAILED, "final-state")
    done_writes: list[str] = []
    real_write = recovery_module.write_done_marker_and_update_index

    def count_write(
        artifacts_dir: str, marker: dict[str, Any], *, create_parents: bool = True
    ) -> None:
        done_writes.append(artifacts_dir)
        real_write(artifacts_dir, marker, create_parents=create_parents)

    monkeypatch.setattr(
        recovery_module, "write_done_marker_and_update_index", count_write
    )
    ready = threading.Barrier(2)
    errors: list[BaseException] = []

    def read() -> None:
        ready.wait(timeout=30)
        try:
            reconcile_dead_supervisors()
        except BaseException as exc:  # noqa: BLE001 - reported by the assertion
            errors.append(exc)

    threads = [threading.Thread(target=read) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    assert done_writes == [settlement.artifacts_dir]
    assert len(settlement.spawns) == 1
    _assert_settled_once(settlement, FAILED, followup_outcome="launched")


@pytest.mark.parametrize(
    "write",
    [
        "save_chat_history",
        "write_agent_meta_atomic",
        "write_done_marker_and_update_index",
    ],
)
def test_a_crash_during_recovery_is_itself_recoverable(
    write: str, settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement.finish_and_die(FAILED, "final-state")
    real = getattr(recovery_module, write)

    def die_after(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise SupervisorDied(write)

    with monkeypatch.context() as patch:
        patch.setattr(recovery_module, write, die_after)
        with pytest.raises(SupervisorDied):
            reconcile_dead_supervisors()

    assert _sweep() == ["failed"]
    assert len(settlement.spawns) == 1
    _assert_settled_once(settlement, FAILED, followup_outcome="launched")


def test_a_crash_after_fencing_still_reports_the_refusal(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.monitor._settlement_followup as settlement_module

    settlement.finish_and_die(FAILED, "delivery-dispatching")
    settlement.wait_out_the_dispatch()

    def die(*_args: object, **_kwargs: object) -> None:
        raise SupervisorDied("after the fence")

    with monkeypatch.context() as patch:
        patch.setattr(settlement_module, "refuse_followup", die)
        with pytest.raises(SupervisorDied):
            reconcile_dead_supervisors()
    assert settlement.delivery["disposition"] == "needs_attention"

    assert _sweep() == ["failed"]
    assert settlement.spawns == []
    assert CHILD_NAME in settlement.done["monitor_followup_error"]
    _assert_settled_once(settlement, FAILED, followup_outcome="not-launchable")


def test_a_live_supervisor_waiting_on_its_followup_is_left_alone(
    settlement: Settlement,
) -> None:
    settlement.finish_and_die(FAILED, "outcome")
    settlement.update_meta(pid=os.getpid())
    before = settlement.files()

    assert _sweep() == []
    assert active_monitor_for_lane("proj", "acme") is not None
    assert settlement.files() == before


_KILLED_SUPERVISOR = """\
import json, os, sys
from pathlib import Path

import sase.monitor.followup as followup
from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
from sase.agent.launch_types import AgentLaunchResult
from sase.monitor.supervise import run_supervisor

artifacts_dir, plan, child_dir, child_pid, spawn_log = sys.argv[1:6]
followup.resolve_agent_session_attach_plan = (
    lambda *a, **k: AgentSessionAttachLaunchPlan(**json.loads(plan))
)


def spawn(**kwargs):
    with open(spawn_log, "a", encoding="utf-8") as log:
        log.write("spawned\\n")
    return AgentLaunchResult(
        pid=int(child_pid),
        workspace_num=3,
        workspace_dir=kwargs["workspace_dir"],
        output_path="",
        artifacts_dir=child_dir,
        agent_name="acme--1",
    )


followup.spawn_agent_subprocess = spawn
meta_path = Path(artifacts_dir, "agent_meta.json")
meta = json.loads(meta_path.read_text())
meta["pid"] = os.getpid()
meta_path.write_text(json.dumps(meta))
run_supervisor(artifacts_dir)
"""


def test_a_supervisor_killed_while_its_followup_starts_is_settled(
    settlement: Settlement, tmp_path: Path
) -> None:
    """The window ``sase-1ub`` reports, with a real process and a real SIGKILL."""
    import sase.monitor.followup as followup_module
    from dataclasses import asdict

    from sase.monitor.transaction import MONITOR_GO_MARKER

    settlement.update_meta(monitor_command="exit 3", monitor_timeout_seconds=60.0)
    (Path(settlement.artifacts_dir) / MONITOR_GO_MARKER).write_text("{}", "utf-8")
    plan = followup_module.resolve_agent_session_attach_plan(None)  # type: ignore[call-arg,arg-type]
    # A child that is alive but never reports that it started.
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    spawn_log = tmp_path / "spawns.log"
    supervisor = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _KILLED_SUPERVISOR,
            settlement.artifacts_dir,
            json.dumps(asdict(plan)),
            str(child_dir),
            str(os.getpid()),
            str(spawn_log),
        ],
        env=os.environ.copy(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + POLL_TIMEOUT
        while settlement.meta.get("monitor_followup_outcome") != "launched":
            assert supervisor.poll() is None, "the supervisor exited early"
            assert time.monotonic() < deadline, "the follow-up never launched"
            time.sleep(0.05)  # sase-test-wait: poll the supervisor's marker file
        assert settlement.meta.get("monitor_settled") is False
        assert _sweep() == []
        os.kill(supervisor.pid, signal.SIGKILL)
        supervisor.wait(timeout=POLL_TIMEOUT)
    finally:
        if supervisor.poll() is None:
            supervisor.kill()
            supervisor.wait(timeout=POLL_TIMEOUT)
    assert not is_process_running(supervisor.pid)

    assert _sweep() == ["failed"]

    assert spawn_log.read_text("utf-8") == "spawned\n"
    assert settlement.spawns == []
    _assert_settled_once(
        settlement, CommandOutcome("failed", 3), followup_outcome="launched"
    )
