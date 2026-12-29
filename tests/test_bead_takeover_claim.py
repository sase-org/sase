"""The runner asks again before it takes another agent's bead."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.bead_stop.locks import lock_beads
from sase.agent.bead_stop.scope import load_bead_scope
from sase.agent.bead_takeover import (
    BeadTakeoverPermission,
    BeadTakeoverRefusedError,
)
from sase.agent.running_bead_claim import claim_bead_for_running_agent
from sase.axe.run_agent_runner_launch import _promote_bead_claim
from sase.bead._sync_publication import PushOutcome
from sase.bead.model import Issue, Status
from tests._bead_cancel_helpers import PROJECT
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    index_turns,
    live_process,  # noqa: F401 (registers the process fixture)
    write_marker,
)
from tests._bead_takeover_helpers import (
    TakeoverWorld,
    note_texts,
    takeover_world,  # noqa: F401 (registers the world fixture)
)


def _dead_agents_bead(world: TakeoverWorld) -> tuple[str, BeadTakeoverPermission]:
    world.ended_turn("old")
    bead = world.held_bead("old")
    permission = world.launch(bead)
    assert permission is not None
    return bead, permission


def test_a_takeover_is_published_with_a_note_about_both_agents(
    world: TakeoverWorld,
) -> None:
    turn = world.ended_turn("old")
    write_marker(
        turn,
        "diagnostics/workspace_retention.json",
        {
            "kind": "terminal_workspace_retention",
            "disposition": "retain",
            "workspace_dir": "/workspace/7",
        },
    )
    bead = world.held_bead("old")
    permission = world.launch(bead)

    issue = world.claim(bead, permission=permission)

    assert (issue.status, issue.assignee) == (Status.IN_PROGRESS, "newcomer")
    seen = world.published(bead)
    assert (seen.status, seen.assignee) == (Status.IN_PROGRESS, "newcomer")
    [note] = note_texts(seen)
    assert note.startswith("BEAD TAKEOVER: newcomer took this bead over from old (")
    assert "/workspace/7" in note


def test_two_launches_at_once_start_exactly_one_agent(world: TakeoverWorld) -> None:
    bead, permission = _dead_agents_bead(world)
    assert world.launch(bead, "other") == permission
    outcomes: dict[str, Issue | BaseException] = {}
    ready = threading.Barrier(2)

    def start(name: str, workspace: int) -> None:
        ready.wait()
        try:
            outcomes[name] = world.claim(
                bead, name, workspace=workspace, permission=permission
            )
        except BaseException as exc:  # noqa: BLE001 - the test looks at it.
            outcomes[name] = exc

    threads = [
        threading.Thread(target=start, args=("newcomer", 2)),
        threading.Thread(target=start, args=("other", 3)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    [winner] = [name for name, found in outcomes.items() if isinstance(found, Issue)]
    [refused] = [found for found in outcomes.values() if not isinstance(found, Issue)]
    assert isinstance(refused, BeadTakeoverRefusedError), refused
    assert winner in str(refused)
    assert world.published(bead).assignee == winner


def test_a_takeover_that_was_not_published_still_counts_on_this_machine(
    world: TakeoverWorld,
) -> None:
    bead, permission = _dead_agents_bead(world)
    offline = PushOutcome(pushed=False, skipped_no_remote=False, error="offline")
    with patch("sase.bead.sync.publish_bead_claim", return_value=offline):
        world.claim(bead, permission=permission)
    assert world.published(bead).assignee == "old"

    with pytest.raises(BeadTakeoverRefusedError, match="newcomer"):
        world.claim(bead, "other", workspace=3, permission=permission)
    assert "newcomer" in world.refused(bead, "other")
    # The earlier agent does not get it back either.
    with pytest.raises(RuntimeError, match="assigned to 'newcomer'"):
        world.claim(bead, "old", workspace=4)


def test_an_automatic_restart_after_a_takeover_is_refused(
    world: TakeoverWorld,
) -> None:
    bead, permission = _dead_agents_bead(world)
    # The workspace of the old agent still shows the bead as its own.
    assert world.claim(bead, "old", workspace=3).assignee == "old"
    world.claim(bead, permission=permission)

    with pytest.raises(RuntimeError, match="assigned to 'newcomer'"):
        world.claim(bead, "old", workspace=3)
    assert world.published(bead).assignee == "newcomer"


def test_without_a_permission_a_dead_agents_bead_stays_its_own(
    world: TakeoverWorld,
) -> None:
    bead, _permission = _dead_agents_bead(world)

    with pytest.raises(RuntimeError, match="already in_progress"):
        world.claim(bead)


def test_the_earlier_agent_coming_back_before_the_claim_keeps_the_bead(
    world: TakeoverWorld, process: LiveProcess
) -> None:
    bead, permission = _dead_agents_bead(world)
    world.turn(name="old", **RUNNING, **process())
    index_turns()

    with pytest.raises(BeadTakeoverRefusedError, match="old is working on it"):
        world.claim(bead, permission=permission)
    assert world.published(bead).assignee == "old"


def test_a_bead_that_went_to_a_third_agent_is_not_taken_from_it(
    world: TakeoverWorld,
) -> None:
    bead, permission = _dead_agents_bead(world)
    world.ended_turn("third")
    world.store.update(bead, assignee="third")
    world.publish()

    with pytest.raises(BeadTakeoverRefusedError, match="went from old to third"):
        world.claim(bead, permission=permission)


def test_a_bead_that_was_closed_before_the_claim_is_not_started(
    world: TakeoverWorld,
) -> None:
    bead, permission = _dead_agents_bead(world)
    world.store.close([bead])
    world.publish()

    with pytest.raises(BeadTakeoverRefusedError, match="already closed"):
        world.claim(bead, permission=permission)


def test_a_bead_that_was_released_before_the_claim_is_simply_claimed(
    world: TakeoverWorld,
) -> None:
    bead, permission = _dead_agents_bead(world)
    world.store.open(bead)
    world.publish()

    assert world.claim(bead, permission=permission).assignee == "newcomer"
    assert note_texts(world.published(bead)) == []


def test_a_runner_that_boots_again_keeps_the_bead_it_took(
    world: TakeoverWorld,
) -> None:
    bead, permission = _dead_agents_bead(world)
    world.claim(bead, permission=permission)

    assert world.claim(bead, permission=permission).assignee == "newcomer"
    assert len(note_texts(world.published(bead))) == 1


def test_an_unfinished_close_is_refused_without_a_launch_check(
    world: TakeoverWorld,
) -> None:
    bead = world.failed_close("old")

    with pytest.raises(BeadTakeoverRefusedError, match="could not be"):
        world.claim(bead)
    # The session that owns the unfinished work may go on with it.
    recovered = world.claim(bead, "old--2", session_owner="old")
    assert (recovered.status, recovered.assignee) == (Status.IN_PROGRESS, "old")
    assert recovered.completion_failure is None


def test_a_claim_waits_for_a_cancel_of_the_same_bead(world: TakeoverWorld) -> None:
    bead, permission = _dead_agents_bead(world)
    scope = load_bead_scope(PROJECT, [bead], descend=False)
    locks = lock_beads(scope, [bead], timeout=0)
    assert locks is not None
    world.monkeypatch.setattr("sase.axe.run_agent_runner_bead._BEAD_LOCK_SECONDS", 0.1)
    try:
        with pytest.raises(BeadTakeoverRefusedError, match="is busy with it"):
            world.claim(bead, permission=permission)
    finally:
        locks.release()

    assert world.claim(bead, permission=permission).assignee == "newcomer"


def test_the_new_agent_reads_whose_bead_it_has(world: TakeoverWorld) -> None:
    bead, permission = _dead_agents_bead(world)
    checkout = world.root / "repo_2"
    checkout.mkdir()
    artifacts = Path(world.turn(name="newcomer"))
    for name, value in permission.env().items():
        world.monkeypatch.setenv(name, value)
    state: Any = SimpleNamespace(
        agent_name="newcomer",
        project_name=PROJECT,
        workspace_dir=str(checkout),
        workspace_num=2,
        artifacts_dir=str(artifacts),
        artifacts_timestamp="run-2",
        prompt="Do the work.",
        held_bead_claim=None,
    )
    bootstrap: Any = SimpleNamespace(
        info=SimpleNamespace(bead_id=bead),
        force_reuse_bead_association=None,
        agent_meta={},
    )

    _promote_bead_claim(state, bootstrap)

    assert state.prompt.startswith(
        f"Host notice: you have taken bead `{bead}` over from `old`"
    )
    assert state.prompt.endswith("\n\nDo the work.")
    assert json.loads((artifacts / "agent_meta.json").read_text())[
        "bead_claim_promoted"
    ]


@pytest.fixture
def running(world: TakeoverWorld) -> TakeoverWorld:
    """Let a running agent write to the store clone of workspace 5."""
    from contextlib import contextmanager

    checkout = world.root / "repo_5"
    checkout.mkdir()

    @contextmanager
    def writable(project: str, **_kwargs: Any) -> Any:
        assert project == PROJECT
        yield SimpleNamespace(
            context=SimpleNamespace(checkout_dir=checkout, workspace_num=5)
        )

    world.monkeypatch.setattr(
        "sase.bead.background_store.writable_bead_store_for_machine", writable
    )
    return world


def test_a_running_agent_takes_a_dead_agents_bead_over(running: TakeoverWorld) -> None:
    bead, _permission = _dead_agents_bead(running)

    claim = claim_bead_for_running_agent(
        PROJECT, bead, agent_name="worker", artifacts_dir=running.root
    )

    assert (claim.issue.assignee, claim.taken_over_from) == ("worker", "old")
    assert claim.notice is not None and "`old`" in claim.notice
    assert running.published(bead).assignee == "worker"


def test_a_running_agent_claims_a_free_bead_but_no_other(
    running: TakeoverWorld,
) -> None:
    free = running.task()
    held = running.held_bead("somebody")
    index_turns()

    claim = claim_bead_for_running_agent(
        PROJECT, free, agent_name="worker", artifacts_dir=running.root
    )
    assert (claim.issue.assignee, claim.taken_over_from) == ("worker", None)

    with pytest.raises(BeadTakeoverRefusedError, match="assigned to somebody"):
        claim_bead_for_running_agent(
            PROJECT, held, agent_name="worker", artifacts_dir=running.root
        )
