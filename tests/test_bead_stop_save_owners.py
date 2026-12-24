"""Whoever owns a workspace claim leaves it alone while a stop saves its work.

The runner's signal handler, its shutdown, the VCS release step and the
settlement of gates and monitors all give a workspace back by themselves.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sase.agent.bead_stop import (
    find_targets,
    finish_save,
    inspect_bead_agents,
    prepare_save,
    undo_save,
)
from sase.agent.bead_stop.targets import TurnTarget
from sase.axe.run_agent_helpers_artifacts import update_meta_fields
from sase.axe.run_agent_runner_lifecycle import finalize_runner_shutdown
from sase.axe.run_agent_runner_signals import release_workspace_claim
from sase.core.process_identity import process_identity_token
from sase.gate_turn.cancel import cancel_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.monitor._settlement_retention import release_monitor_claim
from sase.notification_gates.service import create_gate
from sase.running_field import WorkspaceClaim
from sase.turns.stop_hold import claim_owner, current_claim, read_stop_hold
from sase.workspace_provider.vcs_release import (
    SKIP_WORK_BEING_SAVED,
    release_vcs_workspace,
)
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_stop_helpers import (
    LiveProcess,
    finish,
    live_process,  # noqa: F401 (registers the process fixture)
    monitor_turn,
    update_meta,
)
from tests._bead_stop_save_helpers import (
    WORKSPACE,
    MakeWorker,
    Worker,
    claims,
    kill,
    make_repo,
    project_file,
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
    write_baseline,
)
from tests._run_agent_runner_lifecycle_helpers import (
    make_context,
    make_deps,
    make_state,
)
from tests.gate_turn._settlement_followup_helpers import (
    gate_spec,
    make_gate_turn_member,
)


def owner_left(worker: Worker) -> str | None:
    assert worker.claim is not None
    owner = claim_owner(project_file(), worker.claim)
    assert owner is not None
    hold = read_stop_hold(owner)
    return None if hold is None else hold.owner_left


# --- The runner --------------------------------------------------------------


@pytest.fixture(name="runner")
def this_process_as_runner(
    make_worker: MakeWorker, monkeypatch: pytest.MonkeyPatch
) -> Worker:
    """Return a worker whose runner is the test process."""
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    monkeypatch.delenv("SASE_AGENT_AUTO_DISMISS", raising=False)
    pid = os.getpid()
    worker = make_worker(
        running={"pid": pid, "process_identity": process_identity_token(pid)}
    )
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    return worker


def get_signal(worker: Worker) -> None:
    release_workspace_claim(
        project_file(),
        WORKSPACE,
        workflow_name="ace(run)",
        cl_name=PROJECT,
        is_home_mode=False,
        workspace_dir=str(worker.checkout),
        artifacts_dir=worker.turn,
    )


def shut_down(worker: Worker, *, killed: bool, outcome: str = "") -> None:
    turn = Path(worker.turn)
    (turn / "output.log").touch()
    finalize_runner_shutdown(
        context=replace(
            make_context(turn, workflow_name="ace(run)"),
            project_file=project_file(),
            cl_name=PROJECT,
            artifacts_timestamp=turn.name,
        ),
        state=make_state(
            success=outcome == "completed",
            exec_outcome=outcome,
            workspace_num=WORKSPACE,
            workspace_dir=str(worker.checkout),
            current_artifacts_dir=worker.turn,
        ),
        deps=make_deps(
            was_killed=MagicMock(return_value=killed),
            all_steps_hidden=MagicMock(return_value=False),
        ),
    )


def release_for_vcs(worker: Worker) -> str | None:
    result = release_vcs_workspace(
        project_file=project_file(),
        workspace_num=WORKSPACE,
        workspace_dir=str(worker.checkout),
        workflow_name="ace(run)",
        cl_name=PROJECT,
        caller_tag="gh-release",
        runner_pid=worker.pid,
        artifacts_dir=worker.turn,
    )
    assert result.released == result.occupant_cleared
    return result.skip_reason


def test_without_a_stop_the_runner_frees_its_workspace(runner: Worker) -> None:
    get_signal(runner)
    assert runner.claim is None and not runner.occupant.exists()


def test_a_signalled_runner_leaves_its_workspace_to_the_stop(runner: Worker) -> None:
    prepare_save(runner.target)
    held = runner.claim
    get_signal(runner)
    shut_down(runner, killed=True)
    assert runner.claim == held and runner.occupant.exists()
    assert owner_left(runner) == "release"


def test_the_vcs_release_step_leaves_the_workspace_to_the_stop(
    runner: Worker,
) -> None:
    prepare_save(runner.target)
    held = runner.claim
    assert release_for_vcs(runner) == SKIP_WORK_BEING_SAVED
    assert runner.claim == held and runner.occupant.exists()


def test_a_runner_that_finished_first_is_not_undone_but_finished(
    runner: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody else would give the workspace back any more."""
    identity = runner.identity
    prepare_save(runner.target)
    shut_down(runner, killed=False, outcome="completed")
    assert owner_left(runner) == "release"
    assert not undo_save(identity).ok
    finish(runner.turn)
    dead_runner(monkeypatch)
    assert inspect_bead_agents(PROJECT, [runner.bead_id]).remaining
    done = finish_save(identity)
    assert done.ok and done.saved
    assert runner.claim is None


def test_a_workspace_that_the_runner_keeps_for_a_person_stays(
    runner: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A visible failure holds its workspace until somebody dismisses it."""
    identity = runner.identity
    prepare_save(runner.target)
    shut_down(runner, killed=False, outcome="failed")
    assert owner_left(runner) == "keep"
    assert undo_save(identity).ok
    assert runner.claim is not None and runner.claim.pinned
    assert owner_left(runner) is None


def test_a_kept_workspace_also_survives_the_finish(
    runner: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = runner.identity
    prepare_save(runner.target)
    shut_down(runner, killed=False, outcome="failed")
    finish(runner.turn, "failed")
    dead_runner(monkeypatch)
    done = finish_save(identity)
    assert done.saved and done.retained_workspace == WORKSPACE
    assert runner.claim is not None and runner.claim.pinned


def test_after_an_undo_the_runner_frees_its_workspace_itself(runner: Worker) -> None:
    prepare_save(runner.target)
    assert undo_save(runner.identity).ok
    shut_down(runner, killed=False, outcome="completed")
    assert runner.claim is None


def dead_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the test process pass for a runner that exited."""
    monkeypatch.setattr("sase.agent.names.is_process_alive", lambda *_args: False)
    monkeypatch.setattr(
        "sase.agent.user_kill.surviving_agent_processes", lambda *_args, **_kw: ()
    )


_RUNNER = """
import sys, time
from sase.axe.run_agent_runner_signals import install_workspace_release_sigterm_handler
from sase.axe.runner_signals import was_killed
project_file, num, checkout, patch = sys.argv[1:]
print("ready", flush=True)
turn = sys.stdin.readline().strip()
install_workspace_release_sigterm_handler(
    project_file=project_file, workspace_num=int(num), workflow_name="ace(run)",
    cl_name=patch, is_home_mode=False, workspace_dir=checkout,
    artifacts_dir_getter=lambda: turn,
)
print("installed", flush=True)
while not was_killed():
    time.sleep(0.01)
"""


@pytest.fixture(name="real_runner")
def runner_process(
    world: CancelWorld, make_worker: MakeWorker, tmp_path: Path
) -> Iterator[Worker]:
    """Return a worker whose process has the runner's real signal handler."""
    env = {k: v for k, v in os.environ.items() if k != "SASE_ARTIFACTS_DIR"}
    checkout = tmp_path / "workspaces" / f"{PROJECT}_{WORKSPACE}"
    args = [project_file(), str(WORKSPACE), str(checkout), PROJECT]
    child = subprocess.Popen(
        [sys.executable, "-c", _RUNNER, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert child.stdin is not None and child.stdout is not None
    try:
        assert child.stdout.readline() == "ready\n"
        worker = make_worker(
            running={
                "pid": child.pid,
                "process_identity": process_identity_token(child.pid),
            }
        )
        child.stdin.write(f"{worker.turn}\n")
        child.stdin.flush()
        assert child.stdout.readline() == "installed\n"
        worker.die = lambda: _terminate(child)  # type: ignore[method-assign]
        yield worker
    finally:
        child.kill()
        child.communicate()


def _terminate(child: subprocess.Popen[str]) -> None:
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=30) == 0


@pytest.mark.parametrize("held", [False, True])
def test_a_real_runner_frees_a_workspace_only_without_a_stop(
    real_runner: Worker, held: bool
) -> None:
    (real_runner.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    identity = real_runner.identity
    if held:
        assert prepare_save(real_runner.target).ok
    real_runner.die()
    assert (real_runner.claim is not None) == held
    assert real_runner.occupant.exists() == held
    if held:
        assert finish_save(identity).saved
        assert real_runner.claim is None and not real_runner.occupant.exists()


# --- Gates and monitors ------------------------------------------------------


def only_target(bead_id: str) -> TurnTarget:
    [target] = find_targets(PROJECT, [bead_id]).targets
    return target


def add_claim(turn: str, workflow: str, pid: int, patch: str) -> WorkspaceClaim:
    row = WorkspaceClaim(WORKSPACE, workflow, patch, pid, Path(turn).name)
    Path(project_file()).write_text(f"RUNNING:\n{row.to_line()}\n", encoding="utf-8")
    return row


@pytest.mark.parametrize("saved_first", [False, True])
def test_a_canceled_gate_leaves_its_workspace_to_the_stop(
    world: CancelWorld, process: LiveProcess, tmp_path: Path, saved_first: bool
) -> None:
    creator = process()
    kill(creator["pid"])
    checkout = make_repo(tmp_path / "workspaces" / "proj_7")
    (checkout / "tracked.txt").write_text("carried\n", encoding="utf-8")
    task = world.task()
    creator_turn = world.turn(task, **creator)
    finish(creator_turn, "gate")
    turn = {"pending_status": "GATE", "settled_status": "GATED"}
    gate = create_gate(gate_spec("gate-1", turn=turn))
    member = make_gate_turn_member(
        "gate-1", gate.bundle_path, turn=turn, workspace_num=WORKSPACE
    )
    update_meta_fields(
        member,
        {
            "launch_bead_id": task,
            "workspace_dir": str(checkout),
            "cl_name": PROJECT,
            "gate_creator_claim_pid": creator["pid"],
            "gate_creator_claim_workflow": "ace(run)",
            "gate_creator_claim_cl_name": PROJECT,
            "gate_creator_claim_artifacts_timestamp": Path(creator_turn).name,
            "parent_timestamp": Path(creator_turn).name,
        },
    )
    write_baseline(member, checkout)
    row = add_claim(member, "ace-gate", creator["pid"], PROJECT)
    world.cancel(task)
    [target] = [
        target
        for target in find_targets(PROJECT, [task]).targets
        if target.turn.identity.gate_id
    ]
    identity = target.turn.identity
    if saved_first:
        assert prepare_save(target).saved
        assert finish_save(identity).reason == "it has not ended yet"
    record = read_gate_turn_marker(PROJECT, member)
    assert record is not None

    stopped = cancel_gate_turn(record, reason=f"bead {task} was canceled")

    assert stopped.gate_state == "stopped"
    [left] = claims()
    if not saved_first:
        # Settlement alone keeps the dirty workspace for a person.
        assert left.pinned
        return
    assert left == replace(row, pinned=True, suffix_fields=left.suffix_fields)
    assert finish_save(identity).ok
    assert claims() == []


@pytest.mark.parametrize("saved_first", [False, True])
def test_a_stopped_monitor_leaves_its_workspace_to_the_stop(
    world: CancelWorld, process: LiveProcess, tmp_path: Path, saved_first: bool
) -> None:
    supervisor = process()
    checkout = make_repo(tmp_path / "workspaces" / "proj_7")
    task = world.task()
    turn = monitor_turn(
        world,
        task,
        "running",
        **supervisor,
        workspace_num=WORKSPACE,
        workspace_dir=str(checkout),
        cl_name=PROJECT,
    )
    write_baseline(turn, checkout)
    row = add_claim(turn, "ace-monitor", supervisor["pid"], PROJECT)
    world.cancel(task)
    target = only_target(task)
    identity = target.turn.identity
    if saved_first:
        assert prepare_save(target).ok
    kill(supervisor["pid"])
    update_meta(turn, monitor_state="stopped", monitor_settled=True)

    error = release_monitor_claim(
        read_json(turn, "agent_meta.json"), project_name=PROJECT, artifacts_dir=turn
    )

    assert error is None
    if not saved_first:
        assert claims() == []
        return
    owner = claim_owner(project_file(), row)
    assert owner is not None
    # Its own pending record neither replaced nor removed the stop's.
    assert current_claim(owner) is not None and read_stop_hold(owner) is not None
    (checkout / "tracked.txt").write_text("late\n", encoding="utf-8")
    assert finish_save(identity).saved
    assert claims() == []


def test_a_monitor_command_that_may_still_run_keeps_the_workspace(
    world: CancelWorld, process: LiveProcess, tmp_path: Path
) -> None:
    supervisor = process()
    checkout = make_repo(tmp_path / "workspaces" / "proj_7")
    task = world.task()
    turn = monitor_turn(
        world,
        task,
        "running",
        **supervisor,
        workspace_num=WORKSPACE,
        workspace_dir=str(checkout),
    )
    write_baseline(turn, checkout)
    add_claim(turn, "ace-monitor", supervisor["pid"], PROJECT)
    world.cancel(task)
    target = only_target(task)
    prepare_save(target)
    kill(supervisor["pid"])
    update_meta(
        turn,
        monitor_state="stopped",
        monitor_settled=True,
        monitor_interrupt={"error": "its command did not stop"},
    )
    result = finish_save(target.turn.identity)
    assert (result.ok, result.reason) == (False, "its command did not stop")
    assert len(claims()) == 1


def test_the_pending_record_stays_readable_for_older_code(runner: Worker) -> None:
    prepare_save(runner.target)
    pending = json.loads(
        (
            Path(runner.turn) / "diagnostics" / "pending_workspace_retention.json"
        ).read_text(encoding="utf-8")
    )
    assert pending["kind"] == "pending_workspace_retention"
    assert pending["workspace_num"] == WORKSPACE and pending["pid"] == os.getpid()
