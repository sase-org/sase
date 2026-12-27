"""Start an agent that a restart cut off again, in its place and only once.

:func:`bring_back` launches one agent whose decision is to start.
:func:`settle_launches` finds out what became of the launches that an earlier
process left unfinished. Both can be interrupted anywhere, and any number of
processes can call them. The restart record says which launch counts, and
:mod:`sase.reboot.launch` makes sure that no other one can start work.

Nothing here is a new agent. The runner boots in the same directory, under the
same name and with the same claim, and goes on with its wait. A launch never
clears a stop that somebody asked for. If a launch fails, the reason stays in
its record, and the turn itself is left as it was.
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
from sase.reboot.errors import RebootStateMoved
from sase.reboot.facts import JudgedTurn, judge_turns, read_claims
from sase.reboot.launch import (
    Launch,
    LaunchBusy,
    LaunchError,
    LaunchRecord,
    forget_old_launches,
)
from sase.reboot.records import read_turn_records
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore
from sase.running_field import WorkspaceClaim, transfer_workspace_claim

_log = logging.getLogger(__name__)

#: How often an agent is launched before that is left to the user.
_MAX_LAUNCHES = 3
#: How long a living runner may take until it takes its launch up. It may first
#: have to wait until an update of SASE is done.
_TAKE_UP_SECONDS = 900.0
_POLL_SECONDS = 0.1

#: ``back``: it runs again, or did and has finished. ``starting``: its launch is
#: under way, so settle it later. ``not_started``: the launch failed and may be
#: repeated. ``deferred``: it could not be launched right now. ``left``: it does
#: not start by itself, or not any more.
type ReturnOutcome = Literal["back", "starting", "not_started", "deferred", "left"]


@dataclass(frozen=True, slots=True)
class ReturnResult:
    """What became of one agent."""

    turn_dir: str
    outcome: ReturnOutcome
    note: str = ""
    """What went wrong or is in the way, in words."""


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
    row = _row(state, turn_dir)
    if state is None or not _may_start(row):
        return ReturnResult(turn_dir, _standing(row), "no start is due")

    (judged,) = judge_turns(state, [state.turns[turn_dir]])
    if judged.verdict["verdict"] != "start":
        return _leave(store, state, judged)
    turn = judged.turn
    try:
        start, relaunch, claim = _prepare(turn)
    except RunnerRelaunchError as error:
        (judged,) = judge_turns(state, [turn], doubts={turn_dir: "start_saved"})
        return _leave(store, state, judged, note=str(error))
    except Exception as error:  # noqa: BLE001 - nothing was launched yet.
        _log.warning("Cannot prepare the return of %s", turn_dir, exc_info=True)
        return _defer(store, state, turn_dir, str(error) or type(error).__name__)

    launch = Launch.new()
    try:
        with launch.held():
            launch.reserve(turn_dir)
            if not _save_start(store, state, turn_dir, launch):
                launch.close("another process launched the agent first")
                return ReturnResult(turn_dir, "starting", "another process does it")
            try:
                _create_process(launch, start, relaunch, claim)
            except Exception as error:  # noqa: BLE001 - settled like a crash.
                _log.warning("Cannot launch %s again", turn_dir, exc_info=True)
                _close(launch, f"its launch failed: {error}")
    except (LaunchError, OSError) as error:
        return _defer(store, state, turn_dir, str(error))
    return _await_return(store, state, turn, launch, seconds)


def leave_if_over(store: RebootStore, turn_dir: str) -> ReturnResult | None:
    """Save it if an agent that was to start must not do so any more.

    That is so once somebody stopped it or canceled its bead, or while bringing
    agents back is switched off. Returns ``None`` if it can still start.
    """
    state = store.read()
    if state is None or not _may_start(_row(state, turn_dir)):
        return None
    (judged,) = judge_turns(state, [state.turns[turn_dir]])
    if judged.verdict["verdict"] == "start":
        return None
    return _leave(store, state, judged)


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
    results = []
    agents = {} if state.record is None else state.record["agents"]
    under_way = {key: row for key, row in agents.items() if _is_starting(row)}
    for key, row in under_way.items():
        fate = _fate_of(row["launch_id"], state.turns[key])
        results.append(_save_fate(store, state, key, row["launch_id"], fate))
    cut_off = {
        key: carried.agent
        for key, carried in state.carried.items()
        if _is_starting(carried.agent) and key not in under_way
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
            return _save_fate(store, state, turn.turn_dir, launch.launch_id, fate)
        time.sleep(_POLL_SECONDS)


# --- What became of a launch ------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Fate:
    """What can be proved about one launch.

    ``open``: it is under way. ``back``: its runner owns the turn, or did until
    it ended. ``never``: it started nothing and never will. ``unclear``: it was
    taken up, or may have been, and nothing says how that went.
    """

    kind: Literal["open", "back", "never", "unclear"]
    note: str = ""
    in_turn: bool = False
    """The turn names the launched process, so its files say how far it got."""


def _fate_of(launch_id: str, turn: Turn) -> _Fate:
    try:
        launch = Launch(launch_id)
        record = launch.read()
        if record.taken_up_at is None:
            if _may_be_taken_up(record):
                return _Fate("open")
            return _rule_out(launch, turn)
    except LaunchBusy:
        return _Fate("open")
    except (LaunchError, OSError) as error:
        return _Fate("unclear", str(error))
    return _fate_of_runner(record, turn)


def _may_be_taken_up(record: LaunchRecord) -> bool:
    return (
        record.closed is None
        and record.granted_at is not None
        and time.time() - record.granted_at < _TAKE_UP_SECONDS
        and record.is_running
    )


def _rule_out(launch: Launch, turn: Turn) -> _Fate:
    """Make sure that nothing starts from *launch*, and undo what it changed."""
    with launch.held():
        # The lock was free, so the launcher is done or dead.
        record = launch.read()
        if record.taken_up_at is not None:
            return _Fate("open")
        if record.granted_at is None:
            reason = "its launcher died before it was done"
        elif record.is_running:
            reason = "its runner did not begin in time"
        else:
            reason = "its runner ended before it began"
        record = launch.close(reason)
        if not _give_claim_back(turn, record):
            return _Fate("open", "its claim cannot be given back yet")
    return _Fate("never", record.closed or "")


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


def _fate_of_runner(record: LaunchRecord, turn: Turn) -> _Fate:
    """Say how a runner fares that took its launch up."""
    from sase.agent.cut_off import stop_was_requested

    # In this order: once it is gone, its files do not change any more.
    is_running = record.is_running
    running = read_turn_records(turn.turn_dir)
    in_turn = (running.pid, running.process_identity) == record.process
    if is_running:
        # Until the turn names the runner, others still take it for dead.
        return _Fate("back" if in_turn else "open", in_turn=in_turn)
    if in_turn and (running.ended or stop_was_requested(turn.turn_dir)):
        return _Fate("back", in_turn=True)
    return _Fate("unclear", "it started again and ended without a result", in_turn)


def _claim_of(turn: Turn) -> WorkspaceClaim | None:
    """Return the claim that the restart found, which nobody else may have."""
    return WorkspaceClaim.from_line(turn.claim or "")


# --- The restart record -----------------------------------------------------


def _row(state: RebootState | None, key: str) -> Mapping[str, Any]:
    if state is None or state.record is None:
        return {}
    row: Mapping[str, Any] = state.record["agents"].get(key) or {}
    return row


def _may_start(row: Mapping[str, Any]) -> bool:
    return row.get("state") == "pending" and row.get("how") == "start"


def _is_starting(row: Mapping[str, Any]) -> bool:
    return row.get("state") == "starting"


def _standing(row: Mapping[str, Any]) -> ReturnOutcome:
    """Return what the restart record says about an agent already."""
    if _may_start(row):
        return "not_started"
    if row.get("state") == "back":
        return "back"
    return "starting" if _is_starting(row) else "left"


def _restart_id(state: RebootState) -> str | None:
    return None if state.record is None else state.record["restart_id"]


def _save_start(
    store: RebootStore, state: RebootState, key: str, launch: Launch
) -> bool:
    """Make *launch* the one that counts, unless another process was faster."""
    with store.change(_restart_id(state)) as change:
        if not _may_start(_row(change.state, key)):
            return False
        change.advance([_event("agent_starting", key, launch_id=launch.launch_id)])
    return True


def _save_fate(
    store: RebootStore, state: RebootState, key: str, launch_id: str, fate: _Fate
) -> ReturnResult:
    if fate.kind == "open":
        return ReturnResult(key, "starting", fate.note)
    try:
        with store.change(_restart_id(state), launches={key: launch_id}) as change:
            row = _row(change.state, key)
            if not _is_starting(row):
                raise RebootStateMoved("another process settled the launch")
            event, outcome, note = _answer(fate, row["launches"])
            facts = {"note": note} if note else {}
            change.advance([_event(event, key, launch_id=launch_id, **facts)])
    except RebootStateMoved as error:
        return ReturnResult(key, _standing(_row(store.read(), key)), str(error))
    return ReturnResult(key, outcome, note)


def _answer(fate: _Fate, launches: int) -> tuple[str, ReturnOutcome, str]:
    """Return what the restart record and the caller hear about a launch."""
    if fate.kind == "back":
        return "agent_back", "back", ""
    if fate.kind == "never" and launches < _MAX_LAUNCHES:
        return "agent_not_started", "not_started", fate.note
    note = fate.note
    if fate.kind == "never":
        note = f"it could not be started {launches} times: {note}"
    return "agent_unclear", "left", note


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
    try:
        with store.change(_restart_id(state)) as change:
            carried = change.state.carried.get(key)
            if carried is None or carried.agent.get("launch_id") != launch_id:
                raise RebootStateMoved("another process settled the launch")
            change.advance([judged.decision], turns=[judged.turn])
    except RebootStateMoved as error:
        return ReturnResult(key, _standing(_row(store.read(), key)), str(error))
    outcome: ReturnOutcome = (
        "not_started" if judged.verdict["verdict"] == "start" else "left"
    )
    return ReturnResult(key, outcome, fate.note)


def _leave(
    store: RebootStore, state: RebootState, judged: JudgedTurn, *, note: str = ""
) -> ReturnResult:
    """Save that the agent does not start after all."""
    key = judged.turn.turn_dir
    events = [judged.decision]
    if note:
        events.insert(0, _event("agent_deferred", key, note=note))
    with store.change(_restart_id(state)) as change:
        if _may_start(_row(change.state, key)):
            change.advance(events)
    return ReturnResult(key, "left", note or judged.verdict["text"])


def _defer(store: RebootStore, state: RebootState, key: str, note: str) -> ReturnResult:
    with store.change(_restart_id(state)) as change:
        if _may_start(_row(change.state, key)):
            change.advance([_event("agent_deferred", key, note=note)])
    return ReturnResult(key, "deferred", note)


def _event(name: str, key: str, **facts: str) -> dict[str, str]:
    return {"event": name, "key": key, **facts}


__all__ = [
    "ReturnOutcome",
    "ReturnResult",
    "bring_back",
    "leave_if_over",
    "settle_launches",
]
