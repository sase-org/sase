"""The scheduler job that finishes stopping the agents of canceled beads."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent import bead_stop, user_kill
from sase.agent.bead_stop import BeadAgent, BeadAgentsReport
from sase.agent.bead_stop.report import SavedRepo
from sase.core import bead_read_facade
from sase.notifications.store import load_notifications
from sase.scripts import _bead_cancel_checks_notices as notices
from sase.scripts import sase_chop_bead_cancel_checks as job
from sase.scripts._bead_cancel_checks_pass import PassCounts, run_pass
from sase.scripts._bead_cancel_checks_state import (
    STATE_FILENAME,
    CancelChecksState,
    StoreState,
    read_state,
    write_state,
)
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    finish,
    index_turns,
    live_process,  # noqa: F401 (registers the process fixture)
)
from tests._bead_stop_pass_helpers import (
    MakeMember,
    SyncedStore,
    clone_store,
    member_factory,  # noqa: F401 (registers the make_member fixture)
    synced_cancel_world,  # noqa: F401 (registers the synced_world fixture)
    synced_store,  # noqa: F401 (registers the synced fixture)
)
from tests._bead_stop_save_helpers import git


class Job:
    """The job on one machine, with a clock that the test moves."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path
        self.now = 1_000.0

    def run(self, *, after: float = 10.0) -> PassCounts:
        """Run one pass, as a new process would, *after* seconds later."""
        self.now += after
        index_turns()
        state = read_state(self.state_path)
        return run_pass(
            state,
            lambda: write_state(self.state_path, state),
            now=self.now,
            deadline=time.monotonic() + 45,
        )

    @property
    def store(self) -> StoreState:
        return read_state(self.state_path).stores[PROJECT]


@pytest.fixture(autouse=True)
def one_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(user_kill, "DEFAULT_TERMINATE_GRACE_SECONDS", 1.0)
    monkeypatch.setattr(
        "sase.core.project_lifecycle_facade.list_project_records",
        lambda *_args, **_kwargs: [
            SimpleNamespace(project_name=PROJECT, is_project=True)
        ],
    )


@pytest.fixture(name="checks")
def armed_job(world: CancelWorld, tmp_path: Path) -> Job:
    """Return a job that has noted where the store stands."""
    checks = Job(tmp_path / STATE_FILENAME)
    assert checks.run().armed == 1
    return checks


@pytest.fixture(name="calls")
def engine_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record the beads of every call that stops agents."""
    calls: list[list[str]] = []
    stop = bead_stop.stop_bead_agents

    def record(project: str, bead_ids: list[str], **options: Any) -> BeadAgentsReport:
        calls.append(list(bead_ids))
        return stop(project, bead_ids, **options)

    monkeypatch.setattr(bead_stop, "stop_bead_agents", record)
    return calls


# --- Which cancels count -------------------------------------------------------------


def test_a_cancel_from_before_the_first_pass_stops_nobody(
    world: CancelWorld, make_member: MakeMember, tmp_path: Path, calls: list[list[str]]
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    checks = Job(tmp_path / STATE_FILENAME)

    assert checks.run().armed == 1
    # Something else changes in the store, so the next pass reads it again.
    world.task()
    later = checks.run()

    assert (later.armed, later.canceled, later.stopped) == (0, 0, 0)
    assert member.alive and calls == []


def test_a_close_whose_command_died_is_seen_through(
    world: CancelWorld,
    make_member: MakeMember,
    checks: Job,
    calls: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = world.task()
    swarm = [make_member(task) for _ in range(3)]
    assert checks.run().canceled == 0
    world.cancel(task)

    counts = checks.run()

    assert (counts.canceled, counts.stopped, counts.pending) == (1, 3, 0)
    assert not any(member.alive for member in swarm)
    assert calls == [[task]]

    # Nothing is left to do, so a pass opens no store and asks nobody.
    def unexpected(*_args: object) -> None:
        raise AssertionError("an idle pass read the store")

    monkeypatch.setattr(bead_read_facade, "closed_ids", unexpected)
    monkeypatch.setattr(bead_read_facade, "list_issues", unexpected)
    monkeypatch.setattr("sase.agent.bead_cancel.bead_cancel_facts", unexpected)
    checks.run()  # Forgets the turns that ended.
    saved = checks.state_path.stat().st_mtime_ns
    idle = checks.run()
    assert (idle.failed, idle.canceled, idle.pending) == (0, 0, 0)
    assert calls == [[task]]
    assert checks.state_path.stat().st_mtime_ns == saved


def test_an_epic_is_looked_at_once_for_all_of_its_beads(
    world: CancelWorld, make_member: MakeMember, checks: Job, calls: list[list[str]]
) -> None:
    epic, first, _second = world.epic()
    member = make_member(first)
    world.cancel(epic)

    assert checks.run().stopped == 1

    assert calls == [[epic]] and not member.alive


@pytest.mark.parametrize(
    "cancel",
    [{"keep_agents": True}, {"origin": "agent"}, {"origin": "host"}],
    ids=["kept", "agent", "host"],
)
def test_a_cancel_that_spares_its_agents_keeps_sparing_them(
    world: CancelWorld,
    make_member: MakeMember,
    checks: Job,
    calls: list[list[str]],
    cancel: dict[str, Any],
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task, **cancel)

    for _ in range(3):
        world.task()
        assert checks.run().stopped == 0

    assert member.alive and calls == []


def test_a_cancel_that_arrives_with_a_sync_stops_the_agents_here(
    synced_world: CancelWorld,
    synced: SyncedStore,
    process: LiveProcess,
    tmp_path: Path,
) -> None:
    from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject

    task = synced_world.task()
    synced.publish()
    turn = synced_world.turn(task, **process(), **RUNNING)
    checks = Job(tmp_path / STATE_FILENAME)
    checks.run()

    elsewhere = clone_store(synced.remote, tmp_path / "elsewhere")
    with BeadProject(elsewhere, beads_dirname=BEADS_DIRNAME_ROOT) as store:
        CancelWorld(store, synced_world.monkeypatch).cancel(task)
    git(elsewhere, "add", "-A")
    git(elsewhere, "commit", "-q", "-m", "cancel")
    git(elsewhere, "push", "-q")
    assert checks.run().stopped == 0

    synced.sync()
    assert checks.run().stopped == 1
    assert (Path(turn) / "done.json").exists()


def test_an_agent_that_started_in_spite_of_the_cancel_is_stopped(
    world: CancelWorld, make_member: MakeMember, checks: Job, calls: list[list[str]]
) -> None:
    task = world.task()
    world.cancel(task)
    assert checks.run().pending == 0
    # The store could not be read when this one asked whether it may start.
    member = make_member(task)

    assert checks.run().stopped == 1

    assert not member.alive and calls == [[task], [task]]


def test_a_launch_that_knew_of_the_cancel_is_left_alone(
    world: CancelWorld, make_member: MakeMember, checks: Job, calls: list[list[str]]
) -> None:
    task = world.task()
    event = world.cancel(task)
    checks.run()
    member = make_member(task, launch_bead_close_event=event)

    for _ in range(2):
        checks.run()

    assert member.alive and calls == [[task]]


# --- What can go wrong ---------------------------------------------------------------


def test_a_store_that_cannot_be_read_hides_no_cancel(
    world: CancelWorld,
    make_member: MakeMember,
    checks: Job,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)

    def broken(*_args: object) -> None:
        raise ValueError("not a store")

    with monkeypatch.context() as patched:
        patched.setattr("sase.agent.bead_cancel.bead_cancel_facts", broken)
        failed = checks.run()
    assert (failed.failed, failed.canceled) == (1, 0) and member.alive

    assert checks.run().stopped == 1


def test_beads_that_are_missing_during_a_sync_do_not_count_as_new_later(
    world: CancelWorld,
    make_member: MakeMember,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    calls: list[list[str]],
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    checks = Job(tmp_path / STATE_FILENAME)
    checks.run()

    with monkeypatch.context() as patched:
        patched.setattr(bead_read_facade, "closed_ids", lambda _dir: [])
        patched.setattr(bead_read_facade, "statuses_for_ids", lambda _dir, _ids: {})
        world.task()
        checks.run()
    world.task()
    checks.run()

    assert member.alive and calls == []


def test_a_pass_that_dies_while_it_stops_agents_loses_no_cancel(
    world: CancelWorld,
    make_member: MakeMember,
    checks: Job,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)

    def killed(*_args: object, **_options: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(bead_stop, "stop_bead_agents", killed)
        with pytest.raises(KeyboardInterrupt):
            checks.run()
    assert checks.store.pending == {task} and member.alive

    counts = checks.run()
    assert (counts.canceled, counts.stopped, counts.pending) == (0, 1, 0)


def test_a_bead_that_was_opened_again_keeps_its_agent(
    world: CancelWorld,
    make_member: MakeMember,
    checks: Job,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)

    def failing(*_args: object, **_options: object) -> None:
        raise OSError("no processes")

    with monkeypatch.context() as patched:
        patched.setattr(bead_stop, "stop_bead_agents", failing)
        assert checks.run().failed == 1
    world.store.open(task)

    counts = checks.run(after=60)
    assert (counts.stopped, counts.pending) == (0, 0) and member.alive

    # Canceled once more, it counts as new.
    world.cancel(task)
    assert checks.run().stopped == 1


def test_a_bead_that_was_removed_is_forgotten(
    world: CancelWorld, checks: Job, calls: list[list[str]]
) -> None:
    task = world.task()
    state = read_state(checks.state_path)
    state.stores[PROJECT].pending = {task}
    write_state(checks.state_path, state)
    world.store.remove(task)

    assert checks.run().pending == 0
    assert calls == []


def test_it_looks_less_often_at_an_agent_that_takes_its_time(
    world: CancelWorld, make_member: MakeMember, checks: Job, calls: list[list[str]]
) -> None:
    task = world.task()
    last = make_member(task, lifecycle_phase="finalizing")
    world.cancel(task)

    for _ in range(8):
        assert checks.run(after=10).pending == 1

    assert len(calls) == 4 and last.alive

    finish(last.turn)
    # Another cancel does not wait for the first one's turn.
    other = world.task()
    world.cancel(other)
    checks.run(after=10)
    assert calls[-1] == sorted([task, other])


# --- What a person hears of ----------------------------------------------------------


def _agent(**fields: Any) -> BeadAgent:
    values: dict[str, Any] = {
        "key": "/turns/20261224120000",
        "name": "worker--code",
        "project": PROJECT,
        "state": "working",
        "outcome": "running",
        **fields,
    }
    return BeadAgent(**values)


@pytest.fixture(name="reports")
def scripted_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> list[BeadAgentsReport]:
    """Return the list whose last report every call to the engine gives."""
    reports: list[BeadAgentsReport] = []
    monkeypatch.setattr(
        bead_stop, "stop_bead_agents", lambda *_args, **_options: reports[-1]
    )
    return reports


def test_an_agent_that_does_not_stop_is_reported_once(
    world: CancelWorld, checks: Job, reports: list[BeadAgentsReport]
) -> None:
    task = world.task()
    world.cancel(task)
    stubborn = _agent(
        canceled_bead_id=task, reason="it is still running", survivor_pids=(41, 42)
    )
    reports.append(BeadAgentsReport(PROJECT, (task,), agents=(stubborn,)))

    checks.run()
    checks.run(after=30)
    assert load_notifications() == []
    for _ in range(5):
        checks.run(after=300)

    [notice] = load_notifications()
    assert notice.sender == notices.SENDER and notice.plus_ones == []
    assert notice.notes[0] == f"worker--code did not stop after {task} was canceled"
    assert "Still running: PID 41, 42" in notice.notes
    assert notice.action_data["raw_suffix"] == "20261224120000"


def test_lost_work_is_reported_once_and_a_kept_workspace_is_not(
    world: CancelWorld, checks: Job, reports: list[BeadAgentsReport]
) -> None:
    task = world.task()
    world.cancel(task)
    lost = _agent(
        state="ended",
        outcome="stopped",
        canceled_bead_id=task,
        saved=(SavedRepo("sase", "/snapshots/sase.json"),),
        save_errors=("workspace #7 was given away",),
    )
    kept = replace(lost, key="/turns/20261224120001", retained_workspace=8)
    waiting = _agent(
        key="/turns/20261224120002", outcome="finishing", canceled_bead_id=task
    )
    reports.append(BeadAgentsReport(PROJECT, (task,), agents=(lost, kept, waiting)))

    for _ in range(3):
        assert checks.run(after=300).pending == 1

    [notice] = load_notifications()
    assert notice.dedup_key == f"unsaved:{lost.key}" and notice.plus_ones == []
    assert "workspace #7 was given away" in notice.notes


# --- The job itself ------------------------------------------------------------------


class _Runtime:
    """The part of the scheduler's runtime that the job uses."""

    def __init__(self, state_dir: Path, *, dry_run: bool = False) -> None:
        self.context = SimpleNamespace(state_dir=str(state_dir), dry_run=dry_run)
        self.warnings: list[str] = []
        self.log = SimpleNamespace(warning=self.warnings.append)
        self.reason: str | None = None

    def emit_summary(self, fields: dict[str, int], *, reason: str | None) -> Any:
        self.fields, self.reason = fields, reason
        return SimpleNamespace(status="ok")


def _run_job(state_dir: Path, **options: Any) -> _Runtime:
    runtime = _Runtime(state_dir, **options)
    job._run(runtime)  # type: ignore[arg-type]
    return runtime


def test_turning_the_setting_off_and_on_starts_afresh(
    world: CancelWorld,
    make_member: MakeMember,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index_turns()
    assert _run_job(tmp_path).fields["armed"] == 1
    monkeypatch.setattr(job, "cancel_stops_agents", lambda: False)
    assert _run_job(tmp_path).reason == "setting_is_off"
    assert not (tmp_path / STATE_FILENAME).exists()
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    monkeypatch.setattr(job, "cancel_stops_agents", lambda: True)
    index_turns()

    assert _run_job(tmp_path).fields["armed"] == 1
    assert _run_job(tmp_path).reason == "nothing_to_stop"

    assert member.alive


def test_a_dry_run_and_a_second_run_do_nothing(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.notification_gates.durability import file_lock

    monkeypatch.setattr(job, "cancel_stops_agents", lambda: True)
    assert _run_job(tmp_path, dry_run=True).reason == "dry_run"
    with file_lock(tmp_path / "bead_cancel_checks.lock"):
        assert _run_job(tmp_path).reason == "already_running"
    assert not (tmp_path / STATE_FILENAME).exists()


@pytest.mark.parametrize("text", ["{", "[]", '{"schema_version": 1}'])
def test_a_damaged_state_file_reads_as_none(tmp_path: Path, text: str) -> None:
    path = tmp_path / STATE_FILENAME
    path.write_text(text, encoding="utf-8")
    assert read_state(path) == CancelChecksState()
