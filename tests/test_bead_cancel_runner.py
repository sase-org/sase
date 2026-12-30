"""A runner whose bead was canceled ends as stopped, not as failed."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent.bead_cancel import BeadCanceledError
from sase.agent.launch_bead import SASE_LAUNCH_BEAD_ID_ENV
from sase.agent.staged_handoff import (
    build_plan_staged_record,
    read_adoption_receipt,
    read_staged_handoff,
    write_staged_handoff,
    write_staged_handoff_response,
)
from sase.axe import _run_agent_runner_shutdown_finalize as shutdown
from sase.axe.run_agent_exec import LoopState
from sase.axe.run_agent_exec_staged import (
    STAGED_HANDOFF_ADOPTERS,
    StagedInlineContinuation,
    dispatch_completed_staged_handoff,
)
from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff
from tests._axe_run_agent_exec_helpers import make_exec_ctx
from tests._axe_run_agent_runner_retry_helpers import (
    ADMISSION,
    AGENT_INFO,
    BOOTSTRAP,
    EXEC,
    LAUNCH,
    RETRY,
    RUNNER,
    WorkflowResult,
    base_patches,
    exec_result,
    make_retry_config,
    run_main,
)
from tests._bead_cancel_helpers import (
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._run_agent_runner_lifecycle_helpers import (
    make_context,
    make_deps,
    make_state,
)


@pytest.fixture
def notify(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    sent = MagicMock()
    monkeypatch.setattr("sase.axe.run_agent_runner.send_completion_notification", sent)
    return sent


def _assert_stopped(artifacts: str, bead_id: str) -> dict[str, Any]:
    done = read_json(artifacts, "done.json")
    assert done["outcome"] == "stopped"
    assert f"bead {bead_id} was canceled" in done["stop_reason"]
    assert "error" not in done and "traceback" not in done
    assert "failure_facts" not in done
    return done


# --- Released waits and the runner queue --------------------------------------------


def _run_waiter(
    tmp_path: Path,
    artifacts: str,
    bead_id: str,
    *,
    during_wait: Callable[[], object] = lambda: None,
    in_queue: Callable[[], object] = lambda: None,
) -> tuple[MagicMock, MagicMock]:
    """Run one waiting agent; return its queue and execution-loop mocks."""

    def queue_for_slot(*_args: Any, claim: Any, **_kwargs: Any) -> str:
        in_queue()
        return str(claim())

    def wait(*_args: Any, **_kwargs: Any) -> bool:
        during_wait()
        return False

    queue = MagicMock(side_effect=queue_for_slot)
    loop = MagicMock(return_value=exec_result(artifacts))
    patches = base_patches(artifacts)
    patches[f"{BOOTSTRAP}.extract_directives_and_write_meta"] = MagicMock(
        return_value=AGENT_INFO._replace(wait_beads=["proj-other"])
    )
    patches[f"{ADMISSION}.wait_for_dependencies"] = MagicMock(side_effect=wait)
    patches[f"{ADMISSION}.wait_for_runner_slot"] = queue
    patches[f"{LAUNCH}.run_execution_loop"] = loop
    run_main(patches, tmp_path, env={SASE_LAUNCH_BEAD_ID_ENV: bead_id})
    return queue, loop


def test_canceling_an_epic_wakes_none_of_its_waiting_agents(
    world: CancelWorld, tmp_path: Path
) -> None:
    epic, *phases = world.epic()
    canceled = False

    def cancel_once() -> None:
        # The close is also what releases the later phases' waits.
        nonlocal canceled
        if not canceled:
            world.cancel(epic)
            canceled = True

    for bead_id in (*phases, epic):
        artifacts = world.turn()
        queue, loop = _run_waiter(tmp_path, artifacts, bead_id, during_wait=cancel_once)
        loop.assert_not_called()
        queue.assert_not_called()
        _assert_stopped(artifacts, bead_id)


def test_a_cancel_in_the_runner_queue_stops_the_start(
    world: CancelWorld, tmp_path: Path
) -> None:
    task = world.task()
    artifacts = world.turn()

    queue, loop = _run_waiter(
        tmp_path, artifacts, task, in_queue=lambda: world.cancel(task)
    )

    queue.assert_called_once()
    loop.assert_not_called()
    _assert_stopped(artifacts, task)


def test_a_waiter_on_another_bead_still_starts(
    world: CancelWorld, tmp_path: Path
) -> None:
    waited_for, own = world.task(), world.task()
    _queue, loop = _run_waiter(
        tmp_path, world.turn(), own, during_wait=lambda: world.cancel(waited_for)
    )
    loop.assert_called_once()


# --- Retries ---------------------------------------------------------------------------


@pytest.mark.parametrize("when", ["before the wait", "during the wait", "fallback"])
def test_a_provider_error_is_not_retried(
    when: str, world: CancelWorld, tmp_path: Path, notify: MagicMock
) -> None:
    task = world.task()
    artifacts = world.turn()
    patches = base_patches(artifacts)
    sleep = MagicMock()

    def turn(*_args: Any, **_kwargs: Any) -> WorkflowResult:
        if when != "during the wait":
            world.cancel(task)
        raise RuntimeError("rate limit exceeded")

    if when == "during the wait":
        sleep.side_effect = lambda _seconds: world.cancel(task)
    execute = MagicMock(side_effect=turn)
    patches[f"{EXEC}.get_retry_config"] = MagicMock(
        return_value=make_retry_config(
            max_retries=0 if when == "fallback" else 3,
            fallback_model="claude/sonnet" if when == "fallback" else None,
        )
    )
    patches["sase.macro.workflow_runner.execute_workflow"] = execute
    # Replace the module's clock, not ``time.sleep`` itself: another thread in this
    # test process may sleep at any moment, and that is not a retry wait.
    patches[f"{RETRY}.time"] = SimpleNamespace(time=time.time, sleep=sleep)
    patches[f"{RUNNER}.all_steps_hidden"] = MagicMock(return_value=False)

    run_main(patches, tmp_path, env={SASE_LAUNCH_BEAD_ID_ENV: task})

    execute.assert_called_once()
    assert sleep.called is (when == "during the wait")
    _assert_stopped(artifacts, task)
    assert not (Path(artifacts) / "error_report.md").exists()


def test_a_refused_retry_process_is_not_replaced_by_an_in_process_one(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe.run_agent_exec_retry import RetryTracker
    from sase.axe.run_agent_retry_spawn import spawn_retry_agent
    from tests._axe_run_agent_exec_retry_helpers import (
        config_with_nudge,
        make_ctx,
        make_state as make_loop_state,
    )

    refusal = BeadCanceledError(MagicMock(reason="canceled"))
    monkeypatch.setattr(
        "sase.agent.detached_child.spawn_detached_child",
        MagicMock(side_effect=refusal),
    )
    with pytest.raises(BeadCanceledError):
        spawn_retry_agent(
            ctx=make_ctx(tmp_path),
            state=make_loop_state(),
            tracker=RetryTracker(retry_cfg=config_with_nudge()),
            error_snippet="boom",
            continuation_prompt=None,
        )


# --- Staged handoffs ---------------------------------------------------------------------


@pytest.fixture
def staged(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    """A turn that ended with a staged plan, and the adopter that would take it."""
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_dispatch.finalizer_settlement_refusal",
        lambda *_args, **_kwargs: None,
    )
    task = world.task()
    artifacts = world.turn(task, workspace_dir=str(tmp_path))
    ctx = make_exec_ctx(tmp_path, is_home_mode=False)
    ctx.artifacts_dir = artifacts
    record = build_plan_staged_record(
        plan_file=str(tmp_path / "plan.md"),
        original_file=str(tmp_path / "scratch.md"),
        dirty_obligations_at_stage=[],
        created_at="2026-10-28T12:00:00Z",
    )
    write_staged_handoff(record, artifacts_dir=artifacts)
    write_staged_handoff_response(
        str(record["staged_id"]), "planner response", artifacts_dir=artifacts
    )
    adopter = MagicMock(return_value=None)
    monkeypatch.setitem(STAGED_HANDOFF_ADOPTERS, "plan", adopter)
    state = LoopState(
        current_prompt="planner prompt",
        current_role_suffix="",
        current_artifacts_dir=artifacts,
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="planner prompt",
    )
    return SimpleNamespace(
        task=task,
        artifacts=artifacts,
        adopter=adopter,
        dispatch=lambda: dispatch_completed_staged_handoff(
            artifacts, StagedInlineContinuation(ctx=ctx, state=state)
        ),
    )


def test_a_staged_handoff_is_dropped_and_asks_for_nothing(
    world: CancelWorld, staged: SimpleNamespace
) -> None:
    world.cancel(staged.task)

    with pytest.raises(BeadCanceledError):
        staged.dispatch()

    staged.adopter.assert_not_called()
    assert read_staged_handoff(staged.artifacts) is None
    assert read_adoption_receipt(staged.artifacts) is None


def test_a_cancel_while_the_handoff_is_adopted_drops_it_too(
    world: CancelWorld, staged: SimpleNamespace
) -> None:
    from sase.agent.bead_cancel import refuse_canceled_start

    def adopt(*_args: object) -> None:
        world.cancel(staged.task)
        refuse_canceled_start(staged.artifacts)

    staged.adopter.side_effect = adopt

    with pytest.raises(BeadCanceledError):
        staged.dispatch()

    assert read_staged_handoff(staged.artifacts) is None
    assert read_adoption_receipt(staged.artifacts) is None


def test_an_adopted_successor_is_not_replayed(
    world: CancelWorld, staged: SimpleNamespace
) -> None:
    from sase.axe.run_agent_exec_staged_dispatch_replay import already_adopted_dispatch

    world.cancel(staged.task)
    successor = {"successor": {"artifacts_dir": "/tmp/next", "launch_identity": "x"}}
    world.monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_dispatch_replay.read_staged_successor",
        lambda *_args, **_kwargs: {**successor, "delivery_state": "created"},
    )
    receipt = {"refs": {"loop_outcome": None, "successor_artifacts_dir": "/tmp/next"}}

    with pytest.raises(BeadCanceledError):
        already_adopted_dispatch(
            receipt,
            {"kind": "plan", "staged_id": "s"},
            artifacts_dir=staged.artifacts,
            continuation=MagicMock(),
        )


def test_recovery_refuses_a_stage_and_leaves_it_alone(
    world: CancelWorld, staged: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.cancel(staged.task)
    monkeypatch.setattr(
        "sase.agent.staged_handoff.decide_recovery",
        lambda _request: {"action": "adopt", "already_adopted": False, "reason": ""},
    )

    for mode in ("automatic", "explicit"):
        result = recover_staged_handoff(staged.artifacts, mode=mode)
        assert (result.adopted, result.action) == (False, "refuse")
        assert staged.task in str(result.reason)

    assert read_staged_handoff(staged.artifacts) is not None
    assert read_adoption_receipt(staged.artifacts) is None


def test_a_staged_monitor_that_never_ran_ends_as_stopped(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.monitor.start_runtime import teardown_failed_member

    for canceled, state in ((True, "stopped"), (False, "failed")):
        member = world.turn(monitor_id=f"mon-{state}")
        monkeypatch.setattr(
            "sase.monitor._proc_adapter_helpers.require_member", lambda *_args: None
        )
        teardown_failed_member(member, "why", canceled=canceled)
        done = read_json(member, "done.json")
        assert done["monitor_state"] == state
        assert ("error" in done) is not canceled


# --- What shutdown does with the workspace ---------------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ("stopped", "bead canceled with unsaved work"),
        # A strand recovery that nobody needed any more.
        ("completed", "recovery no longer needed, with unsaved work"),
    ],
)
@pytest.mark.parametrize("disposition", ["retain", "release"])
def test_unsaved_work_keeps_its_workspace_and_a_clean_one_is_released(
    disposition: str,
    outcome: str,
    reason: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "done.json").write_text(json.dumps({"outcome": outcome}), "utf-8")
    owners: list[Any] = []

    def settle(owner: Any) -> SimpleNamespace:
        owners.append(owner)
        return SimpleNamespace(
            disposition=disposition, claim_changed=disposition == "retain"
        )

    monkeypatch.setattr(
        "sase.turns.workspace_retention.settle_stranded_workspace", settle
    )
    monkeypatch.setattr(
        "sase.turns.workspace_retention.discover_workspace_retention_repos",
        lambda *_args: ((), ()),
    )
    release, hold = MagicMock(), MagicMock()
    monkeypatch.setattr("sase.running_field.release_workspace", release)
    monkeypatch.setattr("sase.running_field.hold_workspace_claim", hold)
    deps = make_deps()

    shutdown.finalize_runner_shutdown(
        context=make_context(tmp_path),
        state=make_state(
            success=True,
            exec_outcome=outcome,
            error_summary=None,
            suppress_completion_notification=True,
            current_artifacts_dir=str(tmp_path),
            keep_unsaved_work=True,
        ),
        deps=deps,
    )

    [owner] = owners
    assert owner.workspace_num == 17
    assert owner.terminal_reason == reason
    # The shared retention policy already applied the effect it chose.
    release.assert_not_called()
    hold.assert_not_called()
    assert read_json(tmp_path, "done.json") == {"outcome": outcome}
    deps.write_error_report.assert_not_called()  # type: ignore[attr-defined]


def test_a_run_that_only_waited_releases_its_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = MagicMock()
    monkeypatch.setattr("sase.running_field.release_workspace", release)
    monkeypatch.setattr(
        "sase.workspace_provider.occupant.clear_occupant_record", MagicMock()
    )
    deps = make_deps(all_steps_hidden=MagicMock(return_value=False))

    shutdown.finalize_runner_shutdown(
        context=make_context(tmp_path),
        state=make_state(
            success=True,
            exec_outcome="stopped",
            error_summary=None,
            suppress_completion_notification=True,
        ),
        deps=deps,
    )

    release.assert_called_once()
    deps.send_completion_notification.assert_not_called()  # type: ignore[attr-defined]


def test_a_stopped_run_sends_no_completion_notification() -> None:
    from sase.axe.run_agent_runner_finalize import (
        _COMPLETION_NOTIFICATION_SUPPRESSED_OUTCOMES,
        classify_exec_success,
    )

    assert "stopped" in _COMPLETION_NOTIFICATION_SUPPRESSED_OUTCOMES
    assert classify_exec_success(success=False, outcome="stopped")
    assert not classify_exec_success(success=False, outcome="failed")
