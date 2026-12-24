"""Saving a stopped turn's work before its workspace is given back."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from sase.agent.bead_stop import (
    finish_save,
    inspect_bead_agents,
    prepare_save,
    recheck_target,
    repair_saves,
    undo_save,
)
from sase.agent.bead_stop.report import BeadAgent
from sase.agent.bead_stop.saved_work import read_saved_work, saving
from sase.core.paths import sase_projects_dir
from sase.notifications import store as notifications
from sase.workspace_provider.retention_record import read_workspace_retention_record
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    claim,
    finish,
    live_process,  # noqa: F401 (registers the process fixture)
    update_meta,
    write_marker,
)
from tests._bead_stop_save_helpers import (
    WORKSPACE,
    MakeWorker,
    Worker,
    canceled_worker,  # noqa: F401 (registers the worker fixture)
    claims,
    git,
    kill,
    make_repo,
    project_file,
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
    write_baseline,
)


def reported(worker: Worker) -> BeadAgent:
    [agent] = [
        agent
        for agent in inspect_bead_agents(PROJECT, [worker.bead_id]).agents
        if agent.key == worker.turn
    ]
    return agent


def pinned(worker: Worker) -> bool:
    assert worker.claim is not None
    return worker.claim.pinned


# --- The ordinary stop -------------------------------------------------------


def test_every_repository_is_saved_before_the_workspace_is_given_back(
    worker: Worker, tmp_path: Path
) -> None:
    (worker.checkout / "tracked.txt").write_text("staged\n", encoding="utf-8")
    git(worker.checkout, "add", "tracked.txt")
    (worker.checkout / "tracked.txt").write_text("unstaged\n", encoding="utf-8")
    (worker.checkout / "new.txt").write_text("untracked\n", encoding="utf-8")
    (worker.linked / "linked.txt").write_text("linked\n", encoding="utf-8")
    (worker.sidecar / "plan.md").write_text("plan\n", encoding="utf-8")
    target = worker.target

    prepared = prepare_save(target)

    assert (prepared.ok, prepared.errors) == (True, ())
    assert {saved.repo for saved in prepared.saved} == {
        str(worker.checkout),
        str(worker.linked),
        str(worker.sidecar),
    }
    assert pinned(worker)
    # The turn is still the one that was found, so the stop can go on.
    again = recheck_target(target)
    assert again.status == "current" and again.target is not None
    assert again.target.verdict.kind == "stop"

    worker.die()
    done = finish_save(target.turn.identity)

    assert (done.ok, done.errors, done.retained_workspace) == (True, (), None)
    assert worker.claim is None
    assert not worker.occupant.exists()
    files = worker.restored(worker.checkout, tmp_path / "restored")
    assert files == {"tracked.txt": "unstaged\n", "new.txt": "untracked\n"}
    assert git(tmp_path / "restored", "show", ":tracked.txt") == "staged\n"
    assert worker.restored(worker.linked, tmp_path / "linked")["linked.txt"]
    assert worker.restored(worker.sidecar, tmp_path / "sidecar")["plan.md"]
    agent = reported(worker)
    assert (agent.state, agent.remaining) == ("ended", False)
    assert set(agent.saved) == set(done.saved)


def test_the_last_write_before_death_is_saved_too(
    worker: Worker, tmp_path: Path
) -> None:
    late = worker.checkout / "sase" / "repos" / "external" / "late"
    (worker.checkout / "tracked.txt").write_text("first\n", encoding="utf-8")
    first = prepare_save(worker.target)
    (worker.checkout / "tracked.txt").write_text("last\n", encoding="utf-8")
    make_repo(late)
    (late / "tracked.txt").write_text("late\n", encoding="utf-8")
    identity = worker.identity
    worker.die()

    done = finish_save(identity)

    assert done.ok and not done.errors
    assert first.saved[0].ref != done.saved[0].ref
    assert worker.restored(worker.checkout, tmp_path / "a")["tracked.txt"] == "last\n"
    assert worker.restored(late, tmp_path / "b")["tracked.txt"] == "late\n"


def test_an_unchanged_repository_is_not_captured_again(worker: Worker) -> None:
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    first = prepare_save(worker.target)
    assert prepare_save(worker.target).saved == first.saved
    identity = worker.identity
    worker.die()
    assert finish_save(identity).saved == first.saved


def test_a_snapshot_that_was_deleted_is_captured_again(
    worker: Worker, tmp_path: Path
) -> None:
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    [first] = prepare_save(worker.target).saved
    Path(first.ref).unlink()
    [second] = prepare_save(worker.target).saved
    assert second.ref != first.ref
    assert worker.restored(worker.checkout, tmp_path / "r")["tracked.txt"] == "work\n"


def test_nothing_unsaved_means_nothing_saved(worker: Worker) -> None:
    identity = worker.identity
    assert prepare_save(worker.target).saved == ()
    worker.die()
    assert finish_save(identity).saved == ()
    assert worker.claim is None


def test_saving_sends_no_notification(worker: Worker) -> None:
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    before = notifications.load_notifications()
    identity = worker.identity
    assert prepare_save(worker.target).saved
    worker.die()
    assert finish_save(identity).ok
    assert notifications.load_notifications() == before


# --- What could not be saved -------------------------------------------------


@pytest.fixture(name="unsavable")
def unsavable_worker(worker: Worker) -> Iterator[Worker]:
    """Return a worker whose linked repository cannot be read."""
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    (worker.linked / "tracked.txt").write_text("lost?\n", encoding="utf-8")
    head = worker.linked / ".git" / "HEAD"
    head.rename(head.with_name("HEAD.away"))
    yield worker


def test_a_failed_capture_keeps_the_workspace_and_the_other_snapshots(
    unsavable: Worker,
) -> None:
    worker = unsavable
    prepared = prepare_save(worker.target)
    # The stop goes on: the workspace is held whatever happens to the turn.
    assert prepared.ok
    assert [saved.repo for saved in prepared.saved] == [str(worker.checkout)]
    [error] = prepared.errors
    assert str(worker.linked) in error
    identity = worker.identity
    worker.die()

    done = finish_save(identity)

    assert done.ok and done.retained_workspace == WORKSPACE
    assert (done.saved, done.errors) == (prepared.saved, prepared.errors)
    assert pinned(worker)
    assert (worker.linked / "tracked.txt").read_text(encoding="utf-8") == "lost?\n"
    agent = reported(worker)
    assert (agent.remaining, agent.retained_workspace) == (False, WORKSPACE)
    assert agent.save_errors == done.errors
    # The workspace shows up where a person can release it.
    record = read_workspace_retention_record(worker.turn)
    assert record is not None and record.unresolved
    assert worker.bead_id in record.terminal_reason
    # It is settled now, so nothing tries again by itself.
    assert finish_save(identity) == done


def test_a_repository_that_can_be_read_again_is_saved_after_all(
    unsavable: Worker, tmp_path: Path
) -> None:
    worker = unsavable
    assert prepare_save(worker.target).errors
    head = worker.linked / ".git" / "HEAD"
    head.with_name("HEAD.away").rename(head)
    identity = worker.identity
    worker.die()
    assert finish_save(identity).errors == ()
    assert worker.claim is None
    assert worker.restored(worker.linked, tmp_path / "r")["tracked.txt"] == "lost?\n"


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("finalizer_baseline.json", None),
        ("finalizer_baseline.json", "{"),
        ("opened_linked_workspaces.json", "{"),
    ],
)
def test_unknown_repositories_keep_the_workspace(
    worker: Worker, name: str, content: str | None
) -> None:
    path = Path(worker.turn) / name
    if content is None:
        path.unlink()
    else:
        path.write_text(content, encoding="utf-8")
    identity = worker.identity
    prepared = prepare_save(worker.target)
    assert prepared.ok
    assert [name in error for error in prepared.errors] == [True]
    worker.die()
    assert finish_save(identity).retained_workspace == WORKSPACE


def test_a_missing_checkout_keeps_the_claim(worker: Worker, tmp_path: Path) -> None:
    worker.checkout.rename(tmp_path / "moved")
    identity = worker.identity
    prepared = prepare_save(worker.target)
    assert prepared.ok and "the checkout is missing" in prepared.errors[0]
    worker.die()
    assert finish_save(identity).retained_workspace == WORKSPACE


def test_an_unknown_checkout_keeps_the_claim(worker: Worker) -> None:
    identity = worker.identity
    update_meta(worker.turn, workspace_num=None)
    assert (
        "checkout of workspace #7 is unknown" in prepare_save(worker.target).errors[0]
    )
    worker.die()
    assert finish_save(identity).retained_workspace == WORKSPACE


def test_a_hold_that_cannot_be_recorded_stops_the_stop(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.turns.stop_hold.write_pending_retention_identity",
        lambda *_args, **_kwargs: None,
    )
    refused = prepare_save(worker.target)
    assert not refused.ok and "could not be recorded" in str(refused.reason)
    assert not pinned(worker)
    assert read_saved_work(worker.turn) is None


# --- Which repositories count ------------------------------------------------


def test_only_the_turns_own_repositories_are_saved(
    worker: Worker, tmp_path: Path, world: CancelWorld
) -> None:
    def dirty(path: Path) -> Path:
        repo = make_repo(path)
        (repo / "tracked.txt").write_text("work\n", encoding="utf-8")
        return repo

    opened = dirty(tmp_path / "elsewhere" / "opened")
    archive = dirty(sase_projects_dir() / PROJECT / "repos" / "agents")
    persons = dirty(tmp_path / "persons" / "primary")
    other_workspace = dirty(tmp_path / "workspaces" / "proj_8")
    write_marker(
        str(other_workspace),
        ".sase/checkout.json",
        {"project_name": PROJECT, "project_key": PROJECT, "workspace_num": 8},
    )
    unrecorded = dirty(worker.checkout / "sase" / "repos" / "external" / "unrecorded")
    write_baseline(worker.turn, worker.checkout, archive, persons)
    write_marker(
        worker.turn,
        "opened_linked_workspaces.json",
        {
            "linked_repos": [
                {"name": repo.name, "workspace_dir": str(repo), "kind": "external"}
                for repo in (opened, archive, other_workspace)
            ]
        },
    )
    prepared = prepare_save(worker.target)
    assert prepared.errors == ()
    assert {saved.repo for saved in prepared.saved} == {str(opened), str(unrecorded)}


def test_a_directory_that_should_be_a_repository_is_an_error(worker: Worker) -> None:
    git_dir = worker.sidecar / ".git"
    git_dir.rename(worker.checkout.parent / "stray-git")
    [error] = prepare_save(worker.target).errors
    assert error.startswith(str(worker.sidecar))


# --- Turns without a workspace of their own ----------------------------------


def test_a_turn_without_a_claim_is_left_as_it_is(
    world: CancelWorld, process: LiveProcess, make_worker: MakeWorker
) -> None:
    worker = make_worker()
    path = Path(project_file())
    path.write_text("NAME: proj\n", encoding="utf-8")
    identity = worker.identity
    assert identity.claim is None
    before = sorted(Path(worker.turn).rglob("*"))
    assert prepare_save(worker.target).ok
    worker.die()
    assert finish_save(identity).ok and undo_save(identity).ok
    assert claims() == []
    assert sorted(Path(worker.turn).rglob("*")) == before


def test_a_waiting_turn_only_gives_its_placeholder_back(
    world: CancelWorld, process: LiveProcess, tmp_path: Path
) -> None:
    persons = make_repo(tmp_path / "primary")
    (persons / "tracked.txt").write_text("not the agent's\n", encoding="utf-8")
    task, waiter = world.task(), process()
    turn = world.turn(task, **waiter, workspace_dir=str(persons), workspace_num=0)
    write_baseline(turn, persons)
    write_marker(turn, "waiting.json", {})
    claim(turn, 0, waiter["pid"])
    world.cancel(task)
    worker = Worker(task, turn, waiter["pid"], persons, persons, persons)
    identity = worker.identity
    prepared = prepare_save(worker.target)
    assert prepared.ok and prepared.saved == prepared.errors == ()
    worker.die()
    # Its wait was not withdrawn yet, so something could still start it.
    assert finish_save(identity).reason == "it has not ended yet"
    assert len(claims()) == 1
    (Path(turn) / "waiting.json").unlink()
    assert finish_save(identity).ok
    assert claims() == []


# --- Who owns the workspace --------------------------------------------------


def replace_claim(worker: Worker, **changes: object) -> None:
    current = worker.claim
    assert current is not None
    path = Path(project_file())
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            current.to_line(),
            replace(current, suffix_fields=(), **changes).to_line(),  # type: ignore[arg-type]
        ),
        encoding="utf-8",
    )


OTHER_OWNERS: list[dict[str, object]] = [
    {"pid": 1},
    {"workflow": "ace-monitor"},
    {"cl_name": "other"},
    {"artifacts_timestamp": "20261223130000"},
]


@pytest.mark.parametrize("changes", OTHER_OWNERS)
def test_a_claim_that_changed_hands_is_not_held(
    worker: Worker, changes: dict[str, object]
) -> None:
    target = worker.target
    replace_claim(worker, **changes)
    before = Path(project_file()).read_text(encoding="utf-8")
    refused = prepare_save(target)
    assert not refused.ok and "changed hands" in str(refused.reason)
    assert Path(project_file()).read_text(encoding="utf-8") == before
    assert read_saved_work(worker.turn) is None


@pytest.mark.parametrize("changes", OTHER_OWNERS)
def test_a_replacement_owner_keeps_its_claim_and_its_files(
    worker: Worker, changes: dict[str, object]
) -> None:
    (worker.checkout / "tracked.txt").write_text("mine\n", encoding="utf-8")
    identity = worker.identity
    prepared = prepare_save(worker.target)
    worker.die()
    replace_claim(worker, pinned=False, **changes)
    (worker.checkout / "tracked.txt").write_text("theirs\n", encoding="utf-8")
    before = Path(project_file()).read_text(encoding="utf-8")

    done = finish_save(identity)

    assert done.ok
    # Their files are neither read nor blamed on this turn.
    assert done.saved == prepared.saved
    [error] = done.errors
    assert "workspace #7 was given away before its last changes" in error
    assert Path(project_file()).read_text(encoding="utf-8") == before
    assert worker.occupant.exists()


def test_unreadable_claims_prove_nothing(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = worker.identity
    prepare_save(worker.target)
    worker.die()
    path = Path(project_file())
    path.rename(path.with_suffix(".away"))
    assert not finish_save(identity).ok
    path.with_suffix(".away").rename(path)
    assert finish_save(identity).ok
    assert worker.claim is None


def test_a_claim_of_an_earlier_turn_of_the_process_is_saved_with_the_last(
    world: CancelWorld, worker: Worker, tmp_path: Path
) -> None:
    """A session that carries on in one process keeps its first turn's claim."""
    first = worker.turn
    meta = json.loads((Path(first) / "agent_meta.json").read_text(encoding="utf-8"))
    del meta["launch_bead_id"]
    finish(first)
    second = world.turn(worker.bead_id, **meta)
    write_baseline(second, worker.checkout)
    worker.turn = second
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    identity = worker.identity
    assert identity.claim is not None and identity.claim[4] == Path(first).name

    assert prepare_save(worker.target).ok
    worker.die()
    # Another process has to find the claim again without the live PID.
    assert worker.identity == identity
    assert reported(worker).state == "cleanup"
    remaining = inspect_bead_agents(PROJECT, [worker.bead_id])
    assert [agent.key for agent in remaining.agents if agent.remaining] == [second]
    assert finish_save(identity).ok
    assert worker.claim is None
    assert not inspect_bead_agents(PROJECT, [worker.bead_id]).remaining


# --- Something still runs ----------------------------------------------------


def test_a_live_turn_is_never_finished(worker: Worker) -> None:
    prepare_save(worker.target)
    result = finish_save(worker.identity)
    assert not result.ok and result.survivor_pids == (worker.pid,)
    assert pinned(worker)


def test_a_surviving_child_keeps_the_workspace(
    worker: Worker, process: LiveProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The search covers the whole machine, so other runs must not share the key.
    key = f"scratch-{uuid.uuid4().hex}"
    monkeypatch.setenv("SASE_LAUNCH_SCRATCH_KEY", key)
    child = process()["pid"]
    monkeypatch.delenv("SASE_LAUNCH_SCRATCH_KEY")
    update_meta(worker.turn, launch_scratch_key=key)
    identity = worker.identity
    prepare_save(worker.target)
    worker.die()
    result = finish_save(identity)
    assert not result.ok and result.survivor_pids == (child,)
    assert pinned(worker)
    (worker.checkout / "late.txt").write_text("by the child\n", encoding="utf-8")
    kill(child)
    done = finish_save(identity)
    assert done.ok and [saved.repo for saved in done.saved] == [str(worker.checkout)]


def test_two_calls_do_not_save_the_same_turn_at_once(worker: Worker) -> None:
    target = worker.target
    with saving(worker.turn):
        assert "another call" in str(prepare_save(target).reason)
    assert not pinned(worker)
    assert prepare_save(target).ok
    with saving(worker.turn):
        assert not finish_save(target.turn.identity).ok
        assert not undo_save(target.turn.identity).ok
    assert pinned(worker)


# --- The turn may go on ------------------------------------------------------


def test_undo_leaves_the_turn_as_it_was(worker: Worker) -> None:
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    before = Path(project_file()).read_text(encoding="utf-8")
    agent = reported(worker)
    prepare_save(worker.target)
    assert undo_save(worker.identity).ok
    assert Path(project_file()).read_text(encoding="utf-8") == before
    assert reported(worker) == agent
    assert undo_save(worker.identity).ok


@pytest.mark.parametrize("attempts", [1, 2])
def test_an_earlier_pin_survives_both_ways_out(
    make_worker: MakeWorker, attempts: int
) -> None:
    worker = make_worker(pinned=True)
    identity = worker.identity
    for _ in range(attempts):
        prepare_save(worker.target)
    assert undo_save(identity).ok
    assert pinned(worker)
    for _ in range(attempts):
        prepare_save(worker.target)
    worker.die()
    assert finish_save(identity).retained_workspace == WORKSPACE
    assert pinned(worker)


def test_undo_after_the_turn_ended_leaves_it_to_finish(worker: Worker) -> None:
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    identity = worker.identity
    prepare_save(worker.target)
    worker.die()
    result = undo_save(identity)
    assert not result.ok and result.saved
    assert pinned(worker)
    assert finish_save(identity).ok
    assert worker.claim is None


def test_a_hijacked_turn_keeps_its_workspace(worker: Worker) -> None:
    identity = worker.identity
    prepare_save(worker.target)
    write_marker(worker.turn, ".sase_user_kill_pending", {"mode": "hijack"})
    worker.die()
    assert finish_save(identity).retained_workspace == WORKSPACE
    assert pinned(worker)


def test_only_a_cancel_that_still_covers_the_turn_prepares_it(
    worker: Worker,
) -> None:
    update_meta(worker.turn, lifecycle_phase="finalizing")
    assert not prepare_save(worker.target).ok
    assert not pinned(worker)


# --- Repair ------------------------------------------------------------------


def test_repair_finishes_what_a_reopened_bead_no_longer_finds(
    worker: Worker, world: CancelWorld, tmp_path: Path
) -> None:
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    prepare_save(worker.target)
    assert not repair_saves(PROJECT)[worker.turn].ok  # It still runs.
    worker.die()
    world.store.open(worker.bead_id)
    assert inspect_bead_agents(PROJECT, [worker.bead_id]).agents == ()
    repaired = repair_saves(PROJECT)
    assert list(repaired) == [worker.turn]
    assert repaired[worker.turn].ok and repaired[worker.turn].saved
    assert worker.claim is None
    assert repair_saves(PROJECT) == {}


def test_repair_leaves_other_claims_alone(
    worker: Worker, world: CancelWorld, process: LiveProcess
) -> None:
    other = process()
    turn = world.turn(None, **other, **RUNNING)
    claim(turn, 8, other["pid"], pinned=True)
    kill(other["pid"])
    before = Path(project_file()).read_text(encoding="utf-8")
    assert repair_saves(PROJECT) == {}
    assert Path(project_file()).read_text(encoding="utf-8") == before
