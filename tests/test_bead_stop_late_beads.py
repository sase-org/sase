"""Closing the epics that were created although their bead was canceled."""

from __future__ import annotations

import contextvars
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import (
    BeadAgentsReport,
    LateBead,
    closing,
    inspect_bead_agents,
    stop_bead_agents,
)
from sase.agent.launch_bead import LAUNCH_BEAD_CLOSE_EVENT_FIELD
from sase.bead.changes.origin import bead_event_origin
from sase.bead.cli_work_from_plan_store import (
    epic_launch_lock_anchor,
    epic_plan_launch_lock,
)
from sase.bead.epic_launch import build_epic_launch_argv
from sase.bead.model import Issue, Resolution, Status
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from sase.dev_update.code_swap_lock import guarded_exec_argv
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    finish,
    live_process,  # noqa: F401 (registers the process fixture)
    monitor_turn,
)
from tests._bead_stop_pass_helpers import (
    SyncedStore,
    clone_store,
    lease_store,
    synced_cancel_world,  # noqa: F401 (registers the synced_world fixture)
    synced_store,  # noqa: F401 (registers the synced fixture)
)
from tests._bead_stop_save_helpers import (
    git,
    kill_after_call,  # noqa: F401 (registers the kill_after fixture)
)

from tests.test_bead.claims_test_helpers import writable_store_for_beads


@pytest.fixture(name="leases")
def leased_store(world: CancelWorld, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Let SASE write to the world's own store, and record each lease."""
    leases: list[str] = []
    lease_store(monkeypatch, Path(world.store.beads_dir), leases)
    return leases


def look(*bead_ids: str) -> BeadAgentsReport:
    return inspect_bead_agents(PROJECT, bead_ids)


def stop(*bead_ids: str, **options: Any) -> BeadAgentsReport:
    return stop_bead_agents(PROJECT, bead_ids, **options)


def show(world: CancelWorld, bead_id: str) -> Issue:
    return world.store.show(bead_id)


# --- What is late -----------------------------------------------------------------------


def test_an_epic_that_nobody_works_on_is_closed(
    world: CancelWorld, leases: list[str]
) -> None:
    task = world.task()
    event = world.cancel(task)
    epic, first, second = world.epic(task)

    before = look(task)
    assert before.late_beads == (LateBead(epic, task, event),)
    assert before.remaining and before.agents == ()

    report = stop(task)

    assert set(report.closed_beads) == {epic, first, second}
    assert not report.remaining and report.late_beads == () == report.agents
    for bead_id in (epic, first, second):
        bead = show(world, bead_id)
        assert (bead.status, bead.resolution) == (Status.CLOSED, Resolution.CANCELED)
        assert f"bead {task} was canceled" in (bead.close_reason or "")
    assert show(world, task).close_event_id == event
    assert not look(task).remaining

    assert stop(task).closed_beads == ()
    assert leases == [f"bead-cancel:{epic}"]


def test_its_agents_are_stopped_first(
    world: CancelWorld,
    process: LiveProcess,
    leases: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = world.task()
    world.cancel(task)
    epic, phase, _ = world.epic(task)
    worker = world.turn(phase, **process(), **RUNNING)
    [late] = look(task).late_beads
    assert late.waits_for == "its agents are not done yet"
    alive = []
    real = closing.close_late_beads

    def check(*args: Any) -> Any:
        alive.append([agent.key for agent in look(task).still_running])
        return real(*args)

    monkeypatch.setattr("sase.agent.bead_stop.stopping.close_late_beads", check)
    report = stop(task)
    assert alive == [[]]
    assert report.newly_stopped == (worker,) and epic in report.closed_beads
    assert not report.remaining and not look(task).remaining


def test_an_epic_whose_agent_is_committing_stays_open_until_then(
    world: CancelWorld, process: LiveProcess, leases: list[str]
) -> None:
    task = world.task()
    world.cancel(task)
    epic, phase, _ = world.epic(task)
    fields = {**RUNNING, "lifecycle_phase": "finalizing"}
    worker = world.turn(phase, **process(), **fields)

    report = stop(task)
    assert [bead.bead_id for bead in report.late_beads] == [epic]
    assert leases == [] and report.closed_beads == ()

    # The host closes the phase itself. That stays as it is.
    with bead_event_origin("host"):
        world.store.close([phase])
    finish(worker)
    (Path(worker) / "agent_meta.json").write_text(
        f'{{"name": "w", "launch_bead_id": "{phase}"}}', encoding="utf-8"
    )
    report = stop(task)
    assert not report.remaining and epic in report.closed_beads
    assert phase not in report.closed_beads
    assert show(world, phase).resolution is Resolution.DONE
    assert show(world, epic).resolution is Resolution.CANCELED


def test_nothing_is_closed_while_an_epic_is_being_created(
    world: CancelWorld, process: LiveProcess, leases: list[str], tmp_path: Path
) -> None:
    task = world.task()
    argv = guarded_exec_argv(build_epic_launch_argv(tmp_path / "plan.md"))
    launch = monitor_turn(
        world, task, "running", monitor_execution_argv=argv, **process()
    )
    world.cancel(task)
    epic, _phase, _ = world.epic(task)

    report = stop(task)

    assert [agent.key for agent in report.left_to_finish] == [launch]
    [late] = report.late_beads
    assert (late.bead_id, late.waits_for) == (epic, "SASE is creating an epic for it")
    assert leases == [] and show(world, epic).status is Status.OPEN


def test_a_look_that_missed_something_closes_nothing(
    world: CancelWorld, leases: list[str]
) -> None:
    task = world.task()
    unreadable = world.turn(task)
    world.cancel(task)
    epic, *_ = world.epic(task)
    (Path(unreadable) / "agent_meta.json").write_text("{", encoding="utf-8")
    report = stop(task)
    assert report.gaps and report.late_beads[0].waits_for
    assert leases == [] and show(world, epic).status is Status.OPEN


# --- What a person wants to keep ------------------------------------------------------------


@pytest.mark.parametrize(
    "evidence", ["works on a phase", "created it", "hijacked", "another machine"]
)
def test_an_epic_that_a_person_carried_on_with_stays_open(
    world: CancelWorld, process: LiveProcess, leases: list[str], evidence: str
) -> None:
    task = world.task()
    event = world.cancel(task)
    epic, phase, _ = world.epic(task)
    other, *_ = world.epic(task)
    known = {LAUNCH_BEAD_CLOSE_EVENT_FIELD: event}
    if evidence == "works on a phase":
        world.turn(phase, **known, **process(), **RUNNING)
    elif evidence == "created it":
        finish(world.turn(task, **known, created_epics=[{"bead_id": epic}]))
    elif evidence == "hijacked":
        finish(world.turn(phase), "hijacked")
    else:
        world.store.update(phase, assignee="somebody.elsewhere.agent")
        world.monkeypatch.setattr(
            "sase.core.agent_identity_facade.foreign_agent_owner_root",
            lambda name, _identity: "elsewhere" if "elsewhere" in name else None,
        )

    report = stop(task)

    assert not report.remaining and report.late_beads == ()
    assert show(world, epic).status is Status.OPEN
    # That says nothing about another epic.
    assert other in report.closed_beads


def test_a_planner_that_knew_only_an_earlier_cancel_wanted_nothing(
    world: CancelWorld, leases: list[str]
) -> None:
    task = world.task()
    known = {LAUNCH_BEAD_CLOSE_EVENT_FIELD: world.cancel(task)}
    planner = world.turn(task, **known)
    world.store.open(task)
    world.cancel(task)
    epic, *_ = world.epic(task)
    finish(planner)
    (Path(planner) / "agent_meta.json").write_text(
        (Path(planner) / "agent_meta.json")
        .read_text(encoding="utf-8")
        .replace("{", f'{{"created_epics": [{{"bead_id": "{epic}"}}], ', 1),
        encoding="utf-8",
    )
    assert epic in stop(task).closed_beads


@pytest.mark.parametrize("cancel", [{"origin": "agent"}, {"keep_agents": True}])
def test_a_cancel_that_stops_nobody_closes_nothing(
    world: CancelWorld, leases: list[str], cancel: dict[str, Any]
) -> None:
    task = world.task()
    world.cancel(task, **cancel)
    epic, *_ = world.epic(task)
    report = stop(task)
    assert not report.remaining and report.late_beads == ()
    assert leases == [] and show(world, epic).status is Status.OPEN


def test_with_too_little_time_it_is_left_for_later(
    world: CancelWorld, leases: list[str]
) -> None:
    task = world.task()
    world.cancel(task)
    epic, *_ = world.epic(task)
    report = stop(task, deadline=time.monotonic() + 5)
    assert report.cut_short == "there was not enough time to close late beads"
    assert [bead.bead_id for bead in report.late_beads] == [epic]
    assert report.remaining and leases == []


def test_an_epic_launch_that_holds_the_lock_goes_first(
    world: CancelWorld, leases: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(closing, "_LAUNCH_LOCK_SECONDS", 0.1)
    task = world.task()
    world.cancel(task)
    epic, *_ = world.epic(task)
    primary = writable_store_for_beads(Path(world.store.beads_dir))
    anchor = epic_launch_lock_anchor(primary.context.primary_checkout_dir)
    # The holder is known by a context variable, which the stop would inherit.
    launch = contextvars.Context()
    lock = epic_plan_launch_lock(anchor)
    assert launch.run(lock.__enter__)
    try:
        report = stop(task)
    finally:
        launch.run(lock.__exit__, None, None, None)
    [late] = report.late_beads
    assert late.waits_for == "SASE is creating an epic right now"
    assert show(world, epic).status is Status.OPEN
    assert not stop(task).remaining


# --- Through a leased store and its remote --------------------------------------------------


@pytest.fixture(name="late_epic")
def published_late_epic(
    synced_world: CancelWorld, synced: SyncedStore
) -> tuple[str, str]:
    """Return a canceled task and its late epic, which every store knows."""
    task = synced_world.task()
    synced_world.cancel(task)
    epic, *_ = synced_world.epic(task)
    synced.publish()
    return task, epic


def test_the_close_reaches_the_remote_and_not_the_readable_store(
    synced_world: CancelWorld, synced: SyncedStore, late_epic: tuple[str, str]
) -> None:
    task, epic = late_epic
    head = git(synced.readable, "rev-parse", "HEAD")

    report = stop(task)

    assert epic in report.closed_beads
    [close] = synced.closes(epic)
    assert close["origin"] == "host"
    assert git(synced.readable, "rev-parse", "HEAD") == head
    assert git(synced.readable, "status", "--porcelain") == ""

    # People read a store that has yet to be synced, and so does the report.
    [late] = report.late_beads
    assert late.waits_for == "this copy of the bead store has yet to be synced"
    assert report.remaining and look(task).remaining
    assert stop(task).closed_beads == ()

    synced.sync()
    done = stop(task)
    assert not done.remaining and done.late_beads == ()
    assert len(synced.closes(epic)) == 1 and len(synced.closes(task)) == 1


def test_a_close_that_could_not_be_published_is_published_later(
    synced: SyncedStore, late_epic: tuple[str, str]
) -> None:
    task, epic = late_epic
    hook = synced.remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho no room >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)

    report = stop(task)

    [late] = report.late_beads
    assert "could not be published" in (late.waits_for or "")
    assert epic in report.closed_beads
    assert report.remaining and synced.closes(epic) == []

    hook.unlink()
    assert stop(task).remaining  # Only the readable store is behind now.
    assert len(synced.closes(epic)) == 1
    synced.sync()
    assert not stop(task).remaining


def test_a_reopen_that_the_readable_store_missed_is_respected(
    synced: SyncedStore, late_epic: tuple[str, str], tmp_path: Path
) -> None:
    task, epic = late_epic
    elsewhere = clone_store(synced.remote, tmp_path / "elsewhere")
    with BeadProject(elsewhere, beads_dirname=BEADS_DIRNAME_ROOT) as store:
        store.open(task)
    git(elsewhere, "add", "-A")
    git(elsewhere, "commit", "-q", "-m", "reopen")
    git(elsewhere, "push", "-q")

    report = stop(task)

    assert report.closed_beads == () and synced.closes(epic) == []


def test_a_store_that_cannot_be_refreshed_is_not_written(
    synced: SyncedStore, late_epic: tuple[str, str]
) -> None:
    task, epic = late_epic
    away = synced.remote.with_name("away.git")
    synced.remote.rename(away)
    report = stop(task)
    away.rename(synced.remote)
    [late] = report.late_beads
    assert "it could not be closed" in (late.waits_for or "")
    assert report.closed_beads == ()
    assert git(synced.leased, "status", "--porcelain") == ""


@pytest.mark.parametrize(
    ("where", "call"),
    [
        ("sase.agent.bead_stop.closing._close", 1),
        # The first one commits what an earlier call may have left.
        ("sase.bead._sync_git_write.commit_bead_state", 2),
        ("sase.bead.sync.push_bead_work_launch", 1),
        ("sase.agent.bead_stop.stopping.close_late_beads", 1),
    ],
)
def test_a_crash_while_closing_is_made_up_for_by_the_next_call(
    synced: SyncedStore,
    late_epic: tuple[str, str],
    kill_after: Callable[..., None],
    where: str,
    call: int,
) -> None:
    task, epic = late_epic
    kill_after(where, lambda: stop(task), call=call)
    assert look(task).remaining

    stop(task)
    assert len(synced.closes(epic)) == 1
    synced.sync()
    report = stop(task)
    assert not report.remaining and not look(task).remaining
    assert len(synced.closes(epic)) == 1 and len(synced.closes(task)) == 1
