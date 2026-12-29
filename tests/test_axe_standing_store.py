"""The scheduler publishes a standing task's run through a leased clone."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.axe import standing_store
from sase.axe.standing_store import StandingStoreError, leased_standing_store
from sase.bead.model import Issue, IssueType
from sase.core.bead_read_facade import run_page, show
from tests._bead_cancel_helpers import PROJECT, CancelWorld
from tests._bead_stop_pass_helpers import (
    SyncedStore,
    clone_store,
    git,
    lease_store,
    synced_cancel_world,  # noqa: F401 (registers the synced_world fixture)
    synced_store,  # noqa: F401 (registers the synced fixture)
)


@pytest.fixture(name="task")
def published_task(synced_world: CancelWorld, synced: SyncedStore) -> Issue:
    task = synced_world.store.create(
        "Files stay within 700 lines",
        IssueType.TASK,
        size="small",
        task_type="standing",
        external_ref="standing:file-size",
        creation_reason="Test the scheduler",
    )
    synced.publish()
    return task


def request(task: Issue) -> dict[str, Any]:
    return {
        "standing_id": task.id,
        "external_ref": "job-run:daily/files/1",
        "title": "Split large.py",
        "size": "small",
        "item": "large.py",
        "evidence": "900 lines",
    }


def record(task: Issue) -> Issue:
    with leased_standing_store(PROJECT, holder="test") as store:
        return store.record_run(request(task))


def published(synced: SyncedStore, task: Issue) -> tuple[list[str], list[str]]:
    """Return the runs that reached the remote, and what the task depends on."""
    synced.sync()
    held = show(synced.readable, task.id).dependencies
    runs = run_page(synced.readable, task.id)[1]
    return [run.id for run in runs], [item.depends_on_id for item in held]


def test_a_recorded_run_and_its_hold_reach_the_remote(
    synced: SyncedStore, task: Issue
) -> None:
    head = git(synced.readable, "rev-parse", "HEAD")
    run = record(task)
    assert git(synced.readable, "rev-parse", "HEAD") == head
    assert git(synced.leased, "status", "--porcelain") == ""
    assert record(task).id == run.id
    assert published(synced, task) == ([run.id], [run.id])


def test_a_run_that_publishing_renumbers_is_held_by_its_new_id(
    synced_world: CancelWorld,
    synced: SyncedStore,
    task: Issue,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    facade = standing_store.bead_mutation_facade
    start = facade.start_standing_run
    recorded: list[str] = []

    def start_while_a_person_writes(*args: Any) -> Any:
        started = start(*args)
        if not recorded:
            recorded.append(started[0].id)
            assert synced_world.task() == started[0].id
            synced.publish()
        return started

    monkeypatch.setattr(facade, "start_standing_run", start_while_a_person_writes)
    run = record(task)
    assert run.id not in recorded
    assert published(synced, task) == ([run.id], [run.id])


def test_an_unpublished_run_is_found_from_another_clone(
    synced: SyncedStore, task: Issue, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = synced.remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho no room >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    with pytest.raises(StandingStoreError, match="could not be published"):
        record(task)
    assert published(synced, task) == ([], [])

    hook.unlink()
    standing_store.publish_store(synced.leased)
    lease_store(monkeypatch, clone_store(synced.remote, tmp_path / "other"))
    run = record(task)
    assert published(synced, task) == ([run.id], [run.id])


def test_a_run_that_never_started_is_settled_once(
    synced: SyncedStore, task: Issue
) -> None:
    run = record(task)
    for _ in range(2):
        with leased_standing_store(PROJECT, holder="test") as store:
            store.settle_unstarted(
                run.external_ref, job="daily/files", reason="no workspace is free"
            )
    assert published(synced, task) == ([run.id], [])
    settled = show(synced.readable, run.id)
    assert settled.task_type_fields["verdict"] == "interrupted"
    assert len(synced.closes(run.id)) == 1
