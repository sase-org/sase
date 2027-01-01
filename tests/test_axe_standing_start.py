"""A person starts a run now. An agent asks for one, and a person decides."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.axe import chop_runner, chop_runner_context, standing_inventory, state
from sase.axe._config_types import StandingRunsConfig
from sase.axe.chop_policy_state import read_checkpoint_document
from sase.axe.config import AxeConfig, LumberjackConfig
from sase.axe.standing_observe import observe_tick
from sase.bead.changes.origin import BeadEventOrigin, bead_event_origin
from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
from sase.bead.model import Issue, Resolution, Status
from sase.bead.task_gate import (
    TaskTriageResponse,
    close_task_triage,
    create_task_triage_gate,
)
from sase.bead.task_launch import TaskLaunchBlocked, submit_task_launch_task
from sase.main import standing_handler
from sase.scripts._bead_task_triage_gates import create_gate
from sase.scripts._bead_task_triage_state import gateable_beads, held_requests
from tests._axe_chop_proposal_launch_helpers import config
from tests._bead_cancel_helpers import (
    PROJECT,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._standing_agents_helpers import (
    AgentWorld,
    agent_world,  # noqa: F401 (registers the agents fixture)
)
from tests._standing_launch_helpers import (
    LARGE,
    ROUTINE,
    StandingWorld,
    proposal,
    standing_world,  # noqa: F401 (registers the standing fixture)
)
from tests.main.parser_cli_helpers import parse_sase_args
from tests.test_bead.resolution_test_helpers import bead_store_snapshot

pytest_plugins = ["tests.axe_chop_runner_fixtures"]

WHY = "The big refactoring just landed"


class Desk:
    """The command line of a person or an agent, on the standing world."""

    def __init__(
        self,
        world: StandingWorld,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.world = world
        self.agent = "helper"
        self._capsys = capsys
        self._monkeypatch = monkeypatch

    def standing(self, *args: str, origin: BeadEventOrigin = "human") -> int:
        with bead_event_origin(origin), self._monkeypatch.context() as patched:
            if origin == "agent":
                patched.setenv("SASE_AGENT_NAME", self.agent)
            return standing_handler.handle_standing_command(
                parse_sase_args(["standing", *args])
            )

    def said(self) -> str:
        captured = self._capsys.readouterr()
        return captured.out + captured.err

    def request(self, task: Issue) -> Issue:
        """Ask for a run as an agent, and return the request."""
        assert self.standing("start", task.id, "-w", WHY, origin="agent") == 0
        return self.world.runs(task)[0]

    def approve(self, request: Issue, *, origin: BeadEventOrigin = "human") -> str:
        """Do what the gate's Launch does in its proc."""
        with bead_event_origin(origin):
            return launch_task_bead_work(
                self.world.cancel.store,
                request.id,
                dry_run=False,
                yes=True,
                no_push=False,
            ).launch_state

    def asks_about(self) -> list[str]:
        """Return the beads that the triage job would raise a gate for."""
        gateable = gateable_beads(
            self.world.beads_dir, today=date.today(), release="1.0.0"
        )
        return [bead.id for bead in gateable]


@pytest.fixture(name="desk")
def _desk(
    standing: StandingWorld,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Desk:
    from sase.axe import standing_start

    store = bead_store_snapshot(
        PROJECT, standing.tmp_path, beads_dir=standing.beads_dir, project_label="Demo"
    )
    for module in (standing_inventory, standing_handler, standing_start):
        monkeypatch.setattr(module, "enabled_project_store_snapshots", lambda: (store,))

    def axe_config() -> AxeConfig:
        routine = LumberjackConfig(
            name=ROUTINE, description="", interval=60, chops=[standing.chop]
        )
        return replace(config(standing.tmp_path), lumberjacks={ROUTINE: routine})

    monkeypatch.setattr(standing_inventory, "load_axe_config", axe_config)
    context = lambda *_args, **_kwargs: str(standing.tmp_path / "context.json")  # noqa: E731
    monkeypatch.setattr(chop_runner_context, "build_oneshot_context", context)
    monkeypatch.setattr(chop_runner, "build_oneshot_context", context)
    monkeypatch.setattr(chop_runner, "launch_agent_from_cwd", standing._launch)
    monkeypatch.setattr(chop_runner, "launch_agents_from_cwd", standing._launch_many)

    @contextmanager
    def mutation(*_args: Any, **_kwargs: Any) -> Iterator[Any]:
        yield SimpleNamespace(
            project=standing.cancel.store,
            commit=lambda _message: None,
            publication_outcome=None,
        )

    monkeypatch.setattr(standing_handler, "bead_store_mutation", mutation)
    monkeypatch.setattr("sase.bead.cli_common.bead_store_mutation", mutation)
    monkeypatch.setattr(
        standing_handler,
        "resolve_operation_context_for_project",
        lambda *_args, **_kwargs: None,
    )
    return Desk(standing, capsys, monkeypatch)


# --- check -------------------------------------------------------------------------


def test_check_says_what_is_false_and_starts_nothing(desk: Desk) -> None:
    task = desk.world.task()
    assert desk.standing("check", task.id, origin="agent") == 0
    assert "large.py  900 lines" in desk.said()
    desk.world.reports(findings=[])
    assert desk.standing("check", "files", "-P", "demo", origin="agent") == 1
    assert desk.standing("check", "files") == 0
    assert "✓ true" in desk.said()
    desk.world.reports(status="check_error")
    assert desk.standing("check", task.id) == 1
    assert "cannot tell" in desk.said()
    assert (desk.world.names, desk.world.runs(task)) == ([], [])
    assert state.read_chop_run_index(ROUTINE, "files") == []


def test_an_undecided_check_is_no_error_but_no_answer_either(desk: Desk) -> None:
    task = desk.world.task()
    desk.world.reports(status="undecided", reason="nothing has tried the fix yet")
    assert desk.standing("check", task.id) == 1
    assert "○ cannot tell: nothing has tried the fix yet" in desk.said()
    assert (desk.world.names, desk.world.runs(task)) == ([], [])


def test_check_observed_needs_no_bead_and_shows_the_differences(desk: Desk) -> None:
    world = desk.world
    world.chop = replace(world.chop, runs=StandingRunsConfig(per_day=1, observe=True))
    for _ in range(2):
        observe_tick(ROUTINE, world.chop, world.tick())
    world.reports(findings=[], status="no_op")
    observe_tick(ROUTINE, world.chop, world.tick(force=True))
    checks = world.checks
    assert desk.standing("check", f"{ROUTINE}/files", "--observed") == 0
    said = desk.said()
    assert "3 records since" in said and "1 ticks launched nothing" in said
    assert "Differences · 1" in said
    assert "standing task starts nothing · a run is already open" in " ".join(
        said.split()
    )
    assert world.checks == checks


# --- A person's start ----------------------------------------------------------------


def test_a_person_starts_a_run_past_the_daily_limit(desk: Desk) -> None:
    world = desk.world
    world.chop = replace(world.chop, runs=StandingRunsConfig(per_day=1))
    task = world.task()
    world.past_run(task, 1, "fixed")
    assert world.tick().reason == f"{task.id}: daily run limit reached"

    assert desk.standing("start", task.id, "-w", WHY) == 0
    run = world.runs(task)[0]
    assert f"Started {run.id} on {task.id} · split" in desk.said()
    assert (run.status, run.creation_reason) == (Status.OPEN, WHY)
    assert world.launched[0][1]["SASE_LAUNCH_BEAD_ID"] == run.id
    assert run.id in {dep.depends_on_id for dep in world.bead(task.id).dependencies}


def test_a_start_never_adds_a_second_open_run(desk: Desk) -> None:
    task = desk.world.task()
    open_run = desk.world.past_run(task, 1)
    assert desk.standing("start", task.id, "-w", WHY) == 1
    assert f"{open_run} is still open on {task.id}" in desk.said()
    assert (desk.world.checks, desk.world.names) == (0, [])


@pytest.mark.parametrize("origin", ["human", "agent"])
def test_a_paused_task_names_its_resume_command(
    desk: Desk, origin: BeadEventOrigin
) -> None:
    task = desk.world.task()
    with bead_event_origin("human"):
        desk.world.cancel.store.set_standing_pause(task.id, "Too many misses")
    assert desk.standing("start", task.id, "-w", WHY, origin=origin) == 1
    assert f"sase standing resume {task.id}" in desk.said()
    assert desk.world.runs(task) == []


def test_nothing_starts_when_the_statement_is_true_or_unknown(desk: Desk) -> None:
    task = desk.world.task()
    desk.world.reports(findings=[])
    assert desk.standing("start", task.id, "-w", WHY) == 0
    assert desk.standing("start", task.id, "-w", WHY, origin="agent") == 0
    assert desk.said().count("true now") == 2
    desk.world.reports(status="check_error")
    assert desk.standing("start", task.id, "-w", WHY) == 1
    assert (desk.world.names, desk.world.runs(task)) == ([], [])


def test_a_start_repeats_what_was_launched_before(desk: Desk) -> None:
    world = desk.world
    world.reports(
        proposal("split", item="large.py", dedupe_key="large"), findings=[LARGE]
    )
    task = world.task()
    assert desk.standing("start", task.id, "-w", WHY) == 0
    first = world.runs(task)[0]
    with bead_event_origin("human"):
        world.cancel.store.close([first.id], reason="Redo", resolution="canceled")
    assert "once-per" in str(world.tick(force=True).reason)
    assert desk.standing("start", task.id, "-w", WHY) == 0
    assert world.names == ["split", "split"]


def test_a_start_ignores_the_threshold_and_moves_the_checkpoint(
    desk: Desk, agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe import chop_policy_preflight

    world = desk.world
    world.chop = replace(
        world.chop,
        trigger={
            "provider": "git.commits_since",
            "project": PROJECT,
            "threshold": 100,
            "checkpoint_policy": "on_action_success",
        },
    )
    commits = {"count": 3}

    def snapshot(_trigger: Any, checkpoint: Any) -> Any:
        found = {
            "project": PROJECT,
            "head": "a" * 40,
            "commits_since_checkpoint": commits["count"],
            "checkpoint_found": False,
        }
        return found, checkpoint

    monkeypatch.setattr(chop_policy_preflight, "git_snapshot", snapshot)
    task = world.task()
    assert world.tick().status == "skipped"
    assert desk.standing("check", task.id) == 0
    assert "✓ true" in desk.said()
    assert desk.standing("start", task.id, "-w", WHY) == 0
    agents.end("split")
    agents.settle()
    assert world.runs(task)[0].task_type_fields["verdict"] == "fixed"
    [entry] = read_checkpoint_document(ROUTINE, "files")["entries"].values()
    assert entry["cursor"] == "a" * 40

    commits["count"] = 0
    assert desk.standing("start", task.id, "-w", WHY) == 0
    assert "true now" in desk.said()


def test_an_observing_job_refuses_a_start(desk: Desk) -> None:
    world = desk.world
    task = world.task()
    world.chop = replace(world.chop, runs=StandingRunsConfig(observe=True))
    assert desk.standing("start", task.id, "-w", WHY) == 1
    assert "only observes" in desk.said()
    assert world.names == []


# --- An agent's request --------------------------------------------------------------


def test_an_agents_start_waits_for_a_person_and_then_becomes_the_run(
    desk: Desk, agents: AgentWorld
) -> None:
    world = desk.world
    task = world.task()
    request = desk.request(task)
    assert f"Requested {request.id} on {task.id}" in desk.said()
    assert (request.status, world.names) == (Status.READY, [])
    assert request.created_by.endswith("helper")
    assert desk.asks_about() == [request.id]
    assert world.bead(task.id).dependencies == []

    with pytest.raises(TaskBeadWorkError, match="an agent cannot start it"):
        desk.approve(request, origin="agent")
    assert desk.approve(request) == "launched"
    run = world.bead(request.id)
    assert run.status is Status.OPEN
    assert run.external_ref.startswith(f"job-run:{ROUTINE}/files/")
    assert "request" not in run.external_ref
    assert world.launched[0][1]["SASE_LAUNCH_BEAD_ID"] == request.id
    assert desk.asks_about() == []

    world.reports(findings=[])
    agents.end("split")
    agents.settle()
    assert world.bead(request.id).task_type_fields["verdict"] == "fixed"


def test_the_gate_shows_why_and_what_the_check_said(
    desk: Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    desk.world.reports(
        proposal("split", item="large.py"),
        findings=[LARGE, {"item": "wide.py", "evidence": "800 lines"}],
    )
    request = desk.request(desk.world.task())
    gate = create_gate(
        "task_triage",
        request_id="run-request",
        bead_id=request.id,
        project_name=PROJECT,
        issue=request,
        task_gate_factory=create_task_triage_gate,
        snooze_gate_factory=create_task_triage_gate,
        flag_gate_factory=create_task_triage_gate,
    )
    preview = (gate.bundle_path / "task.md").read_text(encoding="utf-8")
    assert f"**Why:** {WHY}" in preview
    assert "- large.py: 900 lines\n- wide.py: 800 lines" in preview
    envelope = json.loads((gate.bundle_path / "request.json").read_text("utf-8"))
    # A request cannot be snoozed, so the gate does not offer it.
    assert [option["id"] for option in envelope["options"]] == ["launch", "close"]


def test_an_agent_has_one_open_request_per_task(desk: Desk) -> None:
    task = desk.world.task()
    request = desk.request(task)
    for turn in ("helper", "helper--2"):
        desk.agent = turn
        assert desk.standing("start", task.id, "-w", WHY, origin="agent") == 1
        assert f"already requested {request.id}" in desk.said()
    desk.agent = "other"
    assert desk.request(task).id != request.id


def test_approval_after_the_statement_became_true_closes_the_request(
    desk: Desk,
) -> None:
    task = desk.world.task()
    request = desk.request(task)
    desk.world.reports(findings=[])
    assert desk.approve(request) == "already_true"
    closed = desk.world.bead(request.id)
    assert closed.task_type_fields["verdict"] == "already_true"
    assert (closed.status, closed.resolution) == (Status.CLOSED, Resolution.CANCELED)
    assert desk.world.names == []


def test_approval_while_the_check_is_undecided_keeps_the_request(desk: Desk) -> None:
    request = desk.request(desk.world.task())
    desk.world.reports(status="undecided", reason="nothing has tried the fix yet")
    with pytest.raises(TaskBeadWorkError, match="nothing has tried the fix yet"):
        desk.approve(request)
    kept = desk.world.bead(request.id)
    assert (kept.status, kept.resolution) == (Status.READY, None)
    assert desk.world.names == []


def test_approval_while_another_run_is_open_keeps_the_request(desk: Desk) -> None:
    world = desk.world
    task = world.task()
    open_run = world.past_run(task, 1)
    request = desk.request(task)
    # Nobody is asked about it as long as a yes could not start anything.
    assert desk.asks_about() == []
    assert [run.id for run in held_requests(world.beads_dir)] == [request.id]

    why = f"{request.id} keeps waiting: {open_run} is still open on {task.id}"
    with pytest.raises(TaskBeadWorkError, match=why):
        desk.approve(request)
    with pytest.raises(TaskLaunchBlocked, match=why):
        submit_task_launch_task(request.id, project=PROJECT)
    assert world.bead(request.id).status is Status.READY

    with bead_event_origin("human"):
        world.cancel.store.close([open_run], reason="Done", resolution="canceled")
    assert desk.asks_about() == [request.id]
    assert desk.approve(request) == "launched"


def test_declining_cancels_the_request(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.bead._task_gate_actions._resolve_task_triage_project_cwd",
        lambda _project: desk.world.tmp_path,
    )
    task = desk.world.task()
    request = desk.request(task)
    close_task_triage(
        TaskTriageResponse(
            bead_id=request.id,
            project=PROJECT,
            title=request.title,
            action="close",
            feedback="Not now",
            source="tui",
        )
    )
    declined = desk.world.bead(request.id)
    assert (declined.status, declined.resolution) == (
        Status.CLOSED,
        Resolution.CANCELED,
    )
    assert desk.world.bead(task.id).status is Status.OPEN
    with pytest.raises(TaskBeadWorkError, match="sase standing start"):
        desk.approve(declined)
    assert desk.world.names == []


# --- With ``runs.review: each`` ----------------------------------------------------------


class Reviewer:
    """A review plugin with one task at a time."""

    def __init__(self) -> None:
        self.task = ""

    def standing_review_run(self, **_asked: str) -> dict[str, Any]:
        created = not self.task
        self.task = self.task or "Split large.py in demo.md"
        return {"task": self.task, "created": created}


@pytest.fixture
def reviewer(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Reviewer:
    desk.world.chop = replace(desk.world.chop, runs=StandingRunsConfig(review="each"))
    plugin = Reviewer()
    monkeypatch.setattr(
        "sase.axe.standing_launch.review_plugins", lambda: SimpleNamespace(hook=plugin)
    )
    return plugin


def test_a_start_asks_for_the_review_and_launches_nothing(
    desk: Desk, reviewer: Reviewer
) -> None:
    task = desk.world.task()
    assert desk.standing("start", task.id, "-w", WHY) == 0
    said = desk.said()
    assert reviewer.task and f"that you review: {reviewer.task}" in said
    assert desk.world.names == [] and desk.world.runs(task) == []

    assert desk.standing("start", task.id, "-w", WHY) == 1
    assert "the last run is still in review" in desk.said()


def test_an_approved_request_gives_way_to_the_run_that_a_person_reviews(
    desk: Desk, reviewer: Reviewer
) -> None:
    task = desk.world.task()
    request = desk.request(task)
    assert reviewer.task == ""
    assert desk.approve(request) == "in_review"
    closed = desk.world.bead(request.id)
    assert (closed.status, closed.resolution) == (Status.CLOSED, Resolution.CANCELED)
    assert reviewer.task in str(closed.close_reason)
    assert desk.asks_about() == [] and desk.world.names == []


def test_a_request_waits_while_the_last_run_is_in_review(
    desk: Desk, reviewer: Reviewer
) -> None:
    task = desk.world.task()
    request = desk.request(task)
    reviewer.task = "An earlier task"
    with pytest.raises(TaskBeadWorkError, match="still in review: An earlier task"):
        desk.approve(request)
    assert desk.world.bead(request.id).status is Status.READY


def test_without_a_review_plugin_a_start_fails_and_keeps_the_request(
    desk: Desk,
) -> None:
    desk.world.chop = replace(desk.world.chop, runs=StandingRunsConfig(review="each"))
    request = desk.request(desk.world.task())
    with pytest.raises(TaskBeadWorkError, match="no plugin here can review a run"):
        desk.approve(request)
    assert desk.world.bead(request.id).status is Status.READY
    assert desk.world.names == []
