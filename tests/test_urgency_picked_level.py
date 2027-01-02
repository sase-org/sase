"""A level picked for an agent that already runs or waits in the queue."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sase.axe.agent_meta import live_plan_successor_meta
from sase.axe.run_agent_directive_metadata_preserved import preserved_agent_metadata
from sase.macro.directive_edit import pick_prompt_urgency
from sase.ops.commands._agent_directive import _spec_from_payload
from sase.ace.tui.actions.agents._directive_persistence import (
    persist_agent_directive_update,
)
from tests._queue_role_weight_helpers import machine, planner, read_turn
from tests._urgency_helpers import LIMIT, Runner, UrgentMachine, busy, worker


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    UrgentMachine(monkeypatch)
    busy(tmp_path / ".sase", 48)
    return tmp_path / ".sase"


@pytest.fixture(autouse=True)
def _limit() -> Iterator[None]:
    with machine(LIMIT):
        yield


def _pick(path: Path, level: int | None, **clear: bool) -> None:
    """Save *level* as the wait editor's command does."""
    clear = {"clear_capacity": level is not None, **clear}
    clear.setdefault("clear_priority", level is not None)
    persist_agent_directive_update(
        _spec_from_payload(
            {"urgency": {"level": level, **clear}}, artifacts_dir=str(path)
        )
    )


def _queued(home: Path, prompt: str, **directives: Any) -> Runner:
    turn = Runner(worker(home, prompt), **directives)
    (turn.path / "raw_prompt.md").write_text(prompt, "utf-8")
    assert not turn.poll()
    return turn


def test_a_queued_turn_takes_the_picked_level_at_its_next_check(home: Path) -> None:
    turn = _queued(home, "Do work")
    assert turn.admission_limit() == 24

    _pick(turn.path, 2)
    # The screens name the level before the runner looks again.
    assert turn.marker()["urgency_level"] == 2
    assert not turn.poll()

    marker = turn.marker()
    assert turn.admission_limit() == 28
    assert (marker["queue_capacity"], marker["wait_priority"]) == (28, 8)
    assert turn.meta["urgency_level"] == 2
    assert turn.meta["urgency_source"] == "typed"
    assert (turn.path / "raw_prompt.md").read_text("utf-8") == "%urgency:2\nDo work"


def test_a_picked_level_replaces_a_typed_limit_and_priority(home: Path) -> None:
    turn = _queued(
        home,
        "%queue(8, priority=3) Do work",
        directive_threshold=8,
        directive_priority=3,
    )
    assert turn.admission_limit() == 8

    _pick(turn.path, 1)
    for _ in range(2):
        assert not turn.poll()
    assert turn.admission_limit() == 32
    marker = turn.marker()
    assert (marker["urgency_level"], marker["wait_priority"]) == (1, 5)
    assert marker["urgency_capacity"] is marker["urgency_priority"] is True
    assert "%queue" not in (turn.path / "raw_prompt.md").read_text("utf-8")


def test_a_picked_level_replaces_the_role_line_of_the_turn(home: Path) -> None:
    turn = _queued(home, "%queue(12, role=worker) Do work")
    assert turn.admission_limit() == 12
    _pick(turn.path, 2)
    assert not turn.poll()
    assert turn.admission_limit() == 28


def test_a_limit_typed_with_the_level_counts_before_it(home: Path) -> None:
    turn = _queued(
        home,
        "%queue(8) Do work",
        directive_threshold=8,
    )
    _pick(turn.path, 2, clear_capacity=False)
    assert not turn.poll()
    assert turn.admission_limit() == 8
    marker = turn.marker()
    assert "urgency_capacity" not in marker
    # The level still supplies the priority that nobody typed.
    assert marker["wait_priority"] == 8


def test_removing_the_level_brings_the_default_level_back(home: Path) -> None:
    turn = _queued(home, "%u:1 Do work")
    assert turn.admission_limit() == 32
    _pick(turn.path, None)
    assert not turn.poll()
    assert turn.admission_limit() == 24
    assert "urgency_level" not in read_turn(turn.path)
    assert "urgency_level" not in turn.meta
    assert (turn.path / "raw_prompt.md").read_text("utf-8").strip() == "Do work"


def test_a_picked_level_outlives_a_restart_of_the_runner(home: Path) -> None:
    turn = _queued(home, "%u:4 Do work")
    _pick(turn.path, 2)
    kept = preserved_agent_metadata(str(turn.path))
    assert (kept["urgency_level"], kept["urgency_picked"]) == (2, True)
    _pick(turn.path, None)
    assert "urgency_level" not in preserved_agent_metadata(str(turn.path))


def test_later_turns_of_a_running_planner_take_the_level(home: Path) -> None:
    path = planner(home, "20261229120300", name="plan")
    _pick(path, 2)
    meta = read_turn(path)
    assert (meta["urgency_level"], meta["urgency_source"]) == (2, "typed")
    assert not (path / "waiting.json").exists()

    # Its runner kept the metadata from before in memory.
    stale = {
        key: value for key, value in meta.items() if not key.startswith("urgency_")
    }
    seeded = live_plan_successor_meta(str(path), stale)
    assert seeded["urgency_level"] == 2
    assert "urgency_picked" not in seeded


def test_a_level_picked_in_a_jobs_session_still_covers_its_planner(home: Path) -> None:
    path = planner(
        home,
        "20261229120300",
        name="plan",
        urgency_level=5,
        urgency_source="job",
    )
    _pick(path, 2)
    assert read_turn(path)["urgency_source"] == "job"


@pytest.mark.parametrize("level", [-1, True, "2"])
def test_a_bad_level_is_refused(level: object) -> None:
    with pytest.raises(ValueError, match="urgency level"):
        _spec_from_payload({"urgency": {"level": level}}, artifacts_dir="/nowhere")


@pytest.mark.parametrize(
    ("prompt", "level", "clear", "expected"),
    [
        ("go", 2, {}, "%urgency:2 go"),
        ("%u:4 go", 2, {}, "%urgency:2 go"),
        ("%u:4 go", None, {}, "go"),
        (
            "%queue(8, priority=3, weight=2) go",
            2,
            {"clear_capacity": True, "clear_priority": True},
            "%urgency:2 %queue(weight=2) go",
        ),
        (
            "%queue(8, priority=3) go",
            2,
            {"clear_priority": True},
            "%urgency:2 %queue(capacity=8) go",
        ),
    ],
)
def test_the_prompt_says_the_same(
    prompt: str, level: int | None, clear: dict[str, bool], expected: str
) -> None:
    assert sorted(pick_prompt_urgency(prompt, level, **clear).split()) == sorted(
        expected.split()
    )


def test_role_lines_stay_in_the_prompt() -> None:
    edited = pick_prompt_urgency(
        "%queue(8) %queue(4, role=reviewer) go", 2, clear_capacity=True
    )
    assert "role=reviewer" in edited and "%queue(8)" not in edited
