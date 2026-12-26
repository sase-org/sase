"""Time check and priority turns of ``artifact_link_backfill`` across ticks.

The real reconcile function runs against fake link stores under a fake clock,
so these tests see the fingerprint comparison, the time check, and the state
each tick leaves for the next one.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import sase.scripts._artifact_link_backfill_jobs as backfill_jobs
import sase.scripts.sase_chop_artifact_link_backfill as backfill_chop
import sase.sdd.artifact_link_backfill as link_backfill
from sase.chops.sdk import ChopResultBuilder
from sase.scripts._artifact_link_backfill_schedule import (
    SCHEDULE_FILENAME,
    BackfillSchedule,
    read_backfill_schedule,
    write_backfill_schedule,
)
from sase.scripts._artifact_link_backfill_state import CURSOR_FILENAME
from sase.sdd._artifact_link_incremental import (
    FULL_PASS_INTERVAL_SECONDS,
    ArtifactLinkReconcileMemo,
)
from sase.sdd.artifact_link_backfill import _ArtifactLinkBackfillReport

from tests._axe_chop_artifact_link_backfill_helpers import (
    _default_no_publication_retry,  # noqa: F401 (registers the autouse fixture)
    _project,
    _runtime_with_logs,
)

_NOW = 1_800_000_000.0
_HOUR = 3_600.0


class _Killed(BaseException):
    """The job process dying in the middle of a full reconcile."""


class _Store:
    def __init__(self, world: _World, project_key: str) -> None:
        self.world = world
        self.project_key = project_key
        self.sidecar_roots: dict[str, Path] = {}
        self.sdd_store = None
        self.inputs = "inputs-1"
        self.full_seconds = 10.0
        self.on_full: Callable[[], None] = lambda: None

    def load_aggregate(self) -> dict[str, Any]:
        return {"generation": 1, "rows": []}

    def reconcile_aggregate(self, *, deadline: float | None = None) -> dict[str, Any]:
        del deadline
        self.world.events.append(f"full:{self.project_key}")
        self.world.clock += self.full_seconds
        self.on_full()
        return {"generation": 2, "rows": []}

    def refresh_projected_aggregate_rows(
        self, *, deadline: float | None = None
    ) -> bool:
        del deadline
        self.world.events.append(f"cheap:{self.project_key}")
        return False


class _World:
    """Hourly ticks over fake projects; ``events`` records the work they did."""

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...]
    ) -> None:
        self.tmp_path = tmp_path
        self.state_dir = tmp_path / "state"
        self.clock = 0.0
        self.wall = _NOW
        self.events: list[str] = []
        self.stores = {name: _Store(self, name) for name in names}
        self.drain_seconds = dict.fromkeys(names, 0.0)
        self.on_drain: Callable[[str], None] = lambda _name: None
        self.drain_deferred: set[str] = set()
        self.log = ""
        projects = [_project(tmp_path, name=name) for name in names]
        monkeypatch.setattr(backfill_chop, "_enabled_project_records", lambda: projects)
        monkeypatch.setattr(
            backfill_jobs,
            "resolve_machine_artifact_link_store",
            lambda project_key, _checkout, **_kwargs: self.stores[project_key],
        )
        monkeypatch.setattr(
            backfill_jobs, "run_artifact_link_backfill_batch", self._sweep
        )
        monkeypatch.setattr(backfill_jobs, "drain_artifact_link_outbox", self._drain)
        monkeypatch.setattr(
            link_backfill, "reconcile_input_fingerprint", lambda store: store.inputs
        )
        monkeypatch.setattr(
            link_backfill, "unrepairable_refs_fingerprint", lambda _store, _refs: "refs"
        )
        monkeypatch.setattr(
            "sase.artifact_cli.link_health.dangling_and_orphaned_artifact_link_refs",
            lambda _store, **_kwargs: (),
        )
        monkeypatch.setattr(
            "sase.sdd._artifact_link_renames.repair_historical_artifact_renames",
            lambda *_args, **_kwargs: SimpleNamespace(
                renames=(), deferred_refs=0, changed_paths=(), skip_diagnostics=()
            ),
        )
        monkeypatch.setattr(backfill_jobs.time, "monotonic", lambda: self.clock)
        monkeypatch.setattr(backfill_jobs.time, "time", lambda: self.wall)

    def _sweep(
        self, store: _Store, **_kwargs: object
    ) -> tuple[_ArtifactLinkBackfillReport, frozenset[str]]:
        self.events.append(f"sweep:{store.project_key}")
        # One error keeps the sweep unrecorded, so every normal turn sweeps.
        return _ArtifactLinkBackfillReport(errors=("again",)), frozenset()

    def _drain(self, *, store: _Store, **kwargs: Any) -> SimpleNamespace:
        name = store.project_key
        self.events.append(f"drain:{name}")
        self.clock += self.drain_seconds[name]
        self.on_drain(name)
        return SimpleNamespace(
            drained=0,
            dropped=0,
            deferred=name in self.drain_deferred,
            stale_checked=bool(kwargs["drop_stale_terminal"]),
        )

    def seed(self, **schedule: Any) -> None:
        write_backfill_schedule(
            self.state_dir / SCHEDULE_FILENAME, BackfillSchedule(**schedule)
        )

    def schedule(self) -> BackfillSchedule:
        return read_backfill_schedule(self.state_dir / SCHEDULE_FILENAME)

    def cursor(self) -> str:
        payload = json.loads((self.state_dir / CURSOR_FILENAME).read_text())
        return str(payload["next_project"])

    def tick(self) -> ChopResultBuilder:
        """Run one tick; ``events`` and ``log`` then describe only this one."""
        self.events = []
        self.wall += _HOUR
        runtime, stdout, stderr = _runtime_with_logs(self.tmp_path)
        try:
            return backfill_chop._run(runtime)
        finally:
            self.log = stdout.getvalue() + stderr.getvalue()

    def killed_tick(self, name: str) -> None:
        """Run a tick that is killed inside *name*'s full reconcile.

        A killed process runs no cleanup, so the state files are put back to
        what they held at that moment.
        """
        at_kill = self.tmp_path / "state-at-kill"

        def die() -> None:
            shutil.copytree(self.state_dir, at_kill)
            raise _Killed

        store = self.stores[name]
        previous, store.on_full = store.on_full, die
        try:
            with pytest.raises(_Killed):
                self.tick()
        finally:
            store.on_full = previous
        shutil.rmtree(self.state_dir)
        at_kill.rename(self.state_dir)


def _work(name: str, *steps: str) -> list[str]:
    return [f"{step}:{name}" for step in steps]


_NORMAL = ("sweep", "drain", "full")


def _vouching_memo(world: _World, name: str) -> ArtifactLinkReconcileMemo:
    """Return the memo a complete reconcile of *name*'s current inputs leaves."""
    memo = ArtifactLinkReconcileMemo()
    link_backfill.reconcile_and_repair_artifact_links(
        world.stores[name],  # type: ignore[arg-type]
        memo=memo,
        now=world.wall,
    )
    world.clock = 0.0
    return memo


def test_a_publish_in_the_same_tick_cannot_start_a_full_pass_it_cannot_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded fingerprint looked good until this tick's own drain."""
    world = _World(tmp_path, monkeypatch, ("p1", "p2"))
    memo = _vouching_memo(world, "p1")
    world.seed(reconcile_seconds={"p1": 60.0}, reconcile_memos={"p1": memo})
    world.drain_seconds["p1"] = 170.0

    def publish(name: str) -> None:
        if name == "p1":
            world.stores["p1"].inputs = "inputs-2"

    world.on_drain = publish
    result = world.tick()

    assert world.events == [
        *_work("p1", "sweep", "drain"),
        *_work("p2", "drain"),  # p1 used up the sweep's own budget
    ]
    assert "p1: deferred reconcile/repair: needs ~60s, 70s left" in world.log
    assert result.counters["deferred_projects"] == 2
    schedule = world.schedule()
    assert schedule.has_reconcile_priority("p1")
    assert schedule.reconcile_seconds == {"p1": 60.0}
    assert schedule.reconcile_started_at == {}
    assert world.cursor() == "p1"


@pytest.mark.parametrize(
    ("age", "expected"),
    [(_HOUR, "cheap"), (FULL_PASS_INTERVAL_SECONDS, None)],
    ids=["matching", "daily-due"],
)
def test_a_matching_fingerprint_needs_no_minimum_time_until_the_daily_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    age: float,
    expected: str | None,
) -> None:
    world = _World(tmp_path, monkeypatch, ("p1",))
    memo = _vouching_memo(world, "p1")
    world.seed(reconcile_seconds={"p1": 60.0}, reconcile_memos={"p1": memo})
    world.wall += age - _HOUR
    world.drain_seconds["p1"] = 230.0

    result = world.tick()

    ran = [event for event in world.events if not event.startswith(("sweep", "drain"))]
    assert ran == ([f"{expected}:p1"] if expected else [])
    assert result.counters["deferred_projects"] == (0 if expected else 1)


def test_an_estimate_too_big_for_the_budget_still_gets_its_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, monkeypatch, ("p1", "p2"))
    world.seed(reconcile_seconds={"p1": 500.0}, stale_checked_at={"p1": 1.0})
    world.stores["p1"].full_seconds = 200.0

    world.tick()
    assert world.events == [*_work("p1", "sweep", "drain"), *_work("p2", *_NORMAL)]
    checked_at = world.schedule().stale_checked_at["p1"]

    world.clock = 0.0
    world.stores["p1"].inputs = "inputs-2"
    world.wall += 48 * _HOUR
    world.tick()

    # The whole budget goes to p1's full pass; its queued rows and the overdue
    # stale check wait for its next turn.
    assert world.events[:1] == _work("p1", "full")
    assert "p1: sweep and drain skipped (reconcile priority)" in world.log
    schedule = world.schedule()
    assert schedule.stale_checked_at["p1"] == checked_at
    assert not schedule.has_reconcile_priority("p1")
    assert schedule.reconcile_seconds["p1"] == pytest.approx(0.7 * 500 + 0.3 * 200)

    world.tick()
    assert _work("p1", "sweep", "drain") == [
        event for event in world.events if event in _work("p1", "sweep", "drain")
    ]
    assert world.schedule().stale_checked_at["p1"] > checked_at


def test_a_kill_in_a_full_pass_earns_one_priority_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, monkeypatch, ("p1", "p2"))

    world.killed_tick("p1")
    assert world.events == _work("p1", *_NORMAL)
    assert set(world.schedule().reconcile_started_at) == {"p1"}
    assert world.cursor() == "p1"

    world.tick()
    assert "p1: previous reconcile did not finish; prioritizing it" in world.log
    assert world.events == [*_work("p1", "full"), *_work("p2", *_NORMAL)]
    assert world.schedule().reconcile_started_at == {}


def test_a_kill_in_a_priority_turn_moves_on_and_the_drain_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, monkeypatch, ("p1", "p2", "p3"))
    world.killed_tick("p1")

    world.killed_tick("p1")
    assert world.events == _work("p1", "full")
    assert world.cursor() == "p2"

    world.tick()
    assert "p1: previous reconcile did not finish; its priority turn is spent" in (
        world.log
    )
    assert world.events == [
        *_work("p2", *_NORMAL),
        *_work("p3", *_NORMAL),
        *_work("p1", *_NORMAL),
    ]

    # The normal turn wiped the slate: a later kill earns a new priority turn.
    world.stores["p2"].inputs = world.stores["p1"].inputs = "inputs-2"
    world.killed_tick("p1")
    assert world.schedule().reconcile_priority_spent == {}
    world.tick()
    assert world.events[0] == "full:p1"


@pytest.mark.parametrize("failure", ["raises", "times_out"])
def test_a_failed_priority_turn_moves_on_and_the_drain_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    world = _World(tmp_path, monkeypatch, ("p1", "p2"))
    world.seed(reconcile_priority={"p1": True})
    store = world.stores["p1"]

    def fail() -> None:
        # Either way the turn uses up the whole budget.
        world.clock = 241.0
        if failure == "raises":
            raise RuntimeError("event store is unreadable")

    store.on_full = fail
    world.tick()
    assert world.events == _work("p1", "full")
    assert world.cursor() == "p2"
    schedule = world.schedule()
    assert not schedule.has_reconcile_priority("p1")
    assert schedule.reconcile_started_at == {}
    assert "p1" not in schedule.reconcile_seconds

    store.on_full = lambda: None
    world.clock = 0.0
    world.tick()
    assert world.events == [*_work("p2", *_NORMAL), *_work("p1", *_NORMAL)]


def test_an_interrupted_pass_does_not_jump_an_earlier_deferred_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, monkeypatch, ("p1", "p2", "p3"))
    world.drain_deferred = {"p1"}

    world.killed_tick("p2")
    assert world.events == [*_work("p1", "sweep", "drain"), *_work("p2", *_NORMAL)]
    assert world.cursor() == "p1"

    world.drain_deferred = set()
    world.tick()
    assert world.events[:3] == _work("p1", *_NORMAL)
    # p2 is not first, so it takes a normal turn and keeps no debt afterwards.
    assert world.events[3:6] == _work("p2", *_NORMAL)
    assert not world.schedule().has_reconcile_priority("p2")
