"""Stopping everybody who works for a canceled bead, in one call or several."""

from __future__ import annotations

import threading
import time
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from sase.agent import user_kill
from sase.agent.bead_stop import (
    BeadAgent,
    BeadAgentsReport,
    MemberStop,
    StopResult,
    inspect_bead_agents,
    prepare_save,
    stop_bead_agents,
    stop_runner,
    stopping,
)
from sase.agent.bead_stop.crew import Job, run_jobs
from sase.agent.bead_stop.locks import BeadLocks, lock_beads
from sase.agent.bead_stop.report import LandedCommit
from sase.agent.bead_stop.scope import load_bead_scope
from sase.agent.bead_stop.targets import TurnTarget, find_targets
from sase.agent.bead_stop.turn_facts import MONITOR_CANCELED_FIELD
from sase.agent.launch_bead import LAUNCH_BEAD_CLOSE_EVENT_FIELD
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_queue_helpers import QueuedLaunch, bead_unit
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    claim,
    finish,
    gate_turn,
    live_process,  # noqa: F401 (registers the process fixture)
    monitor_turn,
    update_meta,
    write_marker,
)
from tests._bead_stop_pass_helpers import (
    MakeMember,
    land_commit,
    member_factory,  # noqa: F401 (registers the make_member fixture)
)
from tests._bead_stop_save_helpers import (
    claims,
    kill,
    make_repo,
    project_file,
    write_baseline,
)


@pytest.fixture(autouse=True)
def short_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill after a moment. Only a process that ignores SIGTERM notices."""
    monkeypatch.setattr(user_kill, "DEFAULT_TERMINATE_GRACE_SECONDS", 1.0)


def stop(*bead_ids: str, **options: Any) -> BeadAgentsReport:
    return stop_bead_agents(PROJECT, bead_ids, **options)


def by_key(report: BeadAgentsReport) -> dict[str, BeadAgent]:
    agents = {agent.key: agent for agent in report.agents}
    assert len(agents) == len(report.agents)
    return agents


def assert_same_view(report: BeadAgentsReport, *bead_ids: str) -> None:
    """Assert that a separate look finds what the stop reported."""
    look = inspect_bead_agents(PROJECT, bead_ids)
    assert look.remaining == report.remaining
    assert {(agent.key, agent.outcome) for agent in look.agents} == {
        (agent.key, agent.outcome) for agent in report.agents
    }
    assert look.commits == report.commits


@pytest.fixture(name="stops")
def counted_stops(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the turn of every attempt on a runner."""
    attempts: list[str] = []

    def count(target: TurnTarget, **options: Any) -> StopResult:
        attempts.append(target.turn.identity.artifacts_dir)
        return stop_runner(target, **options)

    monkeypatch.setattr(stopping, "stop_runner", count)
    return attempts


# --- A whole swarm -------------------------------------------------------------------


def test_seven_of_eight_stop_and_the_eighth_lands_its_commit(
    world: CancelWorld, make_member: MakeMember, tmp_path: Path
) -> None:
    task = world.task()
    swarm = [make_member(task) for _ in range(7)]
    last = make_member(task, lifecycle_phase="finalizing")
    world.cancel(task)

    report = stop(task)

    assert set(report.newly_stopped) == {member.turn for member in swarm}
    assert {agent.key for agent in report.stopped} == set(report.newly_stopped)
    assert [agent.key for agent in report.left_to_finish] == [last.turn]
    assert report.remaining and not report.gaps and report.cut_short is None
    for number, member in enumerate(swarm):
        assert not member.alive and member.claim is None
        assert by_key(report)[member.turn].saved
        saved = member.restored(tmp_path / f"restored-{number}")
        assert saved == f"work {member.workspace}\n"
    assert last.alive and last.claim is not None and not last.claim.pinned
    assert_same_view(report, task)

    # Nobody waits for it, and nothing that was stopped is counted again.
    again = stop(task)
    assert again.newly_stopped == () and again.agents == report.agents

    land_commit(last.turn, "abc")
    finish(last.turn)
    kill(last.pid)
    Path(project_file()).write_text("RUNNING:\n", encoding="utf-8")
    done = stop(task)
    assert not done.remaining and done.newly_stopped == ()
    assert done.commits == (LandedCommit(PROJECT, "abc"),)
    assert by_key(done)[last.turn].outcome == "ended"
    assert len(done.stopped) == 7
    assert_same_view(done, task)


def test_a_nested_epic_is_stopped_with_everybody_who_waits(
    world: CancelWorld, process: LiveProcess, make_member: MakeMember, tmp_path: Path
) -> None:
    task, other = world.task(), world.task()
    epic, first, second = world.epic(task)
    working = make_member(first)
    waiting = world.turn(second, **process())
    write_marker(waiting, "waiting.json", {"waiting_for": ["agent-0"]})
    lander = world.turn(epic)
    write_marker(lander, "waiting.json", {"waiting_for": ["agent-0", "agent-1"]})
    bystander = world.turn(other, **process())
    write_marker(bystander, "waiting.json", {"waiting_for": ["agent-0"]})
    queue = QueuedLaunch(
        tmp_path,
        (
            bead_unit("one", second),
            bead_unit("two", other, order=1),
            bead_unit("three", epic, order=2),
        ),
    )
    queue.admit()
    world.cancel(task)

    report = stop(task)

    assert not report.remaining and not report.gaps
    assert set(report.newly_stopped) == {
        working.turn,
        waiting,
        lander,
        "launch:req:one",
        "launch:req:three",
    }
    assert queue.phases() == {
        "one": "cancelled",
        "two": "waiting",
        "three": "cancelled",
    }
    for turn in (waiting, lander):
        assert not (Path(turn) / "waiting.json").exists()
        assert read_json(turn, "done.json")["outcome"] == "stopped"
    assert read_json(bystander, "waiting.json") == {"waiting_for": ["agent-0"]}
    assert_same_view(report, task)
    assert stop(task).newly_stopped == ()


def test_a_launch_that_a_coordinator_admits_is_left_to_it(
    world: CancelWorld, tmp_path: Path
) -> None:
    import fcntl

    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),))
    queue.admit()
    world.cancel(task)
    with queue.lock.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        report = stop(task)
    [launch] = report.still_running
    assert launch.reason == "whoever launches it is about to cancel it"
    assert queue.phases() == {"one": "waiting"}
    assert not stop(task).remaining


def test_a_deliberate_launch_and_another_beads_agent_keep_running(
    world: CancelWorld, make_member: MakeMember, process: LiveProcess
) -> None:
    task, other = world.task(), world.task()
    covered, unrelated = make_member(task), make_member(other)
    event = world.cancel(task)
    wanted = make_member(task, **{LAUNCH_BEAD_CLOSE_EVENT_FIELD: event})

    report = stop(task)

    assert report.newly_stopped == (covered.turn,)
    assert [agent.key for agent in report.left_alone] == [wanted.turn]
    assert wanted.alive and unrelated.alive and not report.remaining


# --- Trying again within one call ------------------------------------------------------


def test_a_turn_that_starts_while_others_stop_is_stopped_too(
    world: CancelWorld, make_member: MakeMember, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    first = make_member(task)
    later = []

    def follow_up(target: TurnTarget, **options: Any) -> StopResult:
        if not later:
            later.append(make_member(task))
        return stop_runner(target, **options)

    monkeypatch.setattr(stopping, "stop_runner", follow_up)
    world.cancel(task)
    report = stop(task)
    assert set(report.newly_stopped) == {first.turn, later[0].turn}
    assert not report.remaining


def test_what_waited_for_another_turn_is_tried_again_once_that_is_over(
    world: CancelWorld, make_member: MakeMember, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gate cannot be finished before the turn that opened it has ended."""
    task = world.task()
    creator = make_member(task)
    gate = gate_turn(world, task, "pending")
    world.cancel(task)
    attempts = []

    def stop_gate(target: TurnTarget) -> MemberStop:
        attempts.append(creator.alive)
        if len(attempts) == 1:
            return MemberStop("pending", "its creator is still running")
        update_meta(gate, gate_state="canceled", gate_settled_at="2026-12-24")
        return MemberStop("stopped")

    monkeypatch.setattr(stopping, "stop_member", stop_gate)
    stop(task)
    assert len(attempts) == 2 and attempts[1] is False


def test_nobody_keeps_trying_what_does_not_stop(
    world: CancelWorld, process: LiveProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    turn = world.turn(task, **process(), **RUNNING)
    survivor = process()["pid"]
    world.cancel(task)
    attempts = 0

    def fail(*_args: Any, **_kwargs: Any) -> StopResult:
        nonlocal attempts
        attempts += 1
        return StopResult("running", "it is still running", (survivor, 2**22 + 1))

    with monkeypatch.context() as patch:
        patch.setattr(stopping, "stop_runner", fail)
        report = stop(task)
    [agent] = report.still_running
    # A process that is gone by now is not reported as a survivor.
    assert (agent.reason, agent.survivor_pids) == ("it is still running", (survivor,))
    assert attempts == 1 and report.remaining and report.cut_short is None

    # What failed before says nothing about a later call.
    report = stop(task)
    assert report.newly_stopped == (turn,) and not report.remaining
    assert report.agents[0].survivor_pids == ()


def test_one_agent_that_cannot_be_stopped_does_not_keep_the_others(
    world: CancelWorld, make_member: MakeMember, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    stuck, *others = [make_member(task) for _ in range(3)]
    world.cancel(task)
    from sase.agent.bead_stop import runners

    real = runners.prepare_save

    def refuse(target: TurnTarget) -> Any:
        if target.turn.identity.artifacts_dir == stuck.turn:
            raise OSError("no such disk")
        return real(target)

    with monkeypatch.context() as patch:
        patch.setattr(runners, "prepare_save", refuse)
        report = stop(task)
    assert set(report.newly_stopped) == {member.turn for member in others}
    [agent] = report.still_running
    assert agent.key == stuck.turn and "no such disk" in (agent.reason or "")
    assert stuck.alive
    report = stop(task)
    assert report.newly_stopped == (stuck.turn,) and not report.remaining


# --- A bead that is opened again ---------------------------------------------------------


def test_a_reopen_between_two_agents_spares_the_second(
    world: CancelWorld, make_member: MakeMember, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    first, second = make_member(task), make_member(task)
    world.cancel(task)

    def then_reopen(target: TurnTarget, **options: Any) -> StopResult:
        result = stop_runner(target, **options)
        if target.turn.identity.artifacts_dir == first.turn:
            world.store.open(task)
        return result

    monkeypatch.setattr(stopping, "stop_runner", then_reopen)
    report = stop(task, max_workers=1)

    agents = by_key(report)
    assert agents[first.turn].outcome == "stopped" and agents[first.turn].saved
    assert report.newly_stopped == (first.turn,)
    assert agents[second.turn].outcome == "left_alone"
    assert first.claim is None and second.alive
    assert second.claim is not None and not second.claim.pinned
    assert not report.remaining
    assert inspect_bead_agents(PROJECT, [task]).agents == ()


def test_a_process_that_was_told_to_stop_is_seen_to_its_end_after_a_reopen(
    world: CancelWorld, make_member: MakeMember, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.bead_stop import runners

    task = world.task()
    member = make_member(task)
    world.cancel(task)

    def reopen_and_give_up(*_args: Any) -> None:
        world.store.open(task)

    with monkeypatch.context() as patch:
        patch.setattr(runners, "_await_exit", reopen_and_give_up)
        patch.setattr(runners, "surviving_processes", lambda _turn: (member.pid,))
        first = stop(task)
    kill(member.pid) if member.alive else None
    report = first if not first.remaining else stop(task)
    assert not report.remaining
    assert read_json(member.turn, "done.json")["outcome"] == "stopped"
    assert member.claim is None


@pytest.mark.parametrize("why", ["reopened", "finishing"])
def test_a_hold_that_a_dead_call_left_is_taken_back(
    world: CancelWorld, make_member: MakeMember, why: str
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    before = Path(project_file()).read_text(encoding="utf-8")
    [target] = find_targets(PROJECT, [task]).targets
    assert prepare_save(target).ok
    assert member.claim is not None and member.claim.pinned
    if why == "reopened":
        world.store.open(task)
    else:
        from sase.turns.finish_boundary import _FILENAME

        identity = target.turn.identity
        write_marker(
            member.turn,
            _FILENAME,
            {"pid": identity.pid, "process_identity": identity.process_identity},
        )

    report = stop(task)

    assert Path(project_file()).read_text(encoding="utf-8") == before
    assert member.alive and report.remaining == (why == "finishing")


def test_a_hold_stays_on_a_monitor_that_was_told_to_stop(
    world: CancelWorld, process: LiveProcess, tmp_path: Path
) -> None:
    """It may still write to its workspace, whatever became of its bead."""
    task = world.task()
    checkout = make_repo(tmp_path / "workspaces" / "proj_31")
    supervisor = process()
    monitor = monitor_turn(
        world, task, "running", **supervisor, workspace_dir=f"{checkout}/"
    )
    write_baseline(monitor, checkout)
    claim(monitor, 31, supervisor["pid"])
    world.cancel(task)
    [target] = find_targets(PROJECT, [task]).targets
    assert prepare_save(target).ok
    update_meta(monitor, **{MONITOR_CANCELED_FIELD: f"bead {task} was canceled"})
    world.store.open(task)

    stop(task)

    [held] = claims()
    assert held.pinned and held.workspace_num == 31


def test_a_hold_stays_while_the_store_cannot_say_whether_it_is_needed(
    world: CancelWorld, make_member: MakeMember, tmp_path: Path
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    [target] = find_targets(PROJECT, [task]).targets
    prepare_save(target)
    world.lose_store(tmp_path)
    report = stop(task)
    assert report.remaining and report.gaps
    assert member.alive and member.claim is not None and member.claim.pinned


# --- Several calls at once -----------------------------------------------------------------


def test_two_calls_at_once_stop_each_agent_once(
    world: CancelWorld, make_member: MakeMember, stops: list[str]
) -> None:
    task = world.task()
    epic, phase, _ = world.epic(task)
    members = [make_member(bead) for bead in (task, epic, phase)]
    world.cancel(task)
    reports: dict[str, BeadAgentsReport] = {}

    def call(bead_id: str) -> None:
        reports[bead_id] = stop(bead_id)

    threads = [threading.Thread(target=call, args=(bead,)) for bead in (task, epic)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(stops) == sorted(member.turn for member in members)
    assert not any(report.remaining for report in reports.values())
    assert set(by_key(reports[task])) == {member.turn for member in members}
    assert set(by_key(reports[epic])) == {member.turn for member in members[1:]}


def test_a_call_that_finds_another_one_at_work_changes_nothing(
    world: CancelWorld, make_member: MakeMember, stops: list[str]
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    locks = lock_beads(load_bead_scope(PROJECT, [task]), [task], timeout=0)
    assert locks is not None
    started = time.monotonic()
    report = stop(task, deadline=started + 0.2)
    assert time.monotonic() - started < 10
    assert report.cut_short == "another call is stopping them"
    assert report.remaining and member.alive and stops == []
    locks.release()
    assert not stop(task).remaining


@pytest.mark.parametrize(
    ("first", "second", "both"),
    [
        (["task"], ["task"], False),
        (["task"], ["phase"], False),
        (["phase"], ["task"], False),
        (["phase"], ["epic", "phase"], False),
        (["phase"], ["sibling"], True),
        (["phase"], ["other"], True),
        (["phase"], ["missing"], True),
    ],
)
def test_calls_exclude_each_other_along_one_line_of_beads(
    world: CancelWorld, first: list[str], second: list[str], both: bool
) -> None:
    task, other = world.task(), world.task()
    epic, phase, sibling = world.epic(task)
    ids = {
        "task": task,
        "other": other,
        "epic": epic,
        "phase": phase,
        "sibling": sibling,
        "missing": "proj-zzz",
    }

    def lock(names: list[str]) -> BeadLocks | None:
        wanted = [ids[name] for name in names]
        return lock_beads(load_bead_scope(PROJECT, wanted), wanted, timeout=0)

    held = lock(first)
    assert held is not None
    beside = lock(second)
    assert (beside is not None) == both
    if beside is not None:
        beside.release()
    held.share()
    held.release()
    assert (lock(["phase"]) is None) and held is not None
    held.release()
    assert lock(["task", "phase", "task"]) is not None


# --- A caller that cannot wait ---------------------------------------------------------------


def test_a_hanging_stop_does_not_keep_the_caller(
    world: CancelWorld, make_member: MakeMember, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    hanging, other = make_member(task), make_member(task)
    world.cancel(task)
    go_on = threading.Event()

    def hang(target: TurnTarget, **options: Any) -> StopResult:
        if target.turn.identity.artifacts_dir == hanging.turn:
            go_on.wait(60)
        return stop_runner(target, **options)

    monkeypatch.setattr(stopping, "stop_runner", hang)
    started = time.monotonic()
    report = stop(task, deadline=started + 4)
    assert time.monotonic() - started < 20
    assert report.cut_short == "the time ran out"
    assert report.newly_stopped == (other.turn,) and hanging.alive

    # Its thread still works on that agent, so nobody else may.
    assert stop(task, deadline=time.monotonic() + 0.1).cut_short == (
        "another call is stopping them"
    )
    go_on.set()
    assert not stop(task).remaining


def test_a_job_that_comes_too_late_never_runs() -> None:
    ran: list[int] = []
    jobs = [Job(frozenset({str(n)}), partial(ran.append, n)) for n in range(20)]
    locks = BeadLocks([])
    late = run_jobs(jobs, workers=4, deadline=time.monotonic(), locks=locks)
    assert late == [] == ran
    in_time = run_jobs(jobs, workers=4, deadline=None, locks=locks)
    assert len(in_time) == 20 and sorted(ran) == list(range(20))


def test_nothing_begins_after_the_deadline(
    world: CancelWorld, make_member: MakeMember, stops: list[str]
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    report = stop(task, deadline=time.monotonic())
    assert report.cut_short == "the time ran out" and report.remaining
    assert stops == [] and member.alive


# --- Nothing to stop -------------------------------------------------------------------------


def test_with_the_setting_off_nothing_is_touched(
    world: CancelWorld, make_member: MakeMember, stops: list[str]
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    world.stops_agents(False)
    report = stop(task)
    assert report == BeadAgentsReport(PROJECT, (task,), disabled=True)
    assert stops == [] and member.alive


@pytest.mark.parametrize(
    "cancel", [{"origin": "agent"}, {"origin": "host"}, {"keep_agents": True}, None]
)
def test_agents_that_no_persons_cancel_covers_keep_running(
    world: CancelWorld,
    make_member: MakeMember,
    stops: list[str],
    cancel: dict[str, Any] | None,
) -> None:
    task = world.task()
    member = make_member(task)
    if cancel is not None:
        world.cancel(task, **cancel)
    report = stop(task)
    assert not report.remaining and report.newly_stopped == ()
    assert stops == [] and member.alive


def test_an_unknown_bead_is_no_all_clear(world: CancelWorld) -> None:
    report = stop("proj-zzz")
    assert report.remaining and report.gaps
    assert report.newly_stopped == ()


def test_the_store_the_caller_wrote_is_the_one_that_counts(
    world: CancelWorld, make_member: MakeMember, tmp_path: Path
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    written = Path(world.store.beads_dir)
    world.lose_store(tmp_path)
    assert not stop(task, beads_dir=written).remaining
    assert not member.alive


def test_the_threads_do_not_keep_the_process_from_exiting(
    world: CancelWorld, make_member: MakeMember, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    make_member(task)
    world.cancel(task)
    daemons = []

    def look(target: TurnTarget, **options: Any) -> StopResult:
        daemons.append(threading.current_thread().daemon)
        return stop_runner(target, **options)

    monkeypatch.setattr(stopping, "stop_runner", look)
    stop(task)
    assert daemons == [True]
