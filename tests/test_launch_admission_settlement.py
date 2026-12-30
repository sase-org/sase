"""Same-plan waits resolve when the producer settles, not when it launches."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_admission_engine import AdmissionEngine
from sase.agent.launch_admission_store import MAX_IDLE_POLL_SECONDS, POLL_SECONDS
from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    LaunchConditionWire,
    LaunchUnitWire,
    ProcUnitWire,
    WaitTargetWire,
)
from sase.core.process_identity import process_identity_token
from sase.macro.code_value import make_code_value
from sase.procs import wait_for_proc
from sase.procs.store import update_proc
from tests._agent_names_fixtures import DEAD_PID
from tests._launch_admission_helpers import (
    add_agent_record,
    add_proc_record,
    agent_unit,
    code,
    finish_agent_record,
    plan,
    proc_unit,
    run_plan,
)

Dispatch = tuple[bool, str | None, str | None, list[AgentLaunchResult]]


@pytest.fixture(autouse=True)
def _sase_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pytest.importorskip("sase_core_rs")
    home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(home))
    return home


def _waits_on(logical_id: str) -> list[WaitTargetWire]:
    return [WaitTargetWire(kind="logical", logical_id=logical_id, source="%wait")]


def _waited_outcomes(response_dir: Path, logical_id: str) -> list[dict[str, Any]]:
    waited: list[dict[str, Any]] = []
    journal = response_dir / "launch_admission" / "journal.jsonl"
    for line in journal.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if entry.get("logical_id") == logical_id and entry.get("waited_outcomes"):
            waited = entry["waited_outcomes"]
    return waited


class _Dispatcher:
    """Record dispatch order and hand each unit a fixed launch identity."""

    def __init__(self, *results: tuple[str, Dispatch]) -> None:
        self.results = dict(results)
        self.calls: list[str] = []

    def __call__(self, unit: LaunchUnitWire, fingerprint: str) -> Dispatch:
        del fingerprint
        self.calls.append(unit.logical_id)
        default: Dispatch = (True, f"launched-{unit.logical_id}", None, [])
        return self.results.get(unit.logical_id, default)


def _launched_agent(
    artifacts_dir: Path, *, name: str | None, pid: int
) -> tuple[bool, str, None, list[AgentLaunchResult]]:
    result = AgentLaunchResult(
        pid=pid,
        workspace_num=2,
        workspace_dir="",
        output_path="",
        artifacts_dir=str(artifacts_dir),
        agent_name=name,
    )
    return True, name or f"pid:{pid}", None, [result]


# --- proc producers -------------------------------------------------------


def test_dependent_waits_for_a_running_proc_across_a_coordinator_restart(
    tmp_path: Path,
) -> None:
    release = tmp_path / "release"
    producer = LaunchUnitWire(
        logical_id="unit-1",
        source_order=0,
        payload=ProcUnitWire(
            code=make_code_value(
                f"while [ ! -e {release} ]; do sleep 0.05; done", "bash", "bash"
            ),
            workspace=False,
            cwd=str(tmp_path),
        ),
    )
    launch_plan = plan(producer, agent_unit("unit-2", waits=_waits_on("unit-1")))
    agents = _Dispatcher()

    try:
        blocked, response_dir = run_plan(tmp_path, launch_plan, agent_dispatcher=agents)
        assert not blocked.admission_complete
        assert agents.calls == []

        # A second run over the same bundle is what a restarted coordinator does.
        restarted, _ = run_plan(tmp_path, launch_plan, agent_dispatcher=agents)
        assert not restarted.admission_complete
        assert agents.calls == []
    finally:
        release.write_text("", encoding="utf-8")

    receipt = json.loads(
        (response_dir / "launch_admission/units/unit-1.json").read_text()
    )
    assert wait_for_proc(receipt["identity"], timeout=20).status == "success"

    settled, _ = run_plan(tmp_path, launch_plan, agent_dispatcher=agents)
    assert settled.admission_complete
    assert agents.calls == ["unit-2"]
    (waited,) = _waited_outcomes(response_dir, "unit-2")
    assert waited["outcome"] == "launched"
    assert waited["message"] == "success"
    assert waited["identity"] == receipt["identity"]


@pytest.mark.parametrize(
    ("status", "outcome"),
    [("success", "launched"), ("error", "launch_error"), ("killed", "launch_error")],
)
def test_if_condition_sees_the_terminal_proc_outcome(
    tmp_path: Path, status: str, outcome: str
) -> None:
    add_proc_record("proc-build")
    procs = _Dispatcher(("unit-1", (True, "proc-build", None, [])))
    agents = _Dispatcher()
    checked: list[list[dict[str, Any]]] = []

    def evaluator(
        unit: LaunchUnitWire, waited: list[dict[str, Any]], context: Any
    ) -> tuple[str, str | None]:
        del unit, context
        checked.append(waited)
        return "eligible", None

    launch_plan = plan(
        proc_unit("unit-1", tmp_path),
        agent_unit(
            "unit-2",
            waits=_waits_on("unit-1"),
            condition=LaunchConditionWire(code=code()),
        ),
    )

    def run() -> Any:
        progress, _ = run_plan(
            tmp_path,
            launch_plan,
            proc_dispatcher=procs,
            agent_dispatcher=agents,
            condition_evaluator=evaluator,
        )
        return progress

    assert not run().admission_complete
    assert checked == []

    update_proc("proc-build", status=status)
    assert run().admission_complete
    assert agents.calls == ["unit-2"]
    assert [item["outcome"] for item in checked[0]] == [outcome]
    assert checked[0][0]["message"] == status


def test_forward_reference_waits_for_the_later_proc_to_settle(tmp_path: Path) -> None:
    add_proc_record("proc-late")
    procs = _Dispatcher(("unit-2", (True, "proc-late", None, [])))
    agents = _Dispatcher()
    launch_plan = plan(
        agent_unit("unit-1", waits=_waits_on("unit-2")),
        proc_unit("unit-2", tmp_path, source_order=1),
    )

    blocked, _ = run_plan(
        tmp_path, launch_plan, proc_dispatcher=procs, agent_dispatcher=agents
    )
    assert not blocked.admission_complete
    assert (procs.calls, agents.calls) == (["unit-2"], [])

    update_proc("proc-late", status="success")
    settled, _ = run_plan(
        tmp_path, launch_plan, proc_dispatcher=procs, agent_dispatcher=agents
    )
    assert settled.admission_complete
    assert (procs.calls, agents.calls) == (["unit-2"], ["unit-1"])


def test_pruned_proc_record_counts_as_settled(tmp_path: Path) -> None:
    """Retention drops only terminal rows, so a missing one has finished."""
    agents = _Dispatcher()
    progress, response_dir = run_plan(
        tmp_path,
        plan(
            proc_unit("unit-1", tmp_path),
            agent_unit("unit-2", waits=_waits_on("unit-1")),
        ),
        proc_dispatcher=_Dispatcher(("unit-1", (True, "proc-pruned", None, []))),
        agent_dispatcher=agents,
    )
    assert progress.admission_complete
    assert agents.calls == ["unit-2"]
    (waited,) = _waited_outcomes(response_dir, "unit-2")
    assert waited["outcome"] == "launch_error"
    assert "record" in waited["message"]


# --- producers that never launch ------------------------------------------


@pytest.mark.parametrize("verdict", ["skipped", "condition_error"])
def test_unlaunched_producer_resolves_at_once(tmp_path: Path, verdict: str) -> None:
    agents = _Dispatcher()
    progress, response_dir = run_plan(
        tmp_path,
        plan(
            agent_unit("unit-1", condition=LaunchConditionWire(code=code())),
            agent_unit("unit-2", source_order=1, waits=_waits_on("unit-1")),
        ),
        condition_evaluator=lambda unit, waited, context: (verdict, "predicate"),
        agent_dispatcher=agents,
    )
    assert progress.admission_complete
    assert agents.calls == ["unit-2"]
    assert _waited_outcomes(response_dir, "unit-2")[0]["outcome"] == verdict


def test_cancelled_dispatch_resolves_its_dependent_at_once(tmp_path: Path) -> None:
    calls: list[str] = []

    def dispatcher(unit: LaunchUnitWire, fingerprint: str) -> Any:
        del fingerprint
        calls.append(unit.logical_id)
        if unit.logical_id == "unit-1":
            extra = {"cancelled_before_dispatch": True}
            return False, None, "cancelled", [], extra
        return True, "second", None, []

    progress, response_dir = run_plan(
        tmp_path,
        plan(
            agent_unit("unit-1"),
            agent_unit("unit-2", source_order=1, waits=_waits_on("unit-1")),
        ),
        agent_dispatcher=dispatcher,
    )
    assert progress.admission_complete
    assert calls == ["unit-1", "unit-2"]
    assert _waited_outcomes(response_dir, "unit-2")[0]["outcome"] == "cancelled"


# --- agent producers ------------------------------------------------------


def _agent_chain(
    tmp_path: Path, producer: Any
) -> tuple[Callable[[], Any], _Dispatcher, Path]:
    agents = _Dispatcher(("unit-1", producer))
    launch_plan = plan(
        agent_unit("unit-1"),
        agent_unit("unit-2", source_order=1, waits=_waits_on("unit-1")),
    )

    def run() -> Any:
        progress, _ = run_plan(tmp_path, launch_plan, agent_dispatcher=agents)
        return progress

    return run, agents, tmp_path / "bundle"


@pytest.mark.parametrize(
    ("done", "outcome"),
    [
        ("completed", "launched"),
        ("failed", "launch_error"),
        ("killed", "launch_error"),
    ],
)
def test_dependent_waits_for_the_agent_tofinish_agent_record(
    tmp_path: Path, done: str, outcome: str
) -> None:
    artifacts_dir = add_agent_record("builder", pid=os.getpid())
    run, agents, bundle = _agent_chain(
        tmp_path, _launched_agent(artifacts_dir, name="builder", pid=os.getpid())
    )
    assert not run().admission_complete
    assert not run().admission_complete
    assert agents.calls == ["unit-1"]

    finish_agent_record(artifacts_dir, done)
    assert run().admission_complete
    assert agents.calls == ["unit-1", "unit-2"]
    (waited,) = _waited_outcomes(bundle, "unit-2")
    assert (waited["outcome"], waited["message"]) == (outcome, done)
    assert waited["identity"] == "builder"


def test_older_agent_with_a_reused_name_does_not_settle_the_producer(
    tmp_path: Path,
) -> None:
    """The new runner has not written its metadata yet; the old record is done."""
    old = add_agent_record("builder", timestamp="20261201000000", outcome="completed")
    launched_dir = old.parent / "20261212100000"
    run, agents, _bundle = _agent_chain(
        tmp_path, _launched_agent(launched_dir, name="builder", pid=os.getpid())
    )
    assert not run().admission_complete

    add_agent_record("builder", pid=os.getpid())
    assert not run().admission_complete
    assert agents.calls == ["unit-1"]

    finish_agent_record(launched_dir, "completed")
    assert run().admission_complete


def test_agent_session_settles_only_after_its_last_turn(tmp_path: Path) -> None:
    """A planner turn ends long before the coder it hands off to."""
    planner = add_agent_record(
        "builder--plan",
        outcome="completed",
        workflow_name="builder",
        agent_session="builder",
        role_suffix="--plan",
    )
    coder = add_agent_record(
        "builder--code",
        timestamp="20261212110000",
        pid=os.getpid(),
        workflow_name="builder",
        agent_session="builder",
        role_suffix="--code",
        parent_timestamp=planner.name,
    )
    run, agents, bundle = _agent_chain(
        tmp_path, _launched_agent(planner, name="builder", pid=DEAD_PID)
    )
    assert not run().admission_complete
    assert agents.calls == ["unit-1"]

    finish_agent_record(coder, "failed")
    assert run().admission_complete
    (waited,) = _waited_outcomes(bundle, "unit-2")
    assert (waited["outcome"], waited["message"]) == ("launch_error", "failed")


def test_session_ending_on_a_monitor_turn_reports_success(tmp_path: Path) -> None:
    """A monitor turn's own marker says ``monitored``, which is not a failure."""
    starter = add_agent_record(
        "builder--0",
        outcome="completed",
        workflow_name="builder",
        agent_session="builder",
    )
    monitor = add_agent_record(
        "builder--mon",
        timestamp="20261212110000",
        workflow_name="builder",
        agent_session="builder",
        parent_timestamp=starter.name,
        turn_kind="monitor",
        monitor_state="running",
    )
    run, agents, bundle = _agent_chain(
        tmp_path, _launched_agent(starter, name="builder", pid=DEAD_PID)
    )
    assert not run().admission_complete
    assert agents.calls == ["unit-1"]

    finish_agent_record(monitor, "monitored", monitor_state="completed")
    assert run().admission_complete
    (waited,) = _waited_outcomes(bundle, "unit-2")
    assert (waited["outcome"], waited["message"]) == ("launched", "completed")


def test_unnamed_agent_settles_when_its_runner_exits(tmp_path: Path) -> None:
    launched_dir = tmp_path / "20261212100000"
    run, agents, bundle = _agent_chain(
        tmp_path, _launched_agent(launched_dir, name=None, pid=os.getpid())
    )
    receipt = bundle / "launch_admission/units/unit-1.json"
    assert not run().admission_complete
    assert agents.calls == ["unit-1"]
    recorded = json.loads(receipt.read_text())
    assert recorded["identity"] == f"pid:{os.getpid()}"
    assert recorded["process_identity"] == process_identity_token(os.getpid())

    # The same PID now belongs to a different process: the runner is gone.
    recorded["process_identity"] = "previous-boot:1"
    receipt.write_text(json.dumps(recorded), encoding="utf-8")
    assert run().admission_complete
    assert agents.calls == ["unit-1", "unit-2"]
    (waited,) = _waited_outcomes(bundle, "unit-2")
    assert waited["outcome"] == "launch_error"


@pytest.mark.parametrize("runner_named_itself", [True, False])
def test_unnamed_agent_reports_the_outcome_it_recorded(
    tmp_path: Path, runner_named_itself: bool
) -> None:
    launched_dir = add_agent_record(
        "auto-name" if runner_named_itself else "", outcome="completed"
    )
    run, agents, bundle = _agent_chain(
        tmp_path, _launched_agent(launched_dir, name=None, pid=DEAD_PID)
    )
    assert run().admission_complete
    assert agents.calls == ["unit-1", "unit-2"]
    (waited,) = _waited_outcomes(bundle, "unit-2")
    assert (waited["outcome"], waited["message"]) == ("launched", "completed")


@pytest.mark.parametrize("done", [None, "failed"])
def test_named_agent_that_died_before_recording_its_name_settles(
    tmp_path: Path, done: str | None
) -> None:
    """Regression: a lead crashed at launch, and its dependents waited forever."""
    launched_dir = add_agent_record("", outcome=done)
    run, agents, bundle = _agent_chain(
        tmp_path, _launched_agent(launched_dir, name="builder", pid=DEAD_PID)
    )
    assert run().admission_complete
    assert agents.calls == ["unit-1", "unit-2"]
    (waited,) = _waited_outcomes(bundle, "unit-2")
    assert waited["outcome"] == "launch_error"
    assert waited["message"] == (done or "agent exited without a result")
    assert waited["identity"] == "builder"


def test_named_agent_still_starting_does_not_settle(tmp_path: Path) -> None:
    launched_dir = add_agent_record("", pid=os.getpid())
    run, agents, _bundle = _agent_chain(
        tmp_path, _launched_agent(launched_dir, name="builder", pid=os.getpid())
    )
    assert not run().admission_complete
    assert agents.calls == ["unit-1"]


def test_named_agent_that_recorded_its_name_still_owns_its_wait(
    tmp_path: Path,
) -> None:
    """Its process is gone, but a later turn of the session may still run."""
    launched_dir = add_agent_record("builder", pid=DEAD_PID)
    run, agents, _bundle = _agent_chain(
        tmp_path, _launched_agent(launched_dir, name="builder", pid=DEAD_PID)
    )
    assert not run().admission_complete
    assert agents.calls == ["unit-1"]


@pytest.mark.parametrize("alive", [True, False])
def test_receipt_without_a_pid_uses_the_runner_metadata(
    tmp_path: Path, alive: bool
) -> None:
    """A coordinator already running across the upgrade wrote such receipts."""
    launched_dir = add_agent_record("", pid=os.getpid() if alive else DEAD_PID)
    run, agents, bundle = _agent_chain(
        tmp_path, _launched_agent(launched_dir, name="builder", pid=os.getpid())
    )
    assert not run().admission_complete
    receipt = bundle / "launch_admission/units/unit-1.json"
    recorded = json.loads(receipt.read_text())
    assert recorded.pop("pid") == os.getpid()
    del recorded["process_identity"]
    receipt.write_text(json.dumps(recorded), encoding="utf-8")

    assert run().admission_complete is not alive
    assert agents.calls == (["unit-1"] if alive else ["unit-1", "unit-2"])


def test_remote_producer_still_resolves_at_launch(tmp_path: Path) -> None:
    remote = LaunchUnitWire(
        logical_id="unit-1",
        source_order=0,
        payload=AgentUnitWire(prompt="Work", dispatch_target="apollo"),
    )
    agents = _Dispatcher(("unit-1", (True, "observer", None, [])))
    progress, response_dir = run_plan(
        tmp_path,
        plan(remote, agent_unit("unit-2", source_order=1, waits=_waits_on("unit-1"))),
        agent_dispatcher=agents,
    )
    assert progress.admission_complete
    assert agents.calls == ["unit-1", "unit-2"]
    assert _waited_outcomes(response_dir, "unit-2")[0]["outcome"] == "launched"


def test_idle_coordinator_backs_off_while_a_producer_runs(tmp_path: Path) -> None:
    add_proc_record("proc-build")
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 8:
            update_proc("proc-build", status="success")

    agents = _Dispatcher()
    progress = AdmissionEngine(
        plan=plan(
            proc_unit("unit-1", tmp_path),
            agent_unit("unit-2", source_order=1, waits=_waits_on("unit-1")),
        ),
        admission_dir=tmp_path / "launch_admission",
        request_id="req-idle",
        sleep=sleep,
        proc_dispatcher=_Dispatcher(("unit-1", (True, "proc-build", None, []))),
        agent_dispatcher=agents,
    ).run()

    assert progress.complete
    assert agents.calls == ["unit-2"]
    assert sleeps[0] == POLL_SECONDS
    assert sleeps == sorted(sleeps)
    assert sleeps[-1] == MAX_IDLE_POLL_SECONDS


def test_fanout_agent_unit_waits_for_every_spawned_agent_to_settle(
    tmp_path: Path,
) -> None:
    """A typed unit that fans out into several agents settles only after all do."""
    first_dir = add_agent_record("work.a", timestamp="20261212100000", pid=os.getpid())
    second_dir = add_agent_record("work.b", timestamp="20261212100001", pid=os.getpid())
    spawned = [
        AgentLaunchResult(
            pid=os.getpid(),
            workspace_num=2,
            workspace_dir="",
            output_path="",
            artifacts_dir=str(first_dir),
            agent_name="work.a",
        ),
        AgentLaunchResult(
            pid=os.getpid(),
            workspace_num=3,
            workspace_dir="",
            output_path="",
            artifacts_dir=str(second_dir),
            agent_name="work.b",
        ),
    ]
    run, agents, bundle = _agent_chain(tmp_path, (True, "work.a", None, spawned))

    assert not run().admission_complete
    assert agents.calls == ["unit-1"]

    # Finishing only the first variant must not unblock the waiting unit.
    finish_agent_record(first_dir, "completed")
    assert not run().admission_complete
    assert agents.calls == ["unit-1"]

    # Once every variant settles, the dependent unit dispatches.
    finish_agent_record(second_dir, "completed")
    assert run().admission_complete
    assert agents.calls == ["unit-1", "unit-2"]
    (waited,) = _waited_outcomes(bundle, "unit-2")
    assert waited["outcome"] == "launched"
    assert waited["identity"] == "work.a,work.b"


def test_fanout_agent_unit_reports_failure_when_any_variant_fails(
    tmp_path: Path,
) -> None:
    first_dir = add_agent_record("work.a", timestamp="20261212100000", pid=os.getpid())
    second_dir = add_agent_record("work.b", timestamp="20261212100001", pid=os.getpid())
    spawned = [
        AgentLaunchResult(
            pid=os.getpid(),
            workspace_num=2,
            workspace_dir="",
            output_path="",
            artifacts_dir=str(first_dir),
            agent_name="work.a",
        ),
        AgentLaunchResult(
            pid=os.getpid(),
            workspace_num=3,
            workspace_dir="",
            output_path="",
            artifacts_dir=str(second_dir),
            agent_name="work.b",
        ),
    ]
    run, agents, bundle = _agent_chain(tmp_path, (True, "work.a", None, spawned))

    assert not run().admission_complete
    finish_agent_record(first_dir, "completed")
    finish_agent_record(second_dir, "failed")
    assert run().admission_complete
    assert agents.calls == ["unit-1", "unit-2"]
    (waited,) = _waited_outcomes(bundle, "unit-2")
    assert (waited["outcome"], waited["message"], waited["identity"]) == (
        "launch_error",
        "failed",
        "work.b",
    )
