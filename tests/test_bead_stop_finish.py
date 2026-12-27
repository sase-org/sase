"""A turn either finishes or is stopped, whoever of the two comes first."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sase.agent import user_kill
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.agent.bead_stop import inspect_bead_agents, runners, stop_runner
from sase.agent.bead_stop.stop_intent import STOP_SOURCE, stop_facts
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.hijack import ledger
from sase.agent.hijack._stop_orchestrator_targets import compute_target_key
from sase.agent.hijack.facts import resolve_and_decide
from sase.agent.hijack.latch import request_latch
from sase.agent.hijack.stop import stop_agent_for_hijack
from sase.agent.process_tree import process_is_running
from sase.agent.staged_handoff import build_plan_staged_record, write_staged_handoff
from sase.agent.user_kill import has_user_kill_intent
from sase.axe.runner_signals import mark_killed, reset_killed, was_killed
from sase.core.process_identity import process_identity_token
from sase.finalizers.owned_turn import finalizer_owned_turn
from sase.llm_provider import invoke_agent
from sase.llm_provider.preprocessing import _PreprocessResult
from sase.llm_provider.types import InvokeResult, LLMInvocationError
from sase.macro.workflow_completion import settle_workflow_review
from sase.turns import finish_boundary
from sase.turns.finish_boundary import (
    TurnStoppedError,
    begin_finish,
    end_finish,
    is_finishing,
)
from tests._axe_run_agent_runner_retry_helpers import (
    ADMISSION,
    EXEC,
    RETRY,
    RUNNER,
    base_patches,
    make_retry_config,
    run_main,
)
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    live_process,  # noqa: F401 (registers the process fixture)
    update_meta,
)
from tests._bead_stop_save_helpers import (
    MakeWorker,
    Worker,
    runner_process,  # noqa: F401 (registers the real_runner fixture)
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
)


@pytest.fixture(autouse=True)
def fresh_kill_flag() -> Iterator[None]:
    reset_killed()
    yield
    reset_killed()


# --- Both orders, with a real runner -----------------------------------------


def assert_goes_on(worker: Worker) -> None:
    """Assert that the runner still has all it needs to commit its work."""
    assert process_is_running(worker.pid) and not has_user_kill_intent(worker.turn)
    assert worker.claim is not None and not worker.claim.pinned
    [agent] = inspect_bead_agents(PROJECT, [worker.bead_id]).left_to_finish
    assert (agent.key, agent.remaining) == (worker.turn, True)


def test_a_turn_that_began_to_finish_first_is_left_to_finish(
    real_runner: Worker,
) -> None:
    before = real_runner.target
    real_runner.ask_to_finish()
    assert real_runner.finish_answer() == "finishing"
    # Its breadcrumb still says that the model works.
    assert before.verdict.kind == "stop"
    for target in (before, real_runner.target):
        assert stop_runner(target).outcome == "finishing"
    assert_goes_on(real_runner)


def test_a_turn_can_begin_to_finish_until_the_last_check(
    real_runner: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = runners.prepare_save

    def finish_meanwhile(target: TurnTarget) -> Any:
        prepared = real(target)
        real_runner.ask_to_finish()
        assert real_runner.finish_answer() == "finishing"
        return prepared

    monkeypatch.setattr(runners, "prepare_save", finish_meanwhile)
    assert stop_runner(real_runner.target).outcome == "finishing"
    assert_goes_on(real_runner)


def test_a_turn_that_was_stopped_first_may_not_finish(
    real_runner: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = user_kill.request_user_kill

    def ask_before_the_signal(pid: int, **kwargs: Any) -> Any:
        # The stop holds the lock now, so the runner has to wait for its answer.
        real_runner.ask_to_finish()
        return real(pid, **kwargs)

    monkeypatch.setattr(user_kill, "request_user_kill", ask_before_the_signal)
    assert stop_runner(real_runner.target).outcome == "stopped"
    assert real_runner.finish_answer() == "stopped"
    assert not is_finishing(real_runner.turn, real_runner.pid, None)
    assert read_json(real_runner.turn, "done.json")["outcome"] == "stopped"


def test_a_stop_that_cannot_get_the_lock_signals_nobody(
    real_runner: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = real_runner.target
    monkeypatch.setattr(finish_boundary, "_STOP_LOCK_SECONDS", 0.1)
    monkeypatch.setattr(
        finish_boundary.finish_boundary.__wrapped__,  # type: ignore[attr-defined]
        "__defaults__",
        (0.1,),
    )
    with finish_boundary.finish_boundary():
        assert stop_runner(target).outcome == "running"
    assert process_is_running(real_runner.pid)
    assert not has_user_kill_intent(real_runner.turn)
    assert real_runner.claim is not None and not real_runner.claim.pinned


# --- The runner's side -------------------------------------------------------


@pytest.fixture(name="own_turn")
def turn_of_this_process(world: CancelWorld) -> tuple[str, str]:
    """Return a bead and a turn at work on it that the test process runs."""
    task = world.task()
    pid = os.getpid()
    turn = world.turn(
        task, pid=pid, process_identity=process_identity_token(pid), **RUNNING
    )
    return task, turn


def tell_to_stop(turn: str, bead_id: str, *, pid: int | None = None) -> None:
    """Record a stop like one that is about to send its signal."""
    pid = pid or os.getpid()
    assert write_user_kill_intent(
        turn,
        pid=pid,
        source=STOP_SOURCE,
        reason=f"bead {bead_id} was canceled, so its agent was stopped",
        bead_cancel=stop_facts(process_identity_token(pid), bead_id, "event"),
    )


def finishing(turn: str) -> bool:
    pid = os.getpid()
    return is_finishing(turn, pid, process_identity_token(pid))


def test_a_finish_is_over_when_the_model_works_again(
    own_turn: tuple[str, str],
) -> None:
    _task, turn = own_turn
    assert not finishing(turn)
    begin_finish(turn)
    assert finishing(turn)
    with finalizer_owned_turn():
        # The finalizers ask the model something, but still finish.
        end_finish(turn)
        assert finishing(turn)
    end_finish(turn)
    assert not finishing(turn)
    end_finish(turn)


def test_a_finish_of_another_process_says_nothing(
    own_turn: tuple[str, str], process: LiveProcess
) -> None:
    _task, turn = own_turn
    begin_finish(turn)
    other = process()
    assert not is_finishing(turn, other["pid"], other["process_identity"])
    assert not is_finishing(turn, os.getpid(), "another-boot:1")


def test_a_damaged_record_of_a_finish_still_protects_the_turn(
    own_turn: tuple[str, str],
) -> None:
    _task, turn = own_turn
    begin_finish(turn)
    [record] = Path(turn).glob(".sase_turn_finishing.json")
    record.write_text("{", encoding="utf-8")
    assert finishing(turn)


def test_a_recorded_stop_counts_even_if_its_signal_never_came(
    world: CancelWorld, own_turn: tuple[str, str]
) -> None:
    task, turn = own_turn
    world.cancel(task)
    tell_to_stop(turn, task)
    with pytest.raises(TurnStoppedError, match=f"bead {task} was canceled"):
        begin_finish(turn)
    # From here on the runner ends like any other that was killed.
    assert was_killed() and not finishing(turn)


def test_a_stop_that_died_before_its_signal_is_void_once_the_bead_is_open(
    world: CancelWorld, own_turn: tuple[str, str]
) -> None:
    task, turn = own_turn
    world.cancel(task)
    tell_to_stop(turn, task)
    world.store.open(task)
    begin_finish(turn)
    assert finishing(turn) and not was_killed()
    assert not has_user_kill_intent(turn)


def test_a_stop_for_an_earlier_process_does_not_hold_this_one_back(
    world: CancelWorld, own_turn: tuple[str, str], process: LiveProcess
) -> None:
    task, turn = own_turn
    world.cancel(task)
    tell_to_stop(turn, task, pid=process()["pid"])
    begin_finish(turn)
    assert finishing(turn)


def test_a_finished_turn_is_not_lost_to_a_stuck_lock(
    own_turn: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, turn = own_turn
    monkeypatch.setattr(finish_boundary, "_FINISH_LOCK_SECONDS", 0.1)
    with finish_boundary.finish_boundary():
        begin_finish(turn)
    assert finishing(turn)


# --- Host finalization -------------------------------------------------------


def run_model_turn(
    turn: str, *, during: Any = None, error: Exception | None = None, **kwargs: Any
) -> MagicMock:
    """Run one provider turn; return the mock that stands for the finalizers."""

    def invoke(*_args: Any, **_kwargs: Any) -> InvokeResult:
        if during is not None:
            during()
        if error is not None:
            raise error
        return InvokeResult(content="done")

    provider = MagicMock()
    provider.invoke.side_effect = invoke
    finalizers = MagicMock(
        side_effect=lambda **_kwargs: InvokeResult(content=str(finishing(turn)))
    )
    with (
        patch("sase.llm_provider._invoke.get_provider", return_value=provider),
        patch(
            "sase.llm_provider._invoke.preprocess_prompt",
            return_value=_PreprocessResult(prompt="preprocessed"),
        ),
        patch("sase.llm_provider._invoke.postprocess_success"),
        patch("sase.finalizers.run_finalizers", finalizers),
    ):
        try:
            answer = invoke_agent(
                "prompt",
                agent_type="test",
                artifacts_dir=turn,
                provider_name="fakey",
                suppress_output=True,
                **kwargs,
            )
        except LLMInvocationError:
            assert error is not None
        else:
            finalizers.answer = answer.content
    return finalizers


def test_the_finalizers_run_only_once_the_finish_is_recorded(
    own_turn: tuple[str, str],
) -> None:
    _task, turn = own_turn
    assert run_model_turn(turn).answer == "True"
    # The next step of the same turn may be stopped again.
    seen: list[bool] = []
    run_model_turn(turn, during=lambda: seen.append(finishing(turn)))
    assert seen == [False]


@pytest.mark.parametrize("deferred", [False, True])
def test_a_stopped_turn_starts_no_finalizer(
    world: CancelWorld, own_turn: tuple[str, str], deferred: bool
) -> None:
    task, turn = own_turn
    world.cancel(task)
    options: dict[str, Any] = (
        {"defer_finalizers": True, "evidence_token": "token"} if deferred else {}
    )
    with pytest.raises(TurnStoppedError):
        run_model_turn(turn, during=lambda: tell_to_stop(turn, task), **options)
    assert not finishing(turn)
    assert read_json(turn, "agent_meta.json")["lifecycle_phase"] == "provider_running"


@pytest.mark.parametrize("stopped", [False, True])
def test_a_provider_that_died_of_the_stop_leaves_its_handoff_alone(
    world: CancelWorld,
    own_turn: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stopped: bool,
) -> None:
    task, turn = own_turn
    world.cancel(task)
    monkeypatch.setenv("SASE_AGENT", "1")
    write_staged_handoff(
        build_plan_staged_record(
            plan_file=str(tmp_path / "archive.md"),
            original_file=str(tmp_path / "scratch.md"),
            dirty_obligations_at_stage=[],
            staged_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            created_at="2026-12-23T12:00:00Z",
        ),
        artifacts_dir=turn,
    )
    finalizers = run_model_turn(
        turn,
        during=(lambda: tell_to_stop(turn, task)) if stopped else None,
        error=subprocess.CalledProcessError(143, "provider"),
    )
    assert finalizers.called is not stopped
    assert finishing(turn) is not stopped


def test_a_deferred_finish_asks_again_after_the_cleanup_steps(
    world: CancelWorld, own_turn: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    task, turn = own_turn
    world.cancel(task)
    tell_to_stop(turn, task)
    run = MagicMock()
    monkeypatch.setattr("sase.finalizers.controller.run_finalizers", run)
    review: Any = SimpleNamespace(staged_id="staged")
    with pytest.raises(TurnStoppedError):
        settle_workflow_review(review, artifacts_dir=turn)
    run.assert_not_called()


# --- How a stopped runner ends -----------------------------------------------


@pytest.mark.parametrize("canceled", [True, False])
@pytest.mark.parametrize("when", ["at work", "waiting to retry"])
def test_a_killed_runner_says_whether_the_cancel_stopped_it(
    world: CancelWorld, tmp_path: Path, when: str, canceled: bool
) -> None:
    task = world.task()
    turn = world.turn()

    def die(*_args: Any) -> None:
        if canceled:
            tell_to_stop(turn, task)
        else:
            write_user_kill_intent(turn, pid=os.getpid(), source="ace")
        mark_killed()

    def work(*_args: Any, **_kwargs: Any) -> None:
        if when == "at work":
            die()
        raise RuntimeError("rate limit exceeded")

    patches = base_patches(turn)
    patches[f"{EXEC}.get_retry_config"] = MagicMock(
        return_value=make_retry_config(max_retries=3)
    )
    patches["sase.macro.workflow_runner.execute_workflow"] = MagicMock(side_effect=work)
    patches[f"{RETRY}.time"] = SimpleNamespace(time=time.time, sleep=die)
    for module in (RUNNER, ADMISSION, EXEC, RETRY):
        patches[f"{module}.was_killed"] = was_killed
    run_main(patches, tmp_path)

    done = read_json(turn, "done.json")
    assert done["outcome"] == ("stopped" if canceled else "killed")
    assert done["kill_source"] == "user"
    assert (f"bead {task} was canceled" in done.get("stop_reason", "")) is canceled
    assert "error" not in done


# --- Hijacks -----------------------------------------------------------------


def reserve_for_hijack(worker: Worker) -> None:
    """Do what a hijack does first, with the key it really uses."""
    subject, _decision = resolve_and_decide(
        read_json(worker.turn, "agent_meta.json")["name"]
    )
    assert subject.target is not None
    key = compute_target_key(subject, subject.target)
    assert ledger.claim_target_slot(key, "hijack-1") == "hijack-1"


@pytest.mark.parametrize("meanwhile", [False, True])
def test_a_person_who_is_taking_the_turn_over_comes_first(
    make_worker: MakeWorker, monkeypatch: pytest.MonkeyPatch, meanwhile: bool
) -> None:
    worker = make_worker()
    target = worker.target
    real = runners.prepare_save

    def reserve(found: TurnTarget) -> Any:
        prepared = real(found)
        reserve_for_hijack(worker)
        return prepared

    if meanwhile:
        monkeypatch.setattr(runners, "prepare_save", reserve)
    else:
        reserve_for_hijack(worker)

    result = stop_runner(target)

    assert (result.outcome, result.reason) == ("running", "a person is taking it over")
    assert process_is_running(worker.pid) and not has_user_kill_intent(worker.turn)
    assert worker.claim is not None and not worker.claim.pinned


def test_a_reservation_that_was_left_behind_does_not_block_the_stop(
    make_worker: MakeWorker,
) -> None:
    worker = make_worker()
    reserve_for_hijack(worker)
    [slot] = (ledger._hijack_ledger_root() / "target_index").glob("*.json")
    os.utime(slot, (0, 0))
    assert stop_runner(worker.target).outcome == "stopped"


@pytest.mark.parametrize("take_over", ["now", "at the next boundary"])
def test_a_turn_that_was_told_to_stop_cannot_be_taken_over(
    make_worker: MakeWorker, monkeypatch: pytest.MonkeyPatch, take_over: str
) -> None:
    worker = make_worker()
    update_meta(worker.turn, runner_capabilities=["hijack"], name="worker")
    name = "worker"
    answers = []
    real = runners._await_exit

    def hijack_first(*args: Any) -> None:
        with patch("sase.agent.bead_stop.runners.surviving_processes"):
            if take_over == "now":
                answer: Any = stop_agent_for_hijack(name)
                answers.append((answer.status, answer.reason))
            else:
                latched = request_latch(name)
                answers.append((latched["verdict"], latched["code"]))
        real(*args)

    monkeypatch.setattr(runners, "_await_exit", hijack_first)
    # The process is told, but takes its time.
    monkeypatch.setattr(
        user_kill,
        "request_user_kill",
        lambda pid, **kwargs: _told(pid, **kwargs),
    )
    result = stop_runner(worker.target)
    assert answers == [("refused", "bead_canceled")]
    assert result.outcome == "stopped"
    assert not list(ledger.list_active_records())


def _told(pid: int, **kwargs: Any) -> user_kill.AgentTerminationResult:
    """Record the stop, but let the process live a little longer."""
    from sase.agent._user_kill_intent import record_user_kill_result

    marker = write_user_kill_intent(
        kwargs["artifacts_dir"],
        pid=pid,
        source=kwargs["source"],
        reason=kwargs["reason"],
        bead_cancel=kwargs["bead_cancel"],
    )
    result = user_kill.AgentTerminationResult(True, "killed", pid, pid)
    record_user_kill_result(marker, result)
    return result
