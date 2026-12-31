"""How a granted role ends, and what later turns and new attempts start with."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.role_request import GRANTED, STAGED
from sase.axe.agent_meta import overlay_live_auto_keys
from sase.axe.queue_weight_stamp import (
    SASE_ROLE_GRANT_ENV,
    consume_role_grant_env,
    relaunch_queue_weight_role_env,
)
from sase.axe.role_grant import end_role_grant
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.axe.run_agent_markers import record_run_started_at
from sase.axe.run_agent_successor_admission import admit_inprocess_successor
from sase.monitor._settlement_followup import settle_claim_and_followup
from sase.monitor.member import create_monitor_member
from tests._queue_role_weight_helpers import (
    boot_turn,
    occupied,
    own_process_fields,
    planner,
    read_turn,
)
from tests._role_request_helpers import (
    ASKING,
    OTHER,
    ask,
    edit_turn,
    next_turn,
    other_agent,
    staged_payload,
    weight_and_role,
    worker_machine,
)

LATER = "20261229120300"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    return path


def _granted(home: Path, **meta: Any) -> Path:
    turn = planner(home, **{**own_process_fields(), "agent_role": "planner", **meta})
    with worker_machine(8):
        assert ask(turn).outcome == GRANTED
    return turn


def _queued(home: Path) -> tuple[Path, Path]:
    """Return a turn that found no room, and the next turn that it staged."""
    root = planner(home, **own_process_fields(), agent_role="planner")
    blocker = other_agent(home, 4.0)
    with worker_machine(5):
        assert ask(root).outcome == STAGED
        worker = Path(next_turn(root, staged_payload(root)))
    (blocker / "done.json").write_text("{}", encoding="utf-8")
    return root, worker


def _admit(root: Path, worker: Path, limit: int = 4) -> None:
    ctx = SimpleNamespace(
        artifacts_dir=str(root), cl_name="cl", agent_meta=read_turn(root)
    )
    state = SimpleNamespace(current_artifacts_dir=str(worker), current_prompt="Go on")
    with worker_machine(limit):
        admit_inprocess_successor(ctx, state)  # type: ignore[arg-type]


def _later_turn(turn: Path) -> tuple[Any, Any, Any]:
    with worker_machine(8):
        return weight_and_role(
            create_followup_artifacts(
                "proj",
                read_turn(turn),
                "--1",
                turn.name,
                agent_name_override="s--1",
                workflow_name="s",
                prev_artifacts_dir=str(turn),
            )
        )


# -- the turn ends -------------------------------------------------------------


@pytest.mark.parametrize("weight", [1.0, 2.0])
def test_a_grant_ends_with_its_turn(home: Path, weight: float) -> None:
    turn = _granted(home, queue_weight=weight)
    assert occupied() == {ASKING: 4.0}
    assert end_role_grant(str(turn))
    assert not end_role_grant(str(turn))
    assert weight_and_role(turn) == (weight, False, "planner")
    grant = read_turn(turn)["role_grant"]
    assert grant["granted_at"] < grant["ended_at"]
    assert occupied() == {ASKING: weight}
    assert _later_turn(turn)[::2] == (weight, "planner")


def test_a_later_turn_starts_light_even_if_the_runner_died(home: Path) -> None:
    # Recovery builds the next turn from a record whose grant nobody ended.
    assert _later_turn(_granted(home))[::2] == (1.0, "planner")


def test_a_runner_write_keeps_the_grant_and_its_end(home: Path) -> None:
    turn = planner(home)
    stale = read_turn(turn)
    with worker_machine(8):
        assert ask(turn).outcome == GRANTED
    for expected in ((4.0, True, "worker"), (1.0, False, None)):
        memory = {**stale, "exec_llm_provider": "claude"}
        overlay_live_auto_keys(str(turn), memory)
        edit_turn(turn, **memory)
        assert weight_and_role(turn) == expected
        assert read_turn(turn)["role_grant"]["reason"]
        end_role_grant(str(turn))


@pytest.mark.parametrize("fails", [False, True])
def test_the_loop_ends_a_grant_before_it_finalizes(tmp_path: Path, fails: bool) -> None:
    from tests._axe_run_agent_runner_retry_helpers import (
        EXEC,
        WorkflowResult,
        base_patches,
        run_main,
    )

    ended: list[str | None] = []
    patches = base_patches(str(tmp_path / "artifacts"))

    def execute(*_args: Any, **_kwargs: Any) -> WorkflowResult:
        if fails:
            raise RuntimeError("boom")
        return WorkflowResult("success")

    patches[f"{EXEC}.get_retry_config"] = lambda *_args: None
    patches[f"{EXEC}.end_role_grant"] = lambda _dir, how=None: ended.append(how)
    patches["sase.macro.workflow_runner.execute_workflow"] = execute
    try:
        run_main(patches, tmp_path)
    except (RuntimeError, SystemExit):
        assert fails
    # A failed attempt gives grown units back before any retry waits.
    assert ended == (["at_once", None] if fails else [None])


# -- the next turn -------------------------------------------------------------


def test_the_next_turn_waits_on_the_whole_machine_and_then_steps_down(
    home: Path,
) -> None:
    root, worker = _queued(home)
    assert "run_started_at" not in read_turn(worker)
    assert weight_and_role(worker) == (4.0, True, "worker")
    # A worker that starts on its own is limited to 3 of these 4 units.
    settings = {"worker": {"weight": 4, "capacity": "0.75x"}}
    with patch("tests._role_request_helpers.ROLE_WEIGHTS", {"worker": 4}):
        with patch(
            "sase.core.runner_slots._queue_weight._role_config", return_value=settings
        ):
            _admit(root, worker)
    assert occupied() == {worker.name: 4.0}
    grant = read_turn(worker)["role_grant"]
    assert (grant["how"], bool(grant["granted_at"])) == ("queued", True)

    assert end_role_grant(str(worker))
    assert occupied() == {worker.name: 1.0}
    assert _later_turn(worker)[::2] == (1.0, "planner")


def test_a_role_budget_does_not_bind_a_requested_role(home: Path) -> None:
    from sase.axe.run_agent_wait_slots import try_claim_runner_slot_without_parking

    root, worker = _queued(home)
    end_role_grant(str(root))
    other_agent(home, 4.0, LATER)
    settings = {"worker": {"weight": 4, "capacity": "0.75x"}}

    def claim(meta: dict[str, Any]) -> str | None:
        return try_claim_runner_slot_without_parking(
            str(worker),
            "cl",
            worker.name,
            meta,
            wait_runners=None,
            queue_weight=4.0,
            queue_weight_explicit=True,
            claim=lambda: "started",
        )

    edit_turn(root, queue_weight=0.0, queue_weight_explicit=True)
    with (
        worker_machine(8),
        patch(
            "sase.core.runner_slots._queue_weight._role_config", return_value=settings
        ),
    ):
        meta = read_turn(worker)
        ordinary = {key: meta[key] for key in meta if key != "role_grant"}
        assert claim(ordinary) is None
        assert claim(meta) == "started"


def test_stopping_the_queued_turn_leaves_nothing_held(home: Path) -> None:
    root, worker = _queued(home)
    seen: list[dict[str, float]] = []

    def stopped(*_args: Any, **_kwargs: Any) -> str:
        seen.append(occupied())
        raise SystemExit(143)

    with (
        patch("sase.axe.run_agent_successor_admission.wait_for_runner_slot", stopped),
        pytest.raises(SystemExit),
    ):
        _admit(root, worker)
    # Nothing was held while it waited, and the turn never started.
    assert seen == [{}]
    assert "run_started_at" not in read_turn(worker)
    end_role_grant(str(worker))
    for path in (root, worker):
        (path / "done.json").write_text('{"outcome": "killed"}', encoding="utf-8")
    assert occupied() == {}


# -- the monitor ---------------------------------------------------------------


def _monitor(turn: Path, override: float | None = None) -> Path:
    with worker_machine(8):
        path = create_monitor_member(
            "proj",
            read_turn(turn),
            lane="s",
            suffix="--mon",
            prev_artifacts_timestamp=turn.name,
            workspace_num=3,
            monitor_id="abc123def456",
            command="just check",
            cwd="/work",
            label="check",
            reason="verify",
            next_action=None,
            start_status="TESTING",
            stop_status="TESTED",
            timeout_seconds=60,
            tail_lines=10,
            next_output="none",
            request_fingerprint="f",
            starter_artifacts_dir=str(turn),
            queue_weight_override=override,
        )
    edit_turn(path, pid=os.getpid(), agent_session_turn_id="abc123def456")
    return Path(path)


def test_a_monitor_keeps_the_grant_until_its_command_is_done(home: Path) -> None:
    turn = _granted(home)
    monitor = _monitor(turn)
    end_role_grant(str(turn))
    assert occupied() == {ASKING: 4.0}
    assert weight_and_role(monitor)[::2] == (4.0, "planner")

    meta = read_turn(monitor)
    held_at_launch: list[dict[str, float]] = []

    def launch(*_args: Any, **_kwargs: Any) -> bool:
        held_at_launch.append(occupied())
        return True

    settle_claim_and_followup(
        str(monitor),
        {**meta, "monitor_next_action": "Read the result"},
        monitor_state="completed",
        exit_code=0,
        elapsed_seconds=1.0,
        capture=SimpleNamespace(),  # type: ignore[arg-type]
        timeout_kind=None,
        project_name="proj",
        launch_followup=launch,
    )
    # The follow-up joins the claim while the monitor is still live.
    assert held_at_launch == [{ASKING: 1.0}]
    assert weight_and_role(monitor) == (1.0, False, "planner")


def test_a_wait_monitor_still_holds_nothing(home: Path) -> None:
    turn = _granted(home)
    monitor = _monitor(turn, override=0.0)
    assert weight_and_role(monitor)[:2] == (0.0, True)
    assert _later_turn(monitor)[::2] == (1.0, "planner")


# -- a new attempt -------------------------------------------------------------


@pytest.mark.parametrize("ended", [False, True])
def test_a_turn_that_grew_is_retried_at_its_own_weight(home: Path, ended: bool) -> None:
    turn = _granted(home)
    if ended:
        end_role_grant(str(turn))
    assert relaunch_queue_weight_role_env(read_turn(turn)) == {
        "SASE_QUEUE_WEIGHT_ROLE": "planner"
    }
    # A runner that was cut off boots again in the same directory.
    with worker_machine(8):
        boot_turn(home, ASKING)
    assert weight_and_role(turn)[::2] == (1.0, "planner")
    assert "role_grant" not in read_turn(turn)


@pytest.mark.parametrize("ended", [False, True])
def test_a_turn_that_started_as_a_worker_is_retried_as_one(
    home: Path, monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    root, worker = _queued(home)
    _admit(root, worker)
    if ended:
        end_role_grant(str(worker))
    env = relaunch_queue_weight_role_env(read_turn(worker))
    monkeypatch.setenv(SASE_ROLE_GRANT_ENV, env[SASE_ROLE_GRANT_ENV])
    grant = consume_role_grant_env()
    assert grant is not None and SASE_ROLE_GRANT_ENV not in os.environ
    assert grant["granted_at"] is None and grant["ended_at"] is None
    with worker_machine(8):
        # The second boot is a re-exec, which has used up the launch value.
        for told in (grant, None):
            again = boot_turn(home, LATER, role_grant=told)
            assert weight_and_role(again) == (4.0, True, "worker")
    edit_turn(again, run_started_at="2026-12-29T12:00:00+00:00")
    assert end_role_grant(str(again))
    assert weight_and_role(again)[::2] == (1.0, "planner")


def test_the_turn_that_only_asked_is_retried_light(home: Path) -> None:
    root, _ = _queued(home)
    assert relaunch_queue_weight_role_env(read_turn(root)) == {
        "SASE_QUEUE_WEIGHT_ROLE": "planner"
    }


def test_a_first_start_stamp_does_not_undo_the_queued_grant(home: Path) -> None:
    root, worker = _queued(home)
    _admit(root, worker)
    meta = read_turn(worker)
    record_run_started_at(str(worker), {**meta, "role_grant": {}})
    assert read_turn(worker)["role_grant"] == meta["role_grant"]
    assert json.loads(json.dumps(meta["role_grant"]))["weight"] == 4.0
    assert OTHER not in occupied()
