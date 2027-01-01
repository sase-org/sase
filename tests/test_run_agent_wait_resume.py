"""A runner that starts again takes its wait up where it stopped.

Each test drives the real barrier on a clock that only its sleeps move. A
"boot" is one call of the barrier for the same turn; a cut ends one the way a
loss of power does, without a chance to clean up.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.actions.agents._directive_persistence_models import (
    AgentDirectivePersistenceSpec,
    WaitingMarkerPatch,
)
from sase.ace.tui.actions.agents._directive_persistence_update import (
    persist_agent_directive_update,
)
from sase.axe import run_agent_wait_markers, run_agent_wait_slots
from sase.axe.run_agent_wait import wait_for_dependencies
from sase.axe.run_agent_wait_progress import (
    has_unfinished_wait,
    iso_time,
    load_saved_wait,
    save_lean_wait_release,
)

from tests._runner_slot_fixtures import artifact, record

START = 1_800_000_000.0
TIMESTAMP = "20270115080000"


class _PowerCut(BaseException):
    """The machine is gone; no handler of the runner gets to run."""


class _Turn:
    """One turn's artifacts and the clock of the machine it waits on."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.now = START
        self.killed = False
        self.handoffs: list[tuple[str, float | None, float]] = []
        self.meta: dict[str, Any] = {"pid": 1}
        (directory / "agent_meta.json").write_text(json.dumps(self.meta))

    @property
    def waiting(self) -> dict[str, Any]:
        return json.loads((self.directory / "waiting.json").read_text())

    @property
    def saved_meta(self) -> dict[str, Any]:
        return json.loads((self.directory / "agent_meta.json").read_text())

    def edit(self, **fields: object) -> None:
        marker = {**self.waiting, **fields}
        (self.directory / "waiting.json").write_text(json.dumps(marker))

    def release(self, **payload: object) -> None:
        """Publish ``ready.json`` now, as ``wait_checks`` or "run now" does."""
        ready = self.directory / "ready.json"
        ready.write_text(json.dumps(payload))
        os.utime(ready, (self.now, self.now))

    def boot(
        self,
        names: list[str] | None = None,
        *,
        cut_at: float | None = None,
        at: dict[float, Callable[[], object]] | None = None,
        handoff: bool = False,
        **wait: Any,
    ) -> bool:
        """Wait in a new process, which the power cut ends at *cut_at*."""
        events = dict(at or {})

        def sleep(seconds: float) -> None:
            self.now += seconds
            for moment in sorted(events):
                if self.now >= moment:
                    events.pop(moment)()
            if cut_at is not None and self.now >= cut_at:
                raise _PowerCut

        def hand_off(mode: str, deadline: float | None, since: float) -> bool:
            self.handoffs.append((mode, deadline, since))
            return True

        self.meta = {"pid": self.meta["pid"] + 1}
        with self._machine(sleep):
            return wait_for_dependencies(
                names or [],
                str(self.directory),
                "work",
                TIMESTAMP,
                self.meta,
                lean_wait_handoff=hand_off if handoff else None,
                **wait,
            )

    def lose_power(self, names: list[str] | None = None, **kwargs: Any) -> None:
        with pytest.raises(_PowerCut):
            self.boot(names, **kwargs)

    @contextmanager
    def _machine(self, sleep: Callable[[float], None]) -> Iterator[None]:
        with (
            patch("sase.axe.run_agent_wait.time.time", side_effect=lambda: self.now),
            patch(
                "sase.axe.run_agent_wait.time.monotonic", side_effect=lambda: self.now
            ),
            patch("sase.axe.run_agent_wait.time.sleep", side_effect=sleep),
            patch(
                "sase.axe.run_agent_wait.was_killed", side_effect=lambda: self.killed
            ),
            patch("sase.axe.run_agent_wait.mark_lifecycle_phase"),
            patch("sase.axe.run_agent_wait.release_idle_memory"),
        ):
            yield


@pytest.fixture
def turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Turn:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    directory = tmp_path / ".sase/projects/proj/artifacts/ace-run" / TIMESTAMP
    directory.mkdir(parents=True)
    return _Turn(directory)


def _epoch(value: object) -> float:
    return datetime.fromisoformat(str(value)).timestamp()


# --- Timers -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("back_at", "starts_at"),
    [(100.0, 300.0), (299.0, 300.0), (300.0, 300.0), (90_000.0, 90_000.0)],
    ids=["early", "just-before", "at-the-deadline", "long-after"],
)
def test_a_duration_counts_the_time_that_the_machine_was_off(
    turn: _Turn, back_at: float, starts_at: float
) -> None:
    turn.lose_power(duration=300, cut_at=START + 60)
    assert turn.waiting["wait_duration"] == 300
    assert _epoch(turn.waiting["wait_until"]) == START + 300

    turn.now = START + back_at
    blocked = turn.boot(duration=300)

    assert turn.now == START + starts_at
    assert blocked is (back_at < 300)
    assert turn.saved_meta["wait_release_source"] == "timer"
    assert not (turn.directory / "waiting.json").exists()


def test_a_duration_survives_any_number_of_boots(turn: _Turn) -> None:
    for minute in (1, 2, 3):
        turn.lose_power(duration=300, cut_at=START + 60 * minute)
        turn.now += 30

    turn.boot(duration=300)

    assert turn.now == START + 300


@pytest.mark.parametrize(
    ("back_at", "starts_at"), [(599.0, 600.0), (600.0, 600.0), (900.0, 900.0)]
)
def test_an_absolute_time_stays_the_same(
    turn: _Turn, back_at: float, starts_at: float
) -> None:
    turn.lose_power(wait_until=iso_time(START + 600), cut_at=START + 60)

    turn.now = START + back_at
    # The same "1430" in the prompt means tomorrow once the time has passed.
    turn.boot(wait_until=iso_time(START + 600 + 86_400))

    assert turn.now == START + starts_at


def test_a_shutdown_keeps_the_deadline(turn: _Turn) -> None:
    """The runner gets to handle the signal, but nobody asked it to stop."""

    def shut_down() -> None:
        turn.killed = True

    with pytest.raises(SystemExit) as exit_info:
        turn.boot(duration=300, at={START + 60: shut_down})
    assert exit_info.value.code == 143
    assert "wait_completed_at" not in turn.saved_meta

    turn.killed = False
    turn.now = START + 200
    turn.boot(duration=300)

    assert turn.now == START + 300


def test_a_wait_from_before_the_deadline_was_saved_starts_its_clock_once(
    turn: _Turn,
) -> None:
    turn.lose_power(duration=300, cut_at=START + 60)
    marker = turn.waiting
    del marker["wait_until"]
    (turn.directory / "waiting.json").write_text(json.dumps(marker))

    turn.lose_power(duration=300, cut_at=turn.now + 100)
    turn.boot(duration=300)

    assert turn.now == START + 360


@pytest.mark.parametrize(
    ("wait", "mode"),
    [
        ({"duration": 3600}, "duration"),
        ({"wait_until": iso_time(START + 3600)}, "until"),
    ],
)
def test_the_lean_waiter_gets_the_saved_deadline_on_every_boot(
    turn: _Turn, wait: dict[str, Any], mode: str
) -> None:
    assert turn.boot(handoff=True, **wait) is True
    turn.now = START + 1800
    assert turn.boot(handoff=True, **wait) is True

    # The first handoff was 30 seconds in, and changed nothing about the wait.
    assert [(m, deadline) for m, deadline, _since in turn.handoffs] == [
        (mode, START + 3600),
        (mode, START + 3600),
    ]


# --- Dependencies and a time floor --------------------------------------------


def test_the_clock_behind_dependencies_starts_at_their_release(turn: _Turn) -> None:
    turn.lose_power(["dep"], duration=300, cut_at=START + 1000)
    assert "wait_until" not in turn.waiting

    turn.now = START + 5000
    turn.boot(
        ["dep"],
        duration=300,
        at={START + 5100: lambda: turn.release(dependencies_satisfied_at=START)},
    )

    assert turn.now == START + 5400
    assert turn.saved_meta["wait_release_source"] == "ready_json"


@pytest.mark.parametrize(
    ("back_at", "starts_at"), [(399.0, 400.0), (400.0, 400.0), (4000.0, 4000.0)]
)
@pytest.mark.parametrize("ready_marker", ["kept", "lost"])
def test_a_release_before_the_restart_counts(
    turn: _Turn, back_at: float, starts_at: float, ready_marker: str
) -> None:
    release = {START + 100: lambda: turn.release(dependencies_satisfied_at=START + 40)}
    turn.lose_power(["dep"], duration=300, cut_at=START + 150, at=release)
    assert turn.waiting["dependency_release"] == {
        "released_at": START + 100,
        "source": "ready_json",
        "dependencies_satisfied_at": START + 40,
    }
    if ready_marker == "lost":
        (turn.directory / "ready.json").unlink()

    turn.now = START + back_at
    turn.boot(["dep"], duration=300)

    assert turn.now == START + starts_at
    assert turn.saved_meta["wait_release_source"] == "ready_json"
    assert turn.saved_meta["wait_release_latency_s"] == 60


def test_a_release_counts_in_front_of_an_absolute_time(turn: _Turn) -> None:
    until = iso_time(START + 1000)
    turn.lose_power(
        ["dep"],
        wait_until=until,
        cut_at=START + 200,
        at={START + 100: lambda: turn.release(unwait=True)},
    )
    (turn.directory / "ready.json").unlink()

    turn.now = START + 500
    turn.boot(["dep"], wait_until=iso_time(START + 1000 + 86_400))

    assert turn.now == START + 1000
    assert turn.saved_meta["wait_release_source"] == "manual"


@pytest.mark.parametrize(("back_at", "starts_at"), [(250.0, 400.0), (900.0, 900.0)])
def test_a_release_that_no_runner_saw_counts_from_when_it_was_published(
    turn: _Turn, back_at: float, starts_at: float
) -> None:
    turn.lose_power(["dep"], duration=300, cut_at=START + 100)
    turn.now = START + 100
    turn.release()

    turn.now = START + back_at
    turn.boot(["dep"], duration=300)

    assert turn.now == START + starts_at


def test_a_deadline_from_before_the_release_was_saved_is_kept(turn: _Turn) -> None:
    turn.lose_power(["dep"], duration=300, cut_at=START + 10)
    turn.edit(wait_until=iso_time(START + 300))

    turn.now = START + 200
    turn.boot(["dep"], duration=300)

    assert turn.now == START + 300


def _lean_release(turn: _Turn, released_at: float) -> dict[str, Any]:
    return {
        "version": 1,
        "outcome": "released",
        "artifacts_dir": str(turn.directory),
        "release_source": "runner_fallback",
        "dependencies_satisfied_at": released_at - 5,
        "released_at": released_at,
        "killed_at": None,
    }


def test_the_lean_waiters_release_is_saved_before_the_bootstrap(turn: _Turn) -> None:
    assert turn.boot(["dep"], duration=300, handoff=True) is True
    result = _lean_release(turn, START + 100)

    with patch("sase.axe.run_agent_wait.time.time", return_value=START + 100):
        save_lean_wait_release(str(turn.directory), TIMESTAMP, result)
    # The power goes during the bootstrap, and the result with it.
    turn.now = START + 250
    turn.boot(["dep"], duration=300)

    assert turn.now == START + 400
    assert turn.saved_meta["wait_release_source"] == "runner_fallback"
    assert turn.saved_meta["wait_release_latency_s"] == 5


def test_the_lean_waiters_release_starts_the_clock_once(turn: _Turn) -> None:
    turn.boot(["dep"], duration=300, handoff=True)
    turn.now = START + 100
    turn.lose_power(
        ["dep"],
        duration=300,
        cut_at=START + 150,
        lean_wait_result=_lean_release(turn, START + 100),
    )

    turn.now = START + 390
    turn.boot(["dep"], duration=300)

    assert turn.now == START + 400


# --- What the marker knows and the prompt does not ----------------------------


def test_dependencies_come_from_the_marker_as_it_was(turn: _Turn) -> None:
    """Pins, epic follows, resolved names and edits are only written there."""
    turn.lose_power(["planner"], wait_for_epics_of=["planner"], cut_at=START + 10)
    turn.edit(
        waiting_for=["planner", "added-later"],
        wait_for_artifacts=[{"name": "planner--2", "target": "turn"}],
        wait_for_beads=["sase-7k"],
        resolved_deps=["planner"],
        wait_epic_follows=[{"target": "planner", "state": "following"}],
        wait_priority=3,
        wait_priority_explicit=True,
    )
    before = (turn.directory / "waiting.json").read_bytes()
    seen: list[bytes] = []

    def look() -> None:
        seen.append((turn.directory / "waiting.json").read_bytes())
        turn.release()

    with patch(
        "sase.axe.run_agent_wait.resolve_initial_wait_release",
        side_effect=AssertionError("the prompt must not be resolved again"),
    ):
        turn.boot(["planner"], at={turn.now + 5: look})

    assert seen == [before]
    assert not (turn.directory / "waiting.json").exists()


def test_a_dependency_that_finished_meanwhile_is_found_at_once(turn: _Turn) -> None:
    turn.lose_power(["dep"], cut_at=START + 10)
    before = turn.now

    with patch(
        "sase.axe.run_agent_wait.waiting_marker_dependencies_resolved",
        return_value=True,
    ):
        blocked = turn.boot(["dep"], project_name="proj")

    assert blocked is False
    assert turn.now == before
    assert turn.saved_meta["wait_release_source"] == "runner_fallback"


def test_run_now_counts_although_the_prompt_waits_for_nothing_any_more(
    turn: _Turn,
) -> None:
    turn.lose_power(["dep"], cut_at=START + 10)
    turn.release(unwait=True)
    assert has_unfinished_wait(str(turn.directory), TIMESTAMP)

    assert turn.boot() is False

    assert turn.saved_meta["wait_release_source"] == "manual"
    assert not has_unfinished_wait(str(turn.directory), TIMESTAMP)
    assert not (turn.directory / "ready.json").exists()


@pytest.mark.parametrize(
    "marker",
    [
        '{"waiting_for": ["dep"], "timest',
        "[]",
        json.dumps({"waiting_for": ["dep"], "timestamp": "20200101000000"}),
        json.dumps({"timestamp": TIMESTAMP, "wait_duration": "soon"}),
        json.dumps({"timestamp": TIMESTAMP, "wait_until": "soon"}),
        json.dumps({"timestamp": TIMESTAMP, "wait_duration": True}),
    ],
)
def test_a_marker_that_proves_nothing_is_built_again(turn: _Turn, marker: str) -> None:
    (turn.directory / "waiting.json").write_text(marker)
    assert load_saved_wait(str(turn.directory), TIMESTAMP) is None

    turn.boot(duration=60)

    assert turn.now == START + 60


@pytest.mark.parametrize(
    "withdrawal",
    [
        {"cancelled_by_hijack": True, "hijack_id": "h1"},
        {"withdrawn_by_bead_cancel": {"canceled_bead_id": "sase-1"}},
    ],
)
@pytest.mark.parametrize(
    ("names", "wait"),
    [(["dep"], {}), (["dep"], {"duration": 60}), ([], {"duration": 60})],
)
def test_a_withdrawn_wait_never_releases(
    turn: _Turn, names: list[str], wait: dict[str, Any], withdrawal: dict[str, Any]
) -> None:
    turn.lose_power(names, cut_at=START + 10, **wait)
    turn.edit(**withdrawal)
    before = turn.waiting
    turn.release()

    turn.now = START + 1000
    turn.lose_power(names, cut_at=START + 9000, **wait)

    assert turn.waiting == before
    assert "wait_completed_at" not in turn.saved_meta


def test_a_wait_withdrawn_while_its_time_runs_out_does_not_release(
    turn: _Turn,
) -> None:
    turn.lose_power(
        duration=60,
        at={START + 30: lambda: turn.edit(cancelled_by_hijack=True, hijack_id="h1")},
        cut_at=START + 600,
    )

    assert turn.waiting["cancelled_by_hijack"] is True
    assert "wait_completed_at" not in turn.saved_meta


# --- The end of a wait --------------------------------------------------------


@pytest.mark.parametrize("left", [("waiting.json", "ready.json"), ("ready.json",)])
def test_markers_of_a_completed_wait_are_cleared(
    turn: _Turn, left: tuple[str, ...]
) -> None:
    """The power went after the wait was recorded and before its markers went."""
    turn.lose_power(["dep"], cut_at=START + 10)
    turn.release()
    kept = {name: (turn.directory / name).read_text() for name in left}
    turn.boot(["dep"])
    completed_at = turn.saved_meta["wait_completed_at"]
    for name, text in kept.items():
        (turn.directory / name).write_text(text)

    assert turn.boot(["dep"]) is False

    assert turn.saved_meta["wait_completed_at"] == completed_at
    assert not (turn.directory / "waiting.json").exists()
    assert not (turn.directory / "ready.json").exists()


@pytest.mark.parametrize("recorded", [True, False])
def test_the_place_in_the_queue_outlasts_a_completed_wait(
    turn: _Turn, recorded: bool
) -> None:
    if recorded:
        meta = {"pid": 1, "wait_completed_at": "2027-01-15T08:00:00+00:00"}
        (turn.directory / "agent_meta.json").write_text(json.dumps(meta))
    queued = {
        "timestamp": TIMESTAMP,
        "slot_requested_at": "2027-01-15T08:00:00+00:00",
        "eligible_since": "2027-01-15T08:01:00+00:00",
        "wait_priority": 4,
        "wait_priority_explicit": True,
        "queue_weight": 0.5,
        "queue_weight_explicit": True,
        "queue_capacity_multiplier": 1.5,
    }
    (turn.directory / "waiting.json").write_text(json.dumps(queued))
    (turn.directory / "ready.json").write_text("{}")

    assert turn.boot(["dep"], duration=300) is False

    assert turn.waiting == queued
    assert not has_unfinished_wait(str(turn.directory), TIMESTAMP)
    assert turn.now == START


def test_a_queue_edited_while_parked_comes_back_as_it_was(tmp_path: Path) -> None:
    running = artifact(tmp_path, "20270115070000", 100)
    waiter = artifact(
        tmp_path, TIMESTAMP, 101, wait_completed_at="2027-01-15T08:00:00+00:00"
    )

    def poll() -> tuple[str | None, bool]:
        """Ask for a slot with what the prompt said when the agent launched."""
        return run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(waiter),
            cl_name="work",
            timestamp=TIMESTAMP,
            directive_threshold=1,
            directive_priority=2,
            directive_queue_weight=1.0,
            claim=lambda: "unexpected",
        )

    with (
        patch.object(
            run_agent_wait_slots,
            "_scan_runner_slot_records",
            side_effect=lambda: [record(running, started=True), record(waiter)],
        ),
        patch.object(run_agent_wait_slots, "is_process_alive", return_value=True),
        patch.object(run_agent_wait_slots, "get_max_running_agents", return_value=1),
        patch.object(
            run_agent_wait_markers, "update_agent_artifact_index_for_marker_mutation"
        ),
        patch("sase.axe.run_agent_wait.mark_lifecycle_phase"),
        patch.dict("os.environ", {"SASE_HOME": str(tmp_path / ".sase")}),
    ):
        assert poll() == (None, True)
        parked = json.loads((waiter / "waiting.json").read_text())
        persist_agent_directive_update(
            AgentDirectivePersistenceSpec(
                artifacts_dir=waiter,
                waiting_marker=WaitingMarkerPatch(
                    update_wait_runners=True,
                    queue_capacity_multiplier=1.5,
                    update_wait_priority=True,
                    wait_priority=7,
                    update_queue_weight=True,
                    # The edited budget of 1.5x rounds up to 2 units.
                    queue_weight=1.25,
                    queue_weight_explicit=True,
                ),
            )
        )
        assert not wait_for_dependencies(
            ["dep"], str(waiter), "work", TIMESTAMP, {"pid": 102}, duration=300
        )
        assert poll() == (None, False)

    marker = json.loads((waiter / "waiting.json").read_text())
    assert marker["slot_requested_at"] == parked["slot_requested_at"]
    assert (marker["wait_priority"], marker["wait_priority_explicit"]) == (7, True)
    assert (marker["queue_weight"], marker["queue_weight_explicit"]) == (1.25, True)
    assert marker["queue_capacity_multiplier"] == 1.5
    assert "queue_capacity" not in marker


@pytest.mark.parametrize("restarted", [False, True])
def test_the_deference_window_runs_on_across_a_restart(
    tmp_path: Path, restarted: bool
) -> None:
    waiter = artifact(tmp_path, TIMESTAMP, 101)
    better = artifact(tmp_path, "20270115080001", 102)
    eligible_since = datetime.now(UTC) - timedelta(seconds=10)
    (waiter / "waiting.json").write_text(
        json.dumps(
            {
                "timestamp": TIMESTAMP,
                "slot_requested_at": "2026-01-15T08:00:00+00:00",
                "eligible_since": eligible_since.isoformat(),
                "wait_priority": 20,
                "wait_priority_explicit": True,
            }
        )
    )
    with (
        patch.object(
            run_agent_wait_slots,
            "_scan_runner_slot_records",
            side_effect=lambda: [record(waiter), record(better, meta_wait_priority=10)],
        ),
        patch.object(run_agent_wait_slots, "is_process_alive", return_value=True),
        patch.object(
            run_agent_wait_slots,
            "get_runner_slot_deference_seconds_per_step",
            return_value=60,
        ),
        patch.object(
            run_agent_wait_slots,
            "get_runner_slot_deference_max_seconds",
            return_value=600,
        ),
        patch.object(
            run_agent_wait_markers, "update_agent_artifact_index_for_marker_mutation"
        ),
        patch("sase.axe.run_agent_wait.mark_lifecycle_phase"),
        patch.dict("os.environ", {"SASE_HOME": str(tmp_path / ".sase")}),
    ):
        if restarted:
            wait_for_dependencies(
                ["dep"], str(waiter), "work", TIMESTAMP, {"pid": 103}, duration=300
            )
        claimed, _parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(waiter),
            cl_name="work",
            timestamp=TIMESTAMP,
            directive_threshold=9,
            directive_priority=20,
            claim=lambda: "unexpected",
        )

    assert claimed is None
    marker = json.loads((waiter / "waiting.json").read_text())
    assert marker["eligible_since"] == eligible_since.isoformat()
    assert marker["slot_requested_at"] == "2026-01-15T08:00:00+00:00"


def test_an_interrupted_write_keeps_the_marker_before_it(turn: _Turn) -> None:
    turn.lose_power(duration=300, cut_at=START + 10)
    before = turn.waiting

    with (
        patch("sase.core.atomic_json.os.replace", side_effect=OSError("disk")),
        pytest.raises(OSError, match="disk"),
    ):
        run_agent_wait_markers.write_waiting_marker(
            str(turn.directory), {"waiting_for": []}
        )

    assert turn.waiting == before
    assert sorted(p.name for p in turn.directory.glob(".waiting*")) == []
