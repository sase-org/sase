"""``runs.review: each``: a plugin makes a task, and its bead is judged later."""

from __future__ import annotations

import importlib.metadata
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.axe import standing_reviewed, standing_settle, standing_store, state
from sase.axe._config_types import StandingRunsConfig
from sase.axe.chop_runner_types import ChopRunOutcome
from sase.axe.standing_detail import load_standing_detail
from sase.axe.standing_settle import tend_open_runs
from sase.bead.changes.origin import bead_event_origin
from sase.bead.model import BeadWorksOn, Issue, IssueType, Resolution
from sase.core.bead_mutation_facade import record_return, set_standing_pause
from sase.standing_review import STANDING_REVIEW_ENTRY_POINT_GROUP, hookimpl
from tests._axe_chop_proposal_launch_helpers import config
from tests._bead_cancel_helpers import (
    PROJECT,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_pass_helpers import git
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

OTHER = {"item": "other.py", "evidence": "800 lines"}


@dataclass
class ReviewWorld:
    """A review plugin with one task at a time, and the beads of its runs."""

    agents: AgentWorld
    task: Issue
    asked: list[dict[str, str]] = field(default_factory=list)
    open_task: str = ""
    fails: str = ""

    @hookimpl
    def standing_review_run(
        self, standing_id: str, title: str, evidence: str, recipe: str
    ) -> dict[str, Any]:
        if self.fails:
            raise ValueError(self.fails)
        self.asked.append(
            {"id": standing_id, "title": title, "evidence": evidence, "recipe": recipe}
        )
        created = not self.open_task
        self.open_task = self.open_task or f"task {len(self.asked)}"
        return {"task": self.open_task, "created": created}

    def tick(self) -> ChopRunOutcome:
        """Do what the scheduler does when the job is due."""
        self.settle(due=True)
        return self.agents.standing.tick()

    def settle(self, *, due: bool) -> None:
        standing = self.agents.standing
        tend_open_runs(
            ROUTINE,
            standing.chop,
            config(standing.tmp_path),
            context_file=str(standing.tmp_path / "context.json"),
            timeout=None,
            due=due,
        )

    def draft(self) -> Issue:
        """Create the bead of a run, as the plugin's own bridge does."""
        store = self.agents.standing.cancel.store
        with bead_event_origin("bridge"):
            return store.create(
                "Split large.py",
                IssueType.TASK,
                size="small",
                task_type="bug",
                works_on=BeadWorksOn(bead_id=self.task.id, close="never"),
                creation_reason="A reviewed run",
            )

    def close(self, bead: Issue, resolution: Resolution = Resolution.DONE) -> None:
        standing = self.agents.standing
        with bead_event_origin("bridge"):
            if resolution is Resolution.DONE:
                record_return(
                    standing.beads_dir,
                    bead.id,
                    outcome="done",
                    summary="Split it",
                    verify="Look at it",
                    no_evidence="A test",
                )
            standing.cancel.store.close(
                [bead.id], resolution=resolution, reason="The plugin closed it"
            )

    def miss(self, item: str = "large.py") -> Issue:
        """Let one reviewed run end while its item is still false."""
        self.agents.standing.reports(
            proposal("split", item=item), findings=[{**LARGE, "item": item}]
        )
        self.open_task = ""
        assert "asked for a run" in str(self.tick().reason)
        bead = self.draft()
        self.close(bead)
        self.settle(due=True)
        assert self.verdict(bead)["verdict"] == "missed"
        return bead

    def verdict(self, bead: Issue) -> dict[str, str]:
        bead = self.agents.standing.bead(bead.id)
        verdicts = standing_reviewed.read_verdicts(PROJECT, "file-size")
        return verdicts.get(standing_reviewed.verdict_key(bead), {})


Install = Callable[..., None]


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Install:
    """Make ``install(plugin)`` the only installed review plugin."""
    real = importlib.metadata.entry_points

    def install(*plugins: object) -> None:
        def entry_points(**query: Any) -> Any:
            if query.get("group") != STANDING_REVIEW_ENTRY_POINT_GROUP:
                return real(**query)
            return [
                SimpleNamespace(name=f"plugin{i}", load=lambda plugin=plugin: plugin)
                for i, plugin in enumerate(plugins)
            ]

        monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)

    install()
    return install


@pytest.fixture
def review(agents: AgentWorld, install: Install) -> ReviewWorld:
    agents.standing.chop = replace(
        agents.standing.chop, runs=StandingRunsConfig(review="each")
    )
    world = ReviewWorld(agents, agents.standing.task())
    install(world)
    return world


def log(outcome: ChopRunOutcome) -> str:
    return state.read_chop_run_log_tail(ROUTINE, "files", str(outcome.run_id))


# --- Asking ---------------------------------------------------------------------------


def test_a_due_check_asks_the_plugin_and_launches_nothing(review: ReviewWorld) -> None:
    standing = review.agents.standing
    standing.reports(
        proposal("split", item="large.py", model="opus", effort="high"),
        findings=[LARGE],
    )
    outcome = review.tick()
    assert (outcome.status, standing.launched) == ("skipped", [])
    assert review.asked == [
        {
            "id": review.task.id,
            "title": "Split large.py",
            "evidence": "900 lines",
            "recipe": "%model:opus\n%effort:high\nWork on split.",
        }
    ]
    assert outcome.advances_cadence and "task 1" in log(outcome)
    assert standing.runs(review.task) == []

    # Until the task is finished, the plugin finds it again.
    again = review.tick()
    assert "still in review: task 1" in str(again.reason)
    [asked] = review.agents.open
    assert asked.run_id == outcome.run_id


def test_an_open_bead_of_the_plugin_is_the_open_run(review: ReviewWorld) -> None:
    review.tick()
    bead = review.draft()
    outcome = review.tick()
    assert "already open" in str(outcome.reason)
    assert len(review.asked) == 1 and review.verdict(bead) == {}


@pytest.mark.parametrize("brake", ["pause", "close", "missing"])
def test_the_plugin_is_not_asked_when_no_run_may_start(
    review: ReviewWorld, brake: str
) -> None:
    standing = review.agents.standing
    with bead_event_origin("human"):
        if brake == "pause":
            set_standing_pause(
                standing.beads_dir, review.task.id, "Wait", now="2026-12-28T12:00:00Z"
            )
        elif brake == "close":
            standing.cancel.store.close([review.task.id], reason="Not needed")
        else:
            standing.chop = replace(standing.chop, standing="other")
    assert review.tick().status == "skipped"
    assert review.asked == [] and review.agents.open == []


def broken_plugin() -> object:
    class Broken:
        def __init__(self) -> None:
            raise RuntimeError("no config")

    return Broken


def silent_plugin() -> object:
    class Silent:
        @hookimpl
        def standing_review_run(self, standing_id: str) -> None:
            del standing_id

    return Silent


def vague_plugin() -> object:
    class Vague:
        @hookimpl
        def standing_review_run(self) -> dict[str, Any]:
            return {"task": "somewhere"}

    return Vague


@pytest.mark.parametrize(
    ("plugins", "says"),
    [
        ([], "no plugin here can review a run"),
        ([object()], "no plugin here can review a run"),
        ([broken_plugin()], "plugin0 could not be loaded: no config"),
        ([silent_plugin()], "no review plugin took the run"),
        ([vague_plugin()], "did not say which task"),
    ],
)
def test_without_a_review_the_job_fails_and_launches_nothing(
    review: ReviewWorld, install: Install, plugins: list[object], says: str
) -> None:
    install(*plugins)
    outcome = review.tick()
    assert outcome.status == "action_failed" and says in str(outcome.error)
    standing = review.agents.standing
    assert standing.launched == [] and standing.runs(review.task) == []
    assert review.agents.open == []
    entry = state.read_chop_run(ROUTINE, "files", str(outcome.run_id))
    assert entry is not None and says in str(entry.error)


def test_disabled_plugins_are_not_asked(
    review: ReviewWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_DISABLE_PLUGIN_STANDING_REVIEW", "1")
    assert "no plugin" in str(review.tick().error)
    assert review.asked == []


def test_a_failed_request_is_an_error_and_the_next_check_asks_again(
    review: ReviewWorld,
) -> None:
    review.fails = "the note is locked"
    assert "the note is locked" in str(review.tick().error)
    assert review.agents.open == []
    review.fails = ""
    assert "asked for a run" in str(review.tick().reason)


def test_a_reviewed_run_has_one_recipe(review: ReviewWorld) -> None:
    review.agents.standing.reports(proposal("update"), proposal("polish"))
    assert "proposed 2" in str(review.tick().error)
    assert review.asked == []


def test_a_crash_while_asking_does_not_lose_the_findings(
    review: ReviewWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = standing_reviewed.request_review

    def crash(*args: Any, **kwargs: Any) -> None:
        ask(*args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(standing_reviewed, "request_review", crash)
        with pytest.raises(KeyboardInterrupt):
            review.tick()
    review.tick()
    [asked] = review.agents.open
    assert asked.items == ["large.py"]


# --- Judging --------------------------------------------------------------------------


def test_the_next_check_judges_the_finished_bead(review: ReviewWorld) -> None:
    review.tick()
    bead = review.draft()
    review.close(bead)
    review.settle(due=False)
    assert review.verdict(bead) == {}

    review.agents.standing.reports(findings=[OTHER])
    review.settle(due=True)
    assert review.verdict(bead)["verdict"] == "fixed"
    assert review.agents.open == []


def test_an_item_that_is_still_false_is_a_miss(review: ReviewWorld) -> None:
    first = review.miss()
    assert notices() == []
    # In review, the task is found again and the miss counts only once.
    assert "still in review" in str(review.tick().reason)
    assert notices() == []

    second = review.miss()
    [notice] = notices()
    assert notice.notes[0] == "Set aside after two misses: large.py"
    assert second.id in notice.notes[2]
    assert first.id != second.id
    outcome = review.tick()
    assert "set aside" in str(outcome.reason)
    context = json.loads(
        (review.agents.standing.tmp_path / "seen-context.json").read_text()
    )
    assert context["set_aside"] == ["large.py"]
    detail = load_standing_detail(
        PROJECT, review.agents.standing.beads_dir, review.task
    )
    assert dict(detail.facts)["Set aside"].startswith("large.py until ")


def test_the_bead_itself_says_how_its_run_ended(
    review: ReviewWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    beads = [review.miss(), review.miss()]
    standing = review.agents.standing
    for bead in beads:
        stored = standing_reviewed.stored_verdict(standing.bead(bead.id))
        assert stored == review.verdict(bead)

    # A machine without the file judges nothing again and sets aside the same.
    monkeypatch.setattr(standing_reviewed, "read_verdicts", lambda *_args: {})
    monkeypatch.setattr(standing_store, "read_verdicts", lambda *_args: {})
    checks = standing.checks
    review.settle(due=True)
    assert standing.checks == checks
    detail = load_standing_detail(PROJECT, standing.beads_dir, review.task)
    assert dict(detail.facts)["Set aside"].startswith("large.py until ")


def test_a_store_that_fails_leaves_the_verdict_for_later(
    review: ReviewWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    review.tick()
    bead = review.draft()
    review.close(bead)

    def fail(*_args: object) -> None:
        raise standing_store.StandingStoreError("offline")

    with monkeypatch.context() as patched:
        patched.setattr(standing_store.StandingStore, "store_verdict", fail)
        review.settle(due=True)
    assert review.verdict(bead) == {}
    review.settle(due=True)
    assert review.verdict(bead)["verdict"] == "missed"


def test_three_misses_pause_the_task(
    review: ReviewWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    review.miss("a.py")
    review.miss("b.py")

    def crash(*_args: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(standing_settle, "save_verdict", crash)
        with pytest.raises(KeyboardInterrupt):
            review.miss("c.py")
    standing = review.agents.standing
    paused = standing.bead(review.task.id).task_type_fields
    assert paused["paused_reason"] == "3 misses in a row" and notices() == []
    for _ in range(2):
        review.settle(due=True)
    [notice] = notices()
    assert f"sase standing resume {review.task.id}" in notice.notes[-1]
    asked = len(review.asked)
    assert "paused" in str(review.tick().reason) and len(review.asked) == asked


def test_work_that_is_sent_back_is_judged_again(review: ReviewWorld) -> None:
    first = review.miss()
    second = review.draft()
    review.close(second)
    review.agents.standing.reports(findings=[])
    review.settle(due=True)
    assert review.verdict(first)["verdict"] == "missed"
    assert review.verdict(second)["verdict"] == "fixed"


@pytest.mark.parametrize("resolution", [Resolution.CANCELED, Resolution.SUPERSEDED])
def test_a_bead_that_was_not_done_is_neither_hit_nor_miss(
    review: ReviewWorld, resolution: Resolution
) -> None:
    review.tick()
    bead = review.draft()
    review.close(bead, resolution)
    review.open_task = ""
    assert "asked for a run" in str(review.tick().reason)
    assert review.verdict(bead) == {}


def test_a_bead_from_before_the_request_is_not_judged(review: ReviewWorld) -> None:
    old = review.draft()
    review.close(old)
    review.tick()
    [asked] = review.agents.open
    later = replace(asked, started_at="2100-01-01T00:00:00+00:00")
    later.save()
    review.settle(due=True)
    assert review.verdict(old) == {} and review.agents.standing.checks == 1


def test_no_other_run_starts_before_the_verdict(
    review: ReviewWorld, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    git(checkout, "init", "-q")
    for number in range(2):
        git(checkout, "commit", "-q", "--allow-empty", "-m", str(number))
    landed = git(checkout, "rev-parse", "HEAD").strip()
    git(checkout, "reset", "-q", "--hard", "HEAD~1")
    standing = review.agents.standing
    standing.chop = replace(
        standing.chop, target={**standing.chop.target, "workspace_dir": str(checkout)}
    )
    asked = review.tick()
    bead = review.draft()
    review.agents.turn(
        "worker", launch_bead_id=bead.id, run_started_at="2026-12-28T12:00:00Z"
    )
    review.agents.end("worker", "completed", landed)
    review.close(bead)
    review.open_task = ""
    # The old checkout still has the large file. That is no reason for another run.
    outcome = review.tick()
    assert f"{bead.id} has no verdict yet" in str(outcome.reason)
    assert len(review.asked) == 1 and landed[:10] in log(asked)
    assert notices() == []

    git(checkout, "reset", "-q", "--hard", landed)
    standing.reports(findings=[])
    review.settle(due=True)
    assert review.verdict(bead)["verdict"] == "fixed"


def test_a_verdict_that_never_comes_is_reported_and_can_be_skipped(
    review: ReviewWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    review.tick()
    bead = review.draft()
    review.agents.turn("worker", launch_bead_id=bead.id)
    review.close(bead)
    review.open_task = ""
    assert "no verdict yet" in str(review.tick().reason) and notices() == []

    real = standing_settle._now
    monkeypatch.setattr(standing_settle, "_now", lambda: real() + timedelta(hours=7))
    for _ in range(2):
        review.settle(due=True)
    [notice] = notices()
    assert bead.id in notice.notes[0] and "has not ended" in notice.notes[1]
    assert f"sase standing resume {review.task.id}" in notice.notes[-1]

    later = (datetime.now(UTC) + timedelta(seconds=2)).isoformat()
    with bead_event_origin("human"):
        set_standing_pause(
            review.agents.standing.beads_dir, review.task.id, None, now=later
        )
    assert "asked for a run" in str(review.tick().reason)
    assert review.verdict(bead) == {}


@pytest.fixture
def wait(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """Make ``wait(hours)`` the time since now, for the next checks."""
    real = standing_settle._now

    def wait(hours: int) -> None:
        later = timedelta(hours=hours)
        monkeypatch.setattr(standing_settle, "_now", lambda: real() + later)

    return wait


UNTRIED = "nothing has tried the fix yet"


@pytest.mark.parametrize(
    ("found", "expected"), [([], "fixed"), ([LARGE], "missed")], ids=["gone", "left"]
)
def test_an_undecided_check_waits_for_two_days_and_then_for_its_answer(
    review: ReviewWorld,
    wait: Callable[[int], None],
    found: list[dict[str, str]],
    expected: str,
) -> None:
    review.tick()
    bead = review.draft()
    review.close(bead)
    review.open_task = ""
    standing = review.agents.standing
    standing.reports(status="undecided", reason=UNTRIED)
    wait(7)
    assert review.tick().status == "no_op"
    assert (review.verdict(bead), len(review.asked), notices()) == ({}, 1, [])

    wait(48)
    for _ in range(2):
        review.tick()
    [notice] = notices()
    assert bead.id in notice.notes[0] and UNTRIED in notice.notes[1]
    assert (review.verdict(bead), len(review.asked)) == ({}, 1)

    standing.reports(findings=found)
    review.settle(due=True)
    assert review.verdict(bead)["verdict"] == expected


def test_an_error_after_an_undecided_check_is_reported_after_six_hours(
    review: ReviewWorld, wait: Callable[[int], None]
) -> None:
    review.tick()
    bead = review.draft()
    review.close(bead)
    standing = review.agents.standing
    standing.reports(status="undecided", reason=UNTRIED)
    wait(7)
    review.settle(due=True)
    assert notices() == []
    standing.reports(status="check_error", reason="GitHub is down")
    review.settle(due=True)
    [notice] = notices()
    assert "GitHub is down" in notice.notes[1]
