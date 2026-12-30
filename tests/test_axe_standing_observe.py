"""An observing job launches as before and records what its task would do."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from sase.agent.launch_bead import SASE_LAUNCH_BEAD_ID_ENV
from sase.axe._config_types import StandingRunsConfig
from sase.axe.config import LumberjackConfig
from sase.axe import standing_observe
from sase.axe.lumberjack import Lumberjack
from sase.axe.standing_observe import (
    observe_tick,
    observed_differences,
    read_observed,
)
from sase.core.time import get_timezone
from tests._axe_chop_proposal_launch_helpers import config
from tests._bead_cancel_helpers import (
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._standing_agents_helpers import (
    AgentWorld,
    agent_world,  # noqa: F401 (registers the agents fixture)
    notices,
)
from tests._standing_launch_helpers import (
    LARGE,
    ROUTINE,
    proposal,
    standing_world,  # noqa: F401 (registers the standing fixture)
)

pytest_plugins = ["tests.axe_chop_runner_fixtures"]


@pytest.fixture(name="observing")
def observing_world(agents: AgentWorld) -> AgentWorld:
    runs = StandingRunsConfig(per_day=3, observe=True)
    agents.standing.chop = replace(agents.standing.chop, runs=runs)
    return agents


def tick(world: AgentWorld, item: str = "large.py", *, name: str = "split") -> None:
    """Launch for *item*, as one scheduled tick, and record it."""
    finding = {**LARGE, "item": item}
    world.standing.reports(proposal(name, item=item), findings=[finding])
    outcome = world.standing.tick()
    assert outcome.status == "launched"
    observe_tick(ROUTINE, world.standing.chop, outcome)


def test_a_launch_and_its_end_are_recorded_without_a_bead(
    observing: AgentWorld,
) -> None:
    tick(observing)
    assert SASE_LAUNCH_BEAD_ID_ENV not in observing.standing.launched[0][1]
    observing.settle()
    observing.standing.reports(findings=[])
    observing.end("split")
    observing.settle()

    [started, ended] = read_observed(ROUTINE, "files")
    assert (started["launched"], started["would_start"]) == (True, True)
    assert (started["items"], started["reason"]) == (["large.py"], "one eligible item")
    assert (ended["today"], ended["verdict"]) == ("action_succeeded", "fixed")
    assert ended["run_id"] == started["run_id"]
    assert observed_differences(ROUTINE, "files") == []
    assert (observing.open, notices()) == ([], [])


def test_a_tick_that_launches_nothing_is_recorded_with_its_reason(
    observing: AgentWorld,
) -> None:
    observing.standing.reports(findings=[], status="no_op")
    chop = observing.standing.chop
    observe_tick(ROUTINE, chop, observing.standing.tick())
    [record] = read_observed(ROUTINE, "files")
    assert (record["launched"], record["would_start"]) == (False, False)
    assert observed_differences(ROUTINE, "files") == []


def test_the_differences_name_what_the_task_would_have_held_back(
    observing: AgentWorld,
) -> None:
    for _ in range(2):
        tick(observing)
        observing.end("split")
        observing.settle()
    # Both agents succeeded, and the file is still too large.
    missed = observed_differences(ROUTINE, "files")
    assert [(found.today, found.standing) for found in missed] == [
        ("action_succeeded", "missed")
    ] * 2

    tick(observing)
    [set_aside] = observed_differences(ROUTINE, "files")[2:]
    assert (set_aside.today, set_aside.standing) == ("launched", "starts nothing")
    assert set_aside.reason == "all findings are set aside"
    # A launch that the task would not have made does not count in its history.
    observing.end("split")
    observing.settle()
    tick(observing, "other.py")
    assert read_observed(ROUTINE, "files")[-1]["would_start"]


def test_an_unstarted_launch_judges_only_its_launched_items(
    observing: AgentWorld,
) -> None:
    other = {**LARGE, "item": "other.py"}
    observing.standing.reports(
        proposal("first", item="large.py"), findings=[LARGE, other]
    )
    first = observing.standing.tick()
    assert first.status == "launched"
    observe_tick(ROUTINE, observing.standing.chop, first)

    # A second launch starts while the first run is still open; the standing
    # task would not start it, so decision["items"] is empty, yet its verdict
    # must still judge only the file that today's launch worked on.
    observing.standing.reports(
        proposal("second", item="large.py"), findings=[LARGE, other]
    )
    second = observing.standing.tick(force=True)
    assert second.status == "launched"
    observe_tick(ROUTINE, observing.standing.chop, second)

    observing.standing.reports(findings=[other])
    observing.end("first")
    observing.end("second")
    observing.settle()

    records = read_observed(ROUTINE, "files")
    second_end = next(
        record
        for record in records
        if record["kind"] == "end" and record["run_id"] == second.run_id
    )
    assert second_end["items"] == ["large.py"]
    assert second_end["verdict"] == "fixed"
    assert second_end["missed_items"] == []
    assert [
        (diff.run_id, diff.today, diff.standing, diff.reason)
        for diff in observed_differences(ROUTINE, "files")
    ] == [(second.run_id, "launched", "starts nothing", "a run is already open")]


def test_the_routine_settles_runs_of_a_job_that_is_not_due(
    observing: AgentWorld,
) -> None:
    standing = observing.standing
    routine = Lumberjack(
        ROUTINE,
        LumberjackConfig(
            name=ROUTINE, description="Test", interval=60, chops=[standing.chop]
        ),
        config(standing.tmp_path),
    )
    tick(observing)
    observing.end("split")
    standing.reports(findings=[])
    standing.chop.run_every = 3600
    routine._chop_timestamps["files"] = datetime.now(get_timezone())
    routine._run_tick()
    assert [record["kind"] for record in read_observed(ROUTINE, "files")] == [
        "tick",
        "end",
    ]
    # Once it is due, the routine records the tick itself.
    routine._chop_timestamps.clear()
    routine._run_tick()
    assert [record["kind"] for record in read_observed(ROUTINE, "files")][2:] == [
        "tick"
    ]


def test_the_oldest_records_are_dropped_once_there_are_too_many(
    observing: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(standing_observe, "_MAX_LINES", 4)
    observing.standing.reports(findings=[])
    seen = []
    for _ in range(6):
        observe_tick(ROUTINE, observing.standing.chop, observing.standing.tick())
        seen.append(read_observed(ROUTINE, "files"))
    # One quarter over the limit is allowed; the sixth line trims to the limit.
    assert [len(records) for records in seen] == [1, 2, 3, 4, 5, 4]
    assert seen[-1][:3] == seen[-2][2:]
