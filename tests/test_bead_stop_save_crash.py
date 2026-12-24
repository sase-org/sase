"""A save that is killed between any two of its steps can be finished later.

Each test lets a step fail right after it took effect, throws away everything
in memory, and goes on from what is on disk.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import (
    finish_save,
    inspect_bead_agents,
    prepare_save,
    repair_saves,
    undo_save,
)
from sase.agent.bead_stop.targets import TurnTarget
from sase.ace.scheduler.stale_running_sweep import cleanup_stale_running_entries
from sase.workspace_provider import repo_snapshot
from tests._bead_cancel_helpers import (
    PROJECT,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    live_process,  # noqa: F401 (registers the process fixture)
)
from tests._bead_stop_save_helpers import (
    Worker,
    canceled_worker,  # noqa: F401 (registers the worker fixture)
    project_file,
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
)

PRESERVE = "sase.agent.bead_stop.preserve"
HOLD = "sase.turns.stop_hold"
RETENTION = "sase.turns.workspace_retention"


class Killed(BaseException):
    """The process died here. Not an ``Exception``, so nothing recovers."""


@pytest.fixture(name="kill_after")
def kill_after_call(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Return a function that lets a call take effect and then kills."""

    def arrange(where: str, step: Callable[[], object], *, call: int = 1) -> None:
        module, name = where.rsplit(".", 1)
        real = getattr(__import__(module, fromlist=[name]), name)
        calls = 0

        def dies(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            result = real(*args, **kwargs)
            calls += 1
            if calls == call:
                raise Killed
            return result

        with monkeypatch.context() as patched:
            patched.setattr(where, dies)
            with pytest.raises(Killed):
                step()

    return arrange


@pytest.fixture(name="busy")
def worker_with_work(worker: Worker) -> Worker:
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    (worker.linked / "tracked.txt").write_text("linked\n", encoding="utf-8")
    return worker


def assert_saved_and_released(worker: Worker, tmp_path: Path) -> None:
    assert worker.restored(worker.checkout, tmp_path / "a")["tracked.txt"] == "last\n"
    assert worker.restored(worker.linked, tmp_path / "b")["tracked.txt"] == "linked\n"
    assert worker.claim is None
    report = inspect_bead_agents(PROJECT, [worker.bead_id])
    assert not report.remaining
    assert repair_saves(PROJECT) == {}


PREPARE_STEPS = [
    (f"{PRESERVE}.write_saved_work", 1),
    (f"{HOLD}.write_pending_retention_identity", 1),
    (f"{HOLD}.hold_workspace_claim", 1),
    (f"{PRESERVE}.place_stop_hold", 1),
    # After the first repository's snapshot was recorded.
    (f"{PRESERVE}.write_saved_work", 2),
    (f"{PRESERVE}.write_saved_work", 4),
]


@pytest.mark.parametrize(("where", "call"), PREPARE_STEPS)
def test_a_crash_while_preparing_can_be_repeated(
    busy: Worker,
    kill_after: Callable[..., None],
    tmp_path: Path,
    where: str,
    call: int,
) -> None:
    target: TurnTarget = busy.target
    kill_after(where, lambda: prepare_save(target), call=call)
    assert prepare_save(busy.target).ok
    (busy.checkout / "tracked.txt").write_text("last\n", encoding="utf-8")
    identity = busy.identity
    busy.die()
    assert finish_save(identity).ok
    assert_saved_and_released(busy, tmp_path)


@pytest.mark.parametrize(("where", "call"), PREPARE_STEPS)
def test_a_crash_while_preparing_can_be_undone(
    busy: Worker, kill_after: Callable[..., None], where: str, call: int
) -> None:
    before = Path(project_file()).read_text(encoding="utf-8")
    target = busy.target
    kill_after(where, lambda: prepare_save(target), call=call)
    # A second attempt must not take the first one's pin for an earlier pin.
    assert prepare_save(busy.target).ok
    assert undo_save(busy.identity).ok
    assert Path(project_file()).read_text(encoding="utf-8") == before


@pytest.mark.parametrize(("where", "call"), PREPARE_STEPS)
def test_a_turn_that_dies_after_a_crash_while_preparing_is_finished(
    busy: Worker,
    kill_after: Callable[..., None],
    tmp_path: Path,
    where: str,
    call: int,
) -> None:
    target = busy.target
    kill_after(where, lambda: prepare_save(target), call=call)
    (busy.checkout / "tracked.txt").write_text("last\n", encoding="utf-8")
    identity = busy.identity
    busy.die()
    assert inspect_bead_agents(PROJECT, [busy.bead_id]).remaining
    assert finish_save(identity).ok
    assert_saved_and_released(busy, tmp_path)


@pytest.mark.parametrize(
    "where",
    [f"{HOLD}.unpin_workspace_claim", f"{PRESERVE}.lift_stop_hold"],
)
def test_a_crash_while_undoing_can_be_repeated(
    busy: Worker, kill_after: Callable[..., None], where: str
) -> None:
    before = Path(project_file()).read_text(encoding="utf-8")
    prepare_save(busy.target)
    identity = busy.identity
    kill_after(where, lambda: undo_save(identity))
    assert undo_save(busy.identity).ok
    assert Path(project_file()).read_text(encoding="utf-8") == before


FINISH_STEPS = [
    (f"{PRESERVE}.place_stop_hold", 1),
    (f"{PRESERVE}.write_saved_work", 1),
    # The final record is written, but the workspace is still held.
    (f"{PRESERVE}.write_saved_work", 3),
    # The workspace is given back, but the hold is still recorded.
    (f"{RETENTION}.settle_saved_workspace", 1),
    (f"{PRESERVE}.end_stop_hold", 1),
]


@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize(("where", "call"), FINISH_STEPS)
def test_a_crash_while_finishing_can_be_repeated(
    busy: Worker,
    kill_after: Callable[..., None],
    tmp_path: Path,
    where: str,
    call: int,
    repair: bool,
) -> None:
    prepare_save(busy.target)
    (busy.checkout / "tracked.txt").write_text("last\n", encoding="utf-8")
    identity = busy.identity
    busy.die()
    kill_after(where, lambda: finish_save(identity), call=call)
    if busy.claim is not None:
        # The next pass still sees that something is left to do.
        assert inspect_bead_agents(PROJECT, [busy.bead_id]).remaining
        assert cleanup_stale_running_entries() == 0
    if repair:
        assert all(result.ok for result in repair_saves(PROJECT).values())
    else:
        assert finish_save(identity).ok
    assert_saved_and_released(busy, tmp_path)


def test_a_crash_after_the_workspace_was_kept_does_not_free_it(
    busy: Worker, kill_after: Callable[..., None]
) -> None:
    head = busy.linked / ".git" / "HEAD"
    head.rename(head.with_name("HEAD.away"))
    prepare_save(busy.target)
    identity = busy.identity
    busy.die()
    kill_after(f"{RETENTION}.settle_saved_workspace", lambda: finish_save(identity))
    done = finish_save(identity)
    assert done.ok and done.errors
    assert busy.claim is not None and busy.claim.pinned


def test_a_save_that_died_before_its_hold_is_held_while_it_finishes(
    busy: Worker, kill_after: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    target = busy.target
    kill_after(f"{PRESERVE}.write_saved_work", lambda: prepare_save(target))
    identity = busy.identity
    busy.die()
    assert busy.claim is not None and not busy.claim.pinned
    real = repo_snapshot.refresh_repo_snapshot
    held = []

    def capture(*args: Any, **kwargs: Any) -> Any:
        held.append(busy.claim is not None and busy.claim.pinned)
        assert cleanup_stale_running_entries() == 0
        return real(*args, **kwargs)

    monkeypatch.setattr(repo_snapshot, "refresh_repo_snapshot", capture)
    assert finish_save(identity).ok
    assert held and all(held)


def test_the_stale_sweep_waits_for_a_save_that_nobody_finished(busy: Worker) -> None:
    prepare_save(busy.target)
    busy.die()
    assert cleanup_stale_running_entries() == 0
    assert busy.claim is not None
    repair_saves(PROJECT)
    assert busy.claim is None
