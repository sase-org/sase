"""``sase role request`` through the real lock, scan, and admission engine."""

from __future__ import annotations

import json
import multiprocessing
import os
import queue
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.role_request import (
    ALREADY_ENOUGH,
    GRANTED,
    REFUSED,
    STAGED,
)
from sase.agent.staged_handoff import read_staged_handoff
from sase.axe.role_grant import end_role_grant, with_role_request_notice
from sase.axe.run_agent_successor_admission import admit_inprocess_successor
from tests._queue_role_weight_helpers import (
    finish,
    occupied,
    own_process_fields,
    planner,
    read_turn,
    role_weights,
    write_turn,
)
from tests._role_request_helpers import (
    ASKING,
    OTHER,
    WHY,
    ask,
    edit_turn,
    next_turn,
    other_agent,
    staged_payload,
    weight_and_role,
    worker_machine,
)


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    monkeypatch.setattr("sase.agent.role_request._QUEUE_TURN_SECONDS", 0.05)
    monkeypatch.setattr("sase.agent.role_request._QUEUE_POLL_SECONDS", 0.01)
    return path


# -- the four replies ----------------------------------------------------------


def test_a_request_that_fits_grows_the_running_turn(home: Path) -> None:
    turn = planner(home, agent_role="planner")
    with worker_machine(4):
        reply = ask(turn)
        assert (reply.outcome, reply.held_weight) == (GRANTED, 4.0)
        assert "You hold 4 units until this turn ends" in reply.message
        assert occupied() == {ASKING: 4.0}
        again = ask(turn)
    assert again.outcome == ALREADY_ENOUGH
    assert weight_and_role(turn) == (4.0, True, "worker")
    grant = read_turn(turn)["role_grant"]
    assert grant["granted_at"] and grant["ended_at"] is None
    assert {key: grant[key] for key in ("role", "weight", "reason", "how")} == {
        "role": "worker",
        "weight": 4.0,
        "reason": WHY,
        "how": "at_once",
    }
    assert read_staged_handoff(str(turn)) is None


def test_a_request_without_room_stages_the_next_turn(home: Path) -> None:
    turn = planner(home)
    other_agent(home, 2.0)
    with worker_machine(5):
        reply = ask(turn)
    assert reply.outcome == STAGED
    assert "Don't run the command" in reply.message
    # The turn holds what it held, and it has a record of having asked.
    assert occupied() == {ASKING: 1.0, OTHER: 2.0}
    asked = read_turn(turn)["role_grant"]
    assert (asked["how"], asked["granted_at"]) == ("handed_on", None)

    payload = staged_payload(turn)
    assert payload["name_token"] == "worker"
    assert payload["reason"] == WHY
    assert payload["fresh"] is False and payload["model"] is None
    assert "You hold 4 units until this turn ends" in payload["prompt"]
    assert payload["prompt"].endswith(WHY)
    queued = payload["role_grant"]
    assert queued["how"] == "queued"
    assert queued["requested_at"] == asked["requested_at"]


def test_a_request_above_the_machine_limit_is_refused(home: Path) -> None:
    turn = planner(home)
    before = read_turn(turn)
    with worker_machine(2):
        reply = ask(turn)
    assert reply.outcome == REFUSED
    assert "worker needs 4, machine limit is 2" in reply.message
    assert read_staged_handoff(str(turn)) is None
    assert read_turn(turn) == before


def test_a_project_without_a_worker_weight_never_needs_a_grant(home: Path) -> None:
    turn = planner(home)
    with worker_machine(4), role_weights({}):
        assert ask(turn).outcome == ALREADY_ENOUGH


def test_requests_that_make_no_sense_are_refused(home: Path) -> None:
    turn = planner(home)
    queued = planner(home, OTHER, run_started_at=None)
    with worker_machine(8):
        unknown = ask(turn, "wroker")
        assert "Valid roles: default, planner, researcher, worker" in unknown.message
        for reply in (unknown, ask(turn, reason="  "), ask(queued)):
            assert reply.outcome == REFUSED
    assert "role_grant" not in read_turn(turn)


def test_a_turn_that_already_handed_off_cannot_grow(home: Path) -> None:
    turn = planner(home)
    blocker = other_agent(home, 4.0)
    with worker_machine(5):
        assert ask(turn).outcome == STAGED
        finish(blocker)
        # There is room now, but the turn has said that it is ending.
        assert ask(turn).outcome == REFUSED
    assert weight_and_role(turn)[0] == 1.0


def test_the_pipe_chain_limit_applies(home: Path) -> None:
    turn = planner(home, pipe_depth=2)
    other_agent(home, 4.0)
    with (
        worker_machine(5),
        patch("sase.agent.role_request.get_max_agent_pipe_chain", return_value=2),
    ):
        reply = ask(turn)
    assert reply.outcome == REFUSED
    assert "max_agent_pipe_chain=2" in reply.message
    assert "role_grant" not in read_turn(turn)


def test_a_grant_that_was_not_saved_is_not_promised(home: Path) -> None:
    turn = planner(home)
    with (
        worker_machine(8),
        # What a full disk looks like: the helper swallows the error.
        patch("sase.axe.role_grant.update_meta_fields"),
    ):
        reply = ask(turn)
    assert reply.outcome == REFUSED
    assert "could not be saved" in reply.message
    assert occupied() == {ASKING: 1.0}


# -- others on the machine -----------------------------------------------------


def _queued(home: Path) -> Path:
    path = planner(
        home, OTHER, agent_session="other", name="other", run_started_at=None
    )
    (path / "waiting.json").write_text(
        json.dumps(
            {
                "slot_requested_at": "2026-12-29T12:00:00+00:00",
                "queue_weight": 1.0,
                "timestamp": OTHER,
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("starts", [True, False])
def test_a_queued_agent_that_can_start_goes_first(home: Path, starts: bool) -> None:
    turn = planner(home)
    queued = _queued(home)

    def poll(_seconds: float) -> None:
        if starts:
            (queued / "waiting.json").unlink(missing_ok=True)
            edit_turn(queued, run_started_at="2026-12-29T12:00:01+00:00")

    with (
        worker_machine(8),
        patch("sase.agent.role_request._QUEUE_TURN_SECONDS", 0.5),
        patch("sase.agent.role_request.time.sleep", poll),
    ):
        assert ask(turn).outcome == (GRANTED if starts else STAGED)
    assert occupied() == ({ASKING: 4.0, OTHER: 1.0} if starts else {ASKING: 1.0})


def test_a_hold_stops_only_the_extra_units(home: Path) -> None:
    from sase.core.agent_hold_facade import arm_agent_hold

    turn = planner(home)
    armer = other_agent(home, 1.0)
    # An armer whose process is gone, or started before this boot, holds nothing.
    edit_turn(armer, pid=os.getpid(), run_started_at=datetime.now(UTC).isoformat())
    with worker_machine(16):
        with patch.dict(os.environ, {"SASE_ARTIFACTS_DIR": str(armer)}):
            arm_agent_hold(names=["s--plan"], scope="project", ttl_seconds=60.0)
        assert ask(turn).outcome == STAGED
    assert occupied() == {ASKING: 1.0, OTHER: 1.0}


#: Far longer than a busy host needs. A runner that dies is reported at once, so
#: only a real hang waits this long.
_RUNNER_PATIENCE = 300


def _in_process(home: str, stamp: str, limit: int, barrier: Any, results: Any) -> None:
    """One runner: its light turn asks, and its next turn waits if it has to."""
    os.environ["SASE_HOME"] = home
    root = planner(
        Path(home),
        stamp,
        name=f"{stamp}--plan",
        agent_session=stamp,
        **own_process_fields(),
    )
    with (
        worker_machine(limit),
        patch("sase.axe.run_agent_wait_slots._RUNNER_SLOT_POLL_INTERVAL", 0.05),
    ):
        barrier.wait(timeout=_RUNNER_PATIENCE)
        reply = ask(root)
        results.put((stamp, reply.outcome, sum(occupied().values())))
        barrier.wait(timeout=_RUNNER_PATIENCE)
        if reply.outcome == STAGED:
            end_role_grant(str(root))
            worker = Path(next_turn(root, staged_payload(root)))
            ctx = SimpleNamespace(
                artifacts_dir=str(root), cl_name="cl", agent_meta=read_turn(root)
            )
            state = SimpleNamespace(
                current_artifacts_dir=str(worker), current_prompt="Go on"
            )
            admit_inprocess_successor(ctx, state)  # type: ignore[arg-type]
            results.put((stamp, "ran", sum(occupied().values())))
            finish(worker)
        else:
            results.put((stamp, "ran", sum(occupied().values())))
        finish(root)


def _next_result(results: Any, runners: list[Any]) -> tuple[str, str, float]:
    deadline = time.monotonic() + _RUNNER_PATIENCE
    while True:
        try:
            return results.get(timeout=1)
        except queue.Empty:
            exits = [runner.exitcode for runner in runners]
            assert not any(exits), f"a runner died; exit codes {exits}"
            assert time.monotonic() < deadline, f"no result; exit codes {exits}"


def _run_together(home: Path, count: int, limit: int) -> list[tuple[str, str, float]]:
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(count), context.Queue()
    runners = [
        context.Process(
            target=_in_process,
            args=(str(home), f"2026122913000{index}", limit, barrier, results),
            daemon=True,
        )
        for index in range(count)
    ]
    for runner in runners:
        runner.start()
    seen = [_next_result(results, runners) for _ in range(2 * count)]
    for runner in runners:
        runner.join(timeout=_RUNNER_PATIENCE)
        assert runner.exitcode == 0
    return seen


def test_two_requests_at_once_never_share_the_same_units(home: Path) -> None:
    seen = _run_together(home, 2, limit=5)
    outcomes = sorted(outcome for _, outcome, _ in seen if outcome != "ran")
    assert outcomes == [GRANTED, STAGED]
    assert all(total <= 5 for _, _, total in seen)


def test_four_light_agents_on_a_small_machine_all_get_their_turn(home: Path) -> None:
    seen = _run_together(home, 4, limit=4)
    assert [outcome for _, outcome, _ in seen].count(STAGED) == 4
    assert len({stamp for stamp, outcome, _ in seen if outcome == "ran"}) == 4
    assert all(total <= 4 for _, _, total in seen)


# -- the instruction -----------------------------------------------------------


@pytest.mark.parametrize(
    ("meta", "weights", "shown"),
    [
        ({}, {"worker": 4}, "you hold 1 capacity unit."),
        ({"queue_weight": 2.0}, {"worker": 4}, "you hold 2 capacity units."),
        ({"queue_weight": 4.0}, {"worker": 4}, None),
        ({}, {}, None),
        ({"run_started_at": None}, {"worker": 4}, None),
    ],
)
def test_only_a_light_turn_is_told_how_to_ask(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    meta: dict[str, Any],
    weights: dict[str, float],
    shown: str | None,
) -> None:
    turn = str(planner(home, **meta))
    with role_weights(weights):
        assert with_role_request_notice("/plan it", turn) == "/plan it"
        monkeypatch.setenv("SASE_AGENT", "1")
        monkeypatch.setenv("SASE_ARTIFACTS_DIR", turn)
        prompt = with_role_request_notice("/plan it", turn)
        assert with_role_request_notice("/plan it", None) == "/plan it"
    if shown is None:
        assert prompt == "/plan it"
    else:
        assert prompt.startswith("/plan it\n\nHost notice: " + shown)
        assert "sase role request worker '<what you will run and why>'" in prompt


# -- the command ---------------------------------------------------------------


def test_the_command_refuses_outside_an_agent(home: Path) -> None:
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("SASE_")
    }
    result = subprocess.run(
        [sys.executable, "-m", "sase", "role", "request", "-j", "worker", WHY],
        env={**env, "SASE_HOME": str(home)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    reply = json.loads(result.stdout)
    assert reply["outcome"] == REFUSED
    assert "only available inside a sase agent" in reply["message"]


@pytest.mark.parametrize("json_output", [True, False])
def test_the_command_prints_the_reply(
    home: Path, capsys: pytest.CaptureFixture[str], json_output: bool
) -> None:
    from sase.main.parser import create_parser
    from sase.main.role_handler import handle_role_command

    turn = write_turn(home, ASKING, read_turn(planner(home)))
    argv = ["role", "request", "worker", WHY, *(["-j"] if json_output else [])]
    env = {"SASE_AGENT": "1", "SASE_ARTIFACTS_DIR": str(turn)}
    with (
        worker_machine(8),
        patch.dict(os.environ, env),
    ):
        assert handle_role_command(create_parser().parse_args(argv)) == 0
    out = capsys.readouterr().out
    if json_output:
        assert json.loads(out)["outcome"] == GRANTED
    else:
        assert out.startswith("Granted. You hold 4 units until this turn ends.")
