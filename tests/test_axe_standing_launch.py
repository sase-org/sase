"""A scheduled job records a run before it launches agents for it."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import inspect_bead_agents
from sase.agent.bead_stop.launches import cancel_launch
from sase.agent.bead_stop.targets import find_targets
from sase.agent.launch_bead import SASE_LAUNCH_BEAD_ID_ENV
from sase.axe import standing_launch, standing_store, state
from sase.axe._config_types import StandingRunsConfig
from sase.axe.chop_batch_store import load_chop_batch
from sase.bead.model import Resolution, Status
from sase.feature_flags import override_flags
from sase.notifications.store import load_notifications, mark_dismissed
from tests._axe_chop_proposal_launch_helpers import patch_condition_workspace_lease
from tests._bead_cancel_helpers import (
    PROJECT,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._standing_launch_helpers import (
    LARGE,
    ROUTINE,
    StandingWorld,
    proposal,
    standing_world,  # noqa: F401 (registers the standing fixture)
)

pytest_plugins = ["tests.axe_chop_runner_fixtures"]


def entry(run_id: str | None) -> state.ChopRunEntry:
    assert run_id is not None
    found = state.read_chop_run(ROUTINE, "files", run_id)
    assert found is not None
    return found


def crash(*_args: Any, **_kwargs: Any) -> Any:
    """Stand in for a scheduler that dies right here."""
    raise KeyboardInterrupt


def test_the_run_is_recorded_and_held_before_any_agent_starts(
    standing: StandingWorld,
) -> None:
    task = standing.task()
    seen: list[tuple[str, list[str]]] = []

    def look(_name: str) -> None:
        [run] = standing.runs(task)
        held = standing.bead(task.id).dependencies
        seen.append((run.id, [dependency.depends_on_id for dependency in held]))

    standing.during_launch = look
    standing.reports(
        proposal("update", item="large.py"),
        proposal("polish", item="large.py", wait_on="update"),
        findings=[LARGE],
    )
    outcome = standing.tick()

    [run] = standing.runs(task)
    assert seen == [(run.id, [run.id])] * 2
    assert outcome.status == "launched"
    assert standing.names == ["update", "polish"]
    assert {env[SASE_LAUNCH_BEAD_ID_ENV] for _, env in standing.launched} == {run.id}
    assert run.status is Status.OPEN
    assert (run.title, run.assignee) == ("Split large.py", "")
    assert run.external_ref == f"job-run:{ROUTINE}/files/{outcome.run_id}"
    assert run.task_type_fields == {"item": "large.py", "evidence": "900 lines"}
    assert not standing_launch._launch_path(ROUTINE, "files").exists()


@pytest.mark.parametrize(
    ("prepare", "reason"),
    [
        (lambda _world: None, "no standing task 'file-size'"),
        (lambda world: world.past_run(world.task(), 1), "a run is already open"),
        (
            lambda world: world.cancel.store.set_standing_pause(world.task().id, "x"),
            "standing task is paused",
        ),
        (
            lambda world: world.cancel.store.close([world.task().id]),
            "standing task is closed",
        ),
    ],
)
def test_a_job_that_may_not_start_a_run_launches_nothing_and_says_why(
    standing: StandingWorld, prepare: Any, reason: str
) -> None:
    from sase.bead.changes.origin import bead_event_origin

    with bead_event_origin("human"):
        prepare(standing)
    outcome = standing.tick()

    assert standing.launched == []
    assert (outcome.status, outcome.advances_cadence) == ("skipped", True)
    assert reason in str(outcome.reason)
    recorded = entry(outcome.run_id)
    assert recorded.status == "skipped"
    assert reason in str(recorded.reason)


def test_an_unreadable_store_starts_nothing(
    standing: StandingWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = standing.task()

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("no network")

    monkeypatch.setattr("sase.bead.sync.refresh_bead_store", broken)
    outcome = standing.tick()

    assert standing.launched == []
    assert "cannot tell" in str(outcome.reason) and "no network" in str(outcome.reason)
    assert not outcome.advances_cadence
    assert standing.runs(task) == []


def test_the_daily_limit_and_the_items_that_are_set_aside(
    standing: StandingWorld,
) -> None:
    task = standing.task()
    for number in range(2):
        standing.past_run(task, number, "missed")
    small = {"item": "other.py", "evidence": "800 lines"}
    standing.reports(
        proposal("large", item="large.py"),
        proposal("other", item="other.py", wait_on="large"),
        findings=[LARGE, small],
    )
    standing.chop = replace(standing.chop, runs=StandingRunsConfig(per_day=2))
    assert "daily run limit" in str(standing.tick().reason)

    standing.chop = replace(standing.chop, runs=StandingRunsConfig(per_day=3))
    assert standing.tick().status == "launched"
    context = json.loads((standing.tmp_path / "seen-context.json").read_text())
    assert context["set_aside"] == ["large.py"]
    assert standing.names == ["other"]
    assert standing.runs(task)[0].task_type_fields["item"] == "other.py"


def test_a_job_without_findings_counts_as_one_for_the_project(
    standing: StandingWorld,
) -> None:
    task = standing.task()
    standing.reports(proposal("update"), proposal("polish", wait_on="update"))
    standing.tick()
    [run] = standing.runs(task)
    assert run.task_type_fields == {"item": PROJECT, "evidence": "checked"}
    assert standing.names == ["update", "polish"]


def test_every_member_of_a_clan_gets_the_run(standing: StandingWorld) -> None:
    task = standing.task()
    standing.reports(
        proposal("split", item="large.py", clan="files-@"),
        proposal("review", item="large.py", clan="files-@", wait_on="split"),
        findings=[LARGE],
    )
    assert standing.tick().status == "launched"
    [run] = standing.runs(task)
    assert len(standing.launched) == 2
    assert {env[SASE_LAUNCH_BEAD_ID_ENV] for _, env in standing.launched} == {run.id}


# --- Crashes ---------------------------------------------------------------------


@pytest.mark.parametrize("step", ["start_standing_run", "hold_standing_run", "launch"])
def test_a_crash_before_the_launch_finishes_as_the_same_run(
    standing: StandingWorld, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    task = standing.task()
    with monkeypatch.context() as patched:
        if step == "launch":
            patched.setattr(
                standing_launch, "launch_accepted_script_chop_proposals", crash
            )
        else:
            patched.setattr(standing_store.bead_mutation_facade, step, crash)
        with pytest.raises(KeyboardInterrupt):
            standing.tick()
    assert standing.launched == []
    before = [run.id for run in standing.runs(task)]
    assert len(before) == (0 if step == "start_standing_run" else 1)

    outcome = standing.tick()
    [run] = standing.runs(task)
    assert before in ([], [run.id])
    assert run.external_ref.endswith(f"/{outcome.run_id}")
    assert [item.depends_on_id for item in standing.bead(task.id).dependencies] == [
        run.id
    ]
    assert standing.names == ["split"]
    assert standing.launched[0][1][SASE_LAUNCH_BEAD_ID_ENV] == run.id
    assert standing.checks == 1
    assert entry(outcome.run_id).status == "launched"


def test_a_run_that_cannot_be_published_waits_for_the_next_tick(
    standing: StandingWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = standing.task()

    def offline(_beads_dir: Path) -> None:
        raise standing_store.StandingStoreError("offline")

    with monkeypatch.context() as patched:
        patched.setattr(standing_store, "publish_store", offline)
        patched.setattr(standing_launch, "publish_store", offline)
        first = standing.tick()
        assert "offline" in str(standing.tick().reason)
    assert first.status == "skipped" and standing.launched == []

    second = standing.tick()
    assert second.run_id == first.run_id and standing.names == ["split"]
    assert len(standing.runs(task)) == 1
    assert not entry(second.run_id).reason


def test_a_crash_halfway_through_two_agents_starts_only_the_second(
    standing: StandingWorld,
) -> None:
    task = standing.task()
    standing.reports(proposal("update"), proposal("polish", wait_on="update"))
    standing.during_launch = lambda name: crash() if name == "polish" else None
    with pytest.raises(KeyboardInterrupt):
        standing.tick()
    assert standing.names == ["update"]

    standing.during_launch = lambda _name: None
    standing.tick()
    [run] = standing.runs(task)
    assert standing.names == ["update", "polish"]
    assert {env[SASE_LAUNCH_BEAD_ID_ENV] for _, env in standing.launched} == {run.id}


def test_two_ticks_at_once_start_one_run(standing: StandingWorld) -> None:
    task = standing.task()
    inner = []
    standing.during_launch = lambda _name: inner.append(standing.tick())
    assert standing.tick().status == "launched"
    with standing_store.only_start(PROJECT, "file-size") as is_only:
        assert is_only
        other = replace(standing.chop, name="other")
        standing.chop = other
        inner.append(standing.tick())
    assert [outcome.status for outcome in inner] == ["skipped", "skipped"]
    assert "under way" in str(inner[1].reason)
    assert standing.names == ["split"] and len(standing.runs(task)) == 1


# --- Launches that start nobody --------------------------------------------------


def test_a_failed_launch_settles_the_run_as_interrupted(
    standing: StandingWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = standing.task()

    def broken(**_kwargs: Any) -> Any:
        raise RuntimeError("no such workspace")

    monkeypatch.setattr(
        "sase.axe.chop_runner_script_result_launch.launch_chop_proposals", broken
    )
    assert standing.tick().status == "action_failed"
    [run] = standing.runs(task)
    assert run.status is Status.CLOSED
    assert run.task_type_fields["verdict"] == "interrupted"
    assert "no such workspace" in str(run.close_reason)
    assert standing.bead(task.id).dependencies == []


def test_a_batch_that_never_starts_an_agent_settles_its_run(
    standing: StandingWorld,
) -> None:
    task = standing.task()

    def broken(_name: str) -> None:
        raise RuntimeError("no workspace is free")

    standing.during_launch = broken
    first = standing.tick()
    # Batch recovery tries again before it gives up, and only then is it over.
    assert standing.runs(task)[-1].status is Status.OPEN
    for _ in range(5):
        standing.tick()
    run = standing.runs(task)[-1]
    assert run.external_ref.endswith(f"/{first.run_id}")
    assert run.task_type_fields["verdict"] == "interrupted"
    assert standing.launched == []


# --- Cancels ---------------------------------------------------------------------


def test_canceling_a_run_stops_what_its_batch_still_has_to_start(
    standing: StandingWorld,
) -> None:
    task = standing.task()
    standing.reports(proposal("update"), proposal("polish", wait_on="update"))
    standing.during_launch = lambda name: crash() if name == "polish" else None
    with pytest.raises(KeyboardInterrupt):
        standing.tick()
    standing.during_launch = lambda _name: None
    [run] = standing.runs(task)
    turn = standing.cancel.turn(run.id)
    standing.cancel.cancel(task.id)

    assert standing.bead(run.id).resolution is Resolution.CANCELED
    report = inspect_bead_agents(PROJECT, [run.id])
    assert turn in {agent.key for agent in report.agents}
    standing.tick()
    assert standing.names == ["update"]
    run_id = run.external_ref.rsplit("/", 1)[1]
    batch = load_chop_batch(ROUTINE, "files", run_id)
    assert [member["status"] for member in batch["members"]] == [
        "launched",
        "cancelled",
    ]


def test_canceling_a_run_before_its_launch_starts_nobody(
    standing: StandingWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = standing.task()
    with monkeypatch.context() as patched:
        patched.setattr(standing_launch, "launch_accepted_script_chop_proposals", crash)
        with pytest.raises(KeyboardInterrupt):
            standing.tick()
    [run] = standing.runs(task)
    standing.cancel.cancel(run.id)
    outcome = standing.tick()
    assert (outcome.status, standing.launched) == ("skipped", [])
    assert f"run {run.id} was closed" in str(outcome.reason)
    # The next check starts a new run, because the task itself is still open.
    assert standing.tick().status == "launched"
    assert len(standing.runs(task)) == 2


def test_canceling_a_run_takes_its_agent_out_of_the_queue(
    standing: StandingWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = standing.task()
    patch_condition_workspace_lease(monkeypatch, tmp_path)
    typed = proposal("split", item="large.py")
    typed["prompt"] = "%if::\n```bash\ntrue\n```\nSplit it."
    standing.reports(typed, findings=[LARGE])
    outcome = standing.tick(pause_requested_fn=lambda: True)
    assert outcome.paused and standing.launched == []

    [run] = standing.runs(task)
    standing.cancel.cancel(run.id)
    [target] = find_targets(PROJECT, [run.id]).launches
    assert target.launch.launch_bead == {"launch_bead_id": run.id}
    assert cancel_launch(target.launch, target.beads_dir)
    [agent] = inspect_bead_agents(PROJECT, [run.id]).agents
    assert (agent.state, agent.outcome) == ("ended", "stopped")
    # The statement is still false, so the next check starts another run.
    standing.tick()
    [new, _canceled] = standing.runs(task)
    assert [env[SASE_LAUNCH_BEAD_ID_ENV] for _, env in standing.launched] == [new.id]


def test_a_queued_agent_gets_the_run_when_it_is_admitted(
    standing: StandingWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = standing.task()
    patch_condition_workspace_lease(monkeypatch, tmp_path)
    typed = proposal("split", item="large.py")
    typed["prompt"] = "%if::\n```bash\ntrue\n```\nSplit it."
    standing.reports(typed, findings=[LARGE])
    assert standing.tick().status == "launched"
    [run] = standing.runs(task)
    [(_name, env)] = standing.launched
    assert env[SASE_LAUNCH_BEAD_ID_ENV] == run.id


# --- Jobs that record no runs ----------------------------------------------------


def _standing_notices() -> list[Any]:
    return [
        row
        for row in load_notifications(include_dismissed=True)
        if (row.dedup_key or "").startswith("standing:")
    ]


def test_a_scheduled_job_without_a_standing_task_is_refused_and_notifies_once(
    standing: StandingWorld,
) -> None:
    task = standing.task()
    standing.chop = replace(
        standing.chop,
        standing=None,
        once_per={"key": "{proposal.id}", "capacity": 16},
    )

    first = standing.tick()
    assert first.status == "action_failed"
    assert standing.launched == []
    assert standing.runs(task) == []
    assert first.error is not None
    for text in (
        str(first.error),
        str(first.reason),
        str(entry(first.run_id).error),
        state.read_chop_run_log_tail(ROUTINE, "files", str(first.run_id)),
    ):
        assert "standing:" in text
        assert "sase standing new" in text
    assert entry(first.run_id).status == "action_failed"
    assert entry(first.run_id).launches == []

    # Tell Bryan once per job, not on every tick — even after dismissal or on
    # another target instance of the same configured job.
    [notice] = _standing_notices()
    assert notice.sender == "axe"
    assert notice.dedup_key == f"standing:no-standing-task:{ROUTINE}/files"
    assert "standing" in notice.tags
    joined = "\n".join(notice.notes)
    assert f"{ROUTINE}/files" in joined
    assert "standing:" in joined
    assert "sase standing new" in joined

    mark_dismissed(notice.id)
    second = standing.tick()
    assert second.status == "action_failed" and standing.launched == []
    assert len(_standing_notices()) == 1

    standing.chop = replace(standing.chop, name="files[other]", base_name="files")
    third = standing.tick()
    assert third.status == "action_failed" and standing.launched == []
    assert len(_standing_notices()) == 1

    # A different job gets its own one-time notification.
    standing.chop = replace(standing.chop, name="other_job", base_name=None)
    fourth = standing.tick()
    assert fourth.status == "action_failed" and standing.launched == []
    assert [row.dedup_key for row in _standing_notices()] == [
        f"standing:no-standing-task:{ROUTINE}/files",
        f"standing:no-standing-task:{ROUTINE}/other_job",
    ]

    # Refusal released once_per keys, so once standing: is restored the proposal runs.
    standing.chop = replace(
        standing.chop,
        name="files",
        base_name=None,
        standing="file-size",
    )
    assert standing.tick().status == "launched"
    assert standing.names == ["split"]


def test_a_job_without_a_standing_task_launches_and_warns_when_flag_is_off(
    standing: StandingWorld,
) -> None:
    task = standing.task()
    standing.chop = replace(standing.chop, standing=None)
    with override_flags(scheduled_agents_require_standing_task=False):
        outcome = standing.tick()
    assert outcome.status == "launched" and standing.names == ["split"]
    assert SASE_LAUNCH_BEAD_ID_ENV not in standing.launched[0][1]
    assert standing.runs(task) == []
    context = json.loads((standing.tmp_path / "seen-context.json").read_text())
    assert "set_aside" not in context
    log = state.read_chop_run_log_tail(ROUTINE, "files", str(outcome.run_id))
    assert "without a standing task" in log
    assert _standing_notices() == []


@pytest.mark.parametrize("source", ["oneshot", "manual"])
def test_non_scheduled_runs_without_a_standing_task_still_launch(
    standing: StandingWorld, source: state.ChopRunSource
) -> None:
    standing.chop = replace(standing.chop, standing=None)
    outcome = standing.tick(source=source)
    assert outcome.status == "launched" and standing.names == ["split"]
    assert _standing_notices() == []
    log = state.read_chop_run_log_tail(ROUTINE, "files", str(outcome.run_id))
    assert "without a standing task" not in log
    assert "Refused scheduled agent launch" not in log


def test_a_scheduled_job_without_a_standing_task_and_no_proposals_succeeds(
    standing: StandingWorld,
) -> None:
    standing.chop = replace(standing.chop, standing=None)
    standing.reports()
    outcome = standing.tick()
    assert outcome.status == "success" and standing.launched == []
    assert _standing_notices() == []


def test_a_scheduled_dry_run_without_a_standing_task_is_not_refused(
    standing: StandingWorld,
) -> None:
    standing.chop = replace(standing.chop, standing=None)
    outcome = standing.tick(dry_run=True)
    assert outcome.status == "success" and standing.launched == []
    assert _standing_notices() == []


def test_an_observing_job_needs_no_standing_task(standing: StandingWorld) -> None:
    standing.chop = replace(standing.chop, runs=StandingRunsConfig(observe=True))
    assert standing.tick().status == "launched"
    assert SASE_LAUNCH_BEAD_ID_ENV not in standing.launched[0][1]


def test_a_reviewed_run_never_falls_back_to_an_unreviewed_one(
    standing: StandingWorld,
) -> None:
    task = standing.task()
    standing.chop = replace(standing.chop, runs=StandingRunsConfig(review="each"))
    outcome = standing.tick()
    assert outcome.status == "action_failed" and "no plugin" in str(outcome.error)
    assert standing.launched == [] and standing.runs(task) == []
