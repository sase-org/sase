"""A call that dies anywhere is made up for by the next one.

The first call dies right after one step took effect. The second one knows only
what is on disk.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent import user_kill
from sase.agent.bead_stop import inspect_bead_agents, stop_bead_agents
from sase.ace.scheduler.stale_running_sweep import cleanup_stale_running_entries
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_queue_helpers import QueuedLaunch, bead_unit
from tests._bead_stop_helpers import (
    live_process,  # noqa: F401 (registers the process fixture)
)
from tests._bead_stop_pass_helpers import (
    MakeMember,
    member_factory,  # noqa: F401 (registers the make_member fixture)
)
from tests._bead_stop_save_helpers import (
    claims,
    kill_after_call,  # noqa: F401 (registers the kill_after fixture)
)

STOP = "sase.agent.bead_stop"
STEPS = [
    (f"{STOP}.preserve.write_saved_work", 1),
    ("sase.turns.stop_hold.write_pending_retention_identity", 1),
    ("sase.turns.stop_hold.hold_workspace_claim", 1),
    (f"{STOP}.preserve.place_stop_hold", 1),
    (f"{STOP}.runners.prepare_save", 1),
    ("sase.agent.user_kill.request_user_kill", 1),
    (f"{STOP}.runners._signal", 1),
    (f"{STOP}.runners._await_exit", 1),
    (f"{STOP}.runners.record_stopped", 1),
    ("sase.turns.workspace_retention.settle_saved_workspace", 1),
    (f"{STOP}.preserve.end_stop_hold", 1),
    (f"{STOP}.runners.finish_save", 1),
    # The first agent is over, and the second one was never looked at.
    (f"{STOP}.stopping.stop_runner", 1),
    (f"{STOP}.stopping.stop_runner", 2),
    (f"{STOP}.stopping.cancel_launch", 1),
]


@pytest.fixture(autouse=True)
def short_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(user_kill, "DEFAULT_TERMINATE_GRACE_SECONDS", 1.0)


@pytest.mark.parametrize(("where", "call"), STEPS)
def test_the_next_call_finishes_what_a_dead_one_began(
    world: CancelWorld,
    make_member: MakeMember,
    kill_after: Callable[..., None],
    tmp_path: Path,
    where: str,
    call: int,
) -> None:
    task = world.task()
    members = [make_member(task) for _ in range(2)]
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),))
    queue.admit()
    world.cancel(task)

    kill_after(
        where, lambda: stop_bead_agents(PROJECT, [task], max_workers=1), call=call
    )
    assert cleanup_stale_running_entries() == 0

    report = stop_bead_agents(PROJECT, [task])

    assert not report.remaining and not report.gaps
    assert len(report.stopped) == 3
    for number, member in enumerate(members):
        assert not member.alive
        done = read_json(member.turn, "done.json")
        assert done["outcome"] == "stopped" and task in done["stop_reason"]
        restored = member.restored(tmp_path / f"restored-{number}")
        assert restored == f"work {member.workspace}\n"
    assert claims() == []
    assert [entry["phase"] for entry in queue.journal()].count("cancelled") == 1
    assert queue.dispatched == []
    assert not inspect_bead_agents(PROJECT, [task]).remaining


@pytest.mark.parametrize(("where", "call"), STEPS[:12])
def test_a_reopen_after_a_crash_keeps_no_pin_and_loses_no_work(
    world: CancelWorld,
    make_member: MakeMember,
    kill_after: Callable[..., None],
    tmp_path: Path,
    where: str,
    call: int,
) -> None:
    task = world.task()
    member = make_member(task)
    world.cancel(task)
    kill_after(where, lambda: stop_bead_agents(PROJECT, [task]), call=call)
    world.store.open(task)

    report: Any = stop_bead_agents(PROJECT, [task])

    assert not report.remaining
    if member.alive:
        # Nobody had told it to stop, so it goes on as if nothing had happened.
        assert not (Path(member.turn) / "done.json").exists()
        [claim] = claims()
        assert not claim.pinned and claim.pid == member.pid
    else:
        assert claims() == []
        assert read_json(member.turn, "done.json")["outcome"] == "stopped"
        assert member.restored(tmp_path / "restored") == f"work {member.workspace}\n"
