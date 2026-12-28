"""Start an agent that a restart cut off again, in its place and only once.

:func:`bring_back` launches one agent whose decision is to start.
:func:`settle_launches` finds out what became of the launches that an earlier
process left unfinished. Both can be interrupted anywhere, and any number of
processes can call them. The restart record says which launch counts, and
:mod:`sase.reboot.launch` makes sure that no other one can start work.

A waiter boots in the same directory, under the
same name and with the same claim, and goes on with its wait. A launch never
clears a stop that somebody asked for. If a launch fails, the reason stays in
its record, and the turn itself is left as it was. Paused work has its own
successor transaction. Never consult a waiter launch file for that transaction.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from sase.agent.runner_relaunch import (
    RunnerRelaunch,
    RunnerRelaunchError,
    prepare_runner_relaunch,
)
from sase.agent.runner_start_read import RunnerStart, read_runner_start
from sase.env_contracts import SASE_AGENT_RETURN_ID_ENV
from sase.reboot.facts import judge_turns, read_claims
from sase.reboot.launch import (
    Launch,
    LaunchBusy,
    LaunchError,
    LaunchRecord,
    forget_old_launches,
)
from sase.reboot.records import read_turn_records
from sase.reboot.returns import (
    Fate,
    ReturnResult,
    decide_again,
    defer,
    is_due,
    is_starting,
    leave,
    row_of,
    save_fate,
    save_start,
    standing_of,
)
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore
from sase.running_field import WorkspaceClaim, transfer_workspace_claim

_log = logging.getLogger(__name__)

#: How long a living runner may take until it takes its launch up. It may first
#: have to wait until an update of SASE is done.
_TAKE_UP_SECONDS = 900.0
_POLL_SECONDS = 0.1


def bring_back(
    store: RebootStore, turn_dir: str, *, seconds: float = 30.0
) -> ReturnResult:
    """Launch the agent of *turn_dir*, and wait up to *seconds* until it is back.

    Everything about the agent is read again first. If it must not start any
    more, that decision is saved instead. Raises
    :class:`~sase.reboot.errors.RebootStoreError` if the saved state is of no
    use. Whatever was launched by then can still be settled.
    """
    state = store.read()
    row = row_of(state, turn_dir)
    if state is None or not is_due(row) or row.get("how") != "start":
        return ReturnResult(turn_dir, standing_of(row), "no start is due")

    (judged,) = judge_turns(state, [state.turns[turn_dir]])
    if judged.verdict["verdict"] != "start":
        return leave(store, state, judged)
    turn = judged.turn
    try:
        start, relaunch, claim = _prepare(turn)
    except RunnerRelaunchError as error:
        (judged,) = judge_turns(state, [turn], doubts={turn_dir: "start_saved"})
        return leave(store, state, judged, note=str(error))
    except Exception as error:  # noqa: BLE001 - nothing was launched yet.
        _log.warning("Cannot prepare the return of %s", turn_dir, exc_info=True)
        return defer(store, state, turn_dir, str(error) or type(error).__name__)

    launch = Launch.new()
    try:
        with launch.held():
            launch.reserve(turn_dir)
            if not save_start(store, state, turn_dir, launch.launch_id):
                launch.close("another process launched the agent first")
                return ReturnResult(turn_dir, "starting", "another process does it")
            try:
                _create_process(launch, start, relaunch, claim)
            except Exception as error:  # noqa: BLE001 - settled like a crash.
                _log.warning("Cannot launch %s again", turn_dir, exc_info=True)
                _close(launch, f"its launch failed: {error}")
    except (LaunchError, OSError) as error:
        return defer(store, state, turn_dir, str(error))
    return _await_return(store, state, turn, launch, seconds)


def leave_if_over(store: RebootStore, turn_dir: str) -> ReturnResult | None:
    """Save it if an agent that was to start must not do so any more.

    That is so once somebody stopped it or canceled its bead, or while bringing
    agents back is switched off. Returns ``None`` if it can still start.
    """
    state = store.read()
    if (
        state is None
        or not is_due(row_of(state, turn_dir))
        or row_of(state, turn_dir).get("how") == "continue"
    ):
        return None
    (judged,) = judge_turns(state, [state.turns[turn_dir]])
    if judged.verdict["verdict"] == judged.verdict["how"]:
        return None
    return leave(store, state, judged)


def settle_launches(store: RebootStore) -> list[ReturnResult]:
    """Find out what became of every launch that is not settled, without waiting.

    This includes launches from before the machine went down again. An agent
    whose launch never started anything gets a new decision then. Raises
    :class:`~sase.reboot.errors.RebootStoreError` if the saved state is of no
    use.
    """
    state = store.read()
    if state is None:
        return []
    from sase.reboot.successor import settle_continuations

    results = settle_continuations(store, state)
    agents = {} if state.record is None else state.record["agents"]
    under_way = {key: row for key, row in agents.items() if is_starting(row, "start")}
    for key, row in under_way.items():
        fate = _fate_of(row["launch_id"], state.turns[key])
        results.append(save_fate(store, state, key, row["launch_id"], fate))
    cut_off = {
        key: carried.agent
        for key, carried in state.carried.items()
        if is_starting(carried.agent, "start") and key not in under_way
    }
    for key, row in cut_off.items():
        results.append(_settle_cut_off(store, state, key, row["launch_id"]))
    forget_old_launches(
        {str(row["launch_id"]) for row in (*under_way.values(), *cut_off.values())}
    )
    return results


# --- The launch -------------------------------------------------------------


def _prepare(
    turn: Turn,
) -> tuple[RunnerStart, RunnerRelaunch, WorkspaceClaim | None]:
    """Return the process to create and the claim that it takes over."""
    from sase.config import require_agent_owner_identity

    require_agent_owner_identity()
    read = read_runner_start(turn.artifacts_dir)
    if read.start is None:
        raise RunnerRelaunchError(read.reason)
    relaunch = prepare_runner_relaunch(read.start)
    claim = _claim_of(turn)
    if claim is None and relaunch.prepared.claim_request is not None:
        raise RunnerRelaunchError("it has no claim on its workspace any more")
    return read.start, relaunch, claim


def _create_process(
    launch: Launch,
    start: RunnerStart,
    relaunch: RunnerRelaunch,
    claim: WorkspaceClaim | None,
) -> None:
    """Create the runner and let it go on, once it owns the agent's claim.

    If anything here raises, the runner cannot take its launch up, and is told
    to exit. That is recorded as the end of the launch, not as a stop of the
    agent: it did not run yet, and may still come back.
    """
    from sase.agent._launch_spawn_claim import workspace_claimer
    from sase.agent.launch_spawn import detached_runner
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.core.agent_launch_facade import spawn_prepared_agent_process

    prepared = detached_runner(relaunch.prepared)
    if claim is not None and prepared.claim_request is not None:
        prepared = replace(
            prepared,
            claim_request=replace(
                prepared.claim_request,
                workspace_num=claim.workspace_num,
                workflow_name=claim.workflow,
                cl_name=claim.cl_name or "",
                transfer_from_pid=claim.pid,
            ),
        )
    timer = LaunchTimingRecorder(
        "agent_return",
        {"project_file": start.project_file, "workspace_num": start.workspace_num},
        durable=True,
    )
    take_claim = workspace_claimer(
        prepared,
        timer=timer,
        timestamp=start.timestamp,
        workspace_dir=start.workspace_dir,
        workflow_name=start.workflow_name,
        project_name=start.project_name or Path(start.project_file).parent.name,
        cl_name=start.cl_name,
        agent_name=start.agent_name,
        expected_from=claim,
    )

    def let_go_on(pid: int) -> bool:
        try:
            launch.note_process(pid)
            take_claim(pid)
            launch.grant()
        except BaseException as error:
            # Rust stops the process as soon as this returns.
            _close(launch, f"its launch failed: {error}")
            raise
        return True

    pid = spawn_prepared_agent_process(
        prepared,
        env={**relaunch.env, SASE_AGENT_RETURN_ID_ENV: launch.launch_id},
        claim_callback=let_go_on,
        # What the agent wrote before the restart stays in its log.
        append_output=True,
    )
    timer.finish(outcome="ok", pid=pid)


def _close(launch: Launch, reason: str) -> None:
    """Close *launch*, or leave it without a grant, which comes to the same."""
    try:
        launch.close(reason)
    except (LaunchError, OSError):
        _log.warning("Cannot close launch %s", launch.launch_id, exc_info=True)


def _await_return(
    store: RebootStore, state: RebootState, turn: Turn, launch: Launch, seconds: float
) -> ReturnResult:
    deadline = time.monotonic() + seconds
    while True:
        fate = _fate_of(launch.launch_id, turn)
        if fate.kind != "open" or time.monotonic() >= deadline:
            return save_fate(store, state, turn.turn_dir, launch.launch_id, fate)
        time.sleep(_POLL_SECONDS)


# --- What became of a launch ------------------------------------------------


def _fate_of(launch_id: str, turn: Turn) -> Fate:
    try:
        launch = Launch(launch_id)
        record = launch.read()
        if record.taken_up_at is None:
            if _may_be_taken_up(record):
                return Fate("open")
            return _rule_out(launch, turn)
    except LaunchBusy:
        return Fate("open")
    except (LaunchError, OSError) as error:
        return Fate("unclear", str(error))
    return _fate_of_runner(record, turn)


def _may_be_taken_up(record: LaunchRecord) -> bool:
    return (
        record.closed is None
        and record.granted_at is not None
        and time.time() - record.granted_at < _TAKE_UP_SECONDS
        and record.is_running
    )


def _rule_out(launch: Launch, turn: Turn) -> Fate:
    """Make sure that nothing starts from *launch*, and undo what it changed."""
    with launch.held():
        # The lock was free, so the launcher is done or dead.
        record = launch.read()
        if record.taken_up_at is not None:
            return Fate("open")
        if record.granted_at is None:
            reason = "its launcher died before it was done"
        elif record.is_running:
            reason = "its runner did not begin in time"
        else:
            reason = "its runner ended before it began"
        record = launch.close(reason)
        if not _give_claim_back(turn, record):
            return Fate("open", "its claim cannot be given back yet")
    return Fate("never", record.closed or "")


def _give_claim_back(turn: Turn, record: LaunchRecord) -> bool:
    """Undo the transfer to a runner that never began, if there was one.

    A claim that is not that runner's is left alone. Returns whether the runner
    has none any more.
    """
    claim = _claim_of(turn)
    if claim is None or record.pid is None:
        return True
    moved = replace(claim, pid=record.pid)
    try:
        claims = read_claims(turn.project_file)
        if moved.to_line() not in {found.to_line() for found in claims}:
            return True
    except (OSError, ValueError):
        return False
    return transfer_workspace_claim(
        turn.project_file,
        claim.workspace_num,
        from_pid=moved.pid,
        to_pid=claim.pid,
        new_workflow=claim.workflow,
        new_artifacts_timestamp=claim.artifacts_timestamp,
        cl_name=claim.cl_name,
        caller_tag="restart-return-undo",
        expected_from=moved,
    ).success


def _fate_of_runner(record: LaunchRecord, turn: Turn) -> Fate:
    """Say how a runner fares that took its launch up."""
    from sase.agent.cut_off import stop_was_requested

    # In this order: once it is gone, its files do not change any more.
    is_running = record.is_running
    running = read_turn_records(turn.turn_dir)
    in_turn = (running.pid, running.process_identity) == record.process
    if is_running:
        # Until the turn names the runner, others still take it for dead.
        return Fate("back" if in_turn else "open", in_turn=in_turn)
    if in_turn and (running.ended or stop_was_requested(turn.turn_dir)):
        return Fate("back", in_turn=True)
    return Fate("unclear", "it started again and ended without a result", in_turn)


def _claim_of(turn: Turn) -> WorkspaceClaim | None:
    """Return the claim that the restart found, which nobody else may have."""
    return WorkspaceClaim.from_line(turn.claim or "")


def _settle_cut_off(
    store: RebootStore, state: RebootState, key: str, launch_id: str
) -> ReturnResult:
    """Decide again about an agent that was being launched when the machine went
    down.

    If the launched runner got as far as its turn, the search for cut-off agents
    finds it there and decides.
    """
    fate = _fate_of(launch_id, state.turns[key])
    if fate.in_turn or fate.kind == "open":
        return ReturnResult(key, "starting", fate.note)
    doubts: dict[str, Literal["liveness", "start_saved"]] = {}
    if fate.kind != "never":
        doubts[key] = "liveness"
    (judged,) = judge_turns(state, [state.turns[key]], doubts=doubts)
    return decide_again(store, state, launch_id, judged, note=fate.note)


__all__ = ["bring_back", "leave_if_over", "settle_launches"]
