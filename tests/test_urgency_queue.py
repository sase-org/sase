"""The queue check looks a turn's urgency level up through the current profile."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.axe import run_agent_wait_slots
from sase.core.runner_slots.role_grant import GRANT_QUEUED, new_role_grant
from sase.core.runner_slots.urgency import clear_urgency_profile, set_urgency_profile
from tests._queue_role_weight_helpers import (
    boot_turn,
    machine,
    read_turn,
    write_turn,
)
from tests._urgency_helpers import (
    CODER,
    LEVELS,
    LIMIT,
    Runner,
    UrgentMachine,
    busy,
    levels_with,
    worker,
)

_LEVEL_KEYS = ("urgency_level", "urgency_capacity", "urgency_priority")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return tmp_path / ".sase"


@pytest.fixture(autouse=True)
def urgent(home: Path, monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    return UrgentMachine(monkeypatch)


@pytest.fixture(autouse=True)
def _limit() -> Iterator[None]:
    with machine(LIMIT):
        yield


def _from_level(marker: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(marker.get(key) for key in _LEVEL_KEYS)


# -- what each level gives ----------------------------------------------------


@pytest.mark.parametrize(
    ("clock", "limits"),
    [
        ("12:00", (48, 32, 28, 24, 20, 16)),
        ("17:00", (48, 32, 32, 28, 24, 20)),
        ("00:00", (48, 32, 32, 32, 28, 24)),
        ("06:00", (48, 32, 28, 24, 20, 16)),
    ],
)
def test_every_level_under_every_profile(
    home: Path, urgent: UrgentMachine, clock: str, limits: tuple[int, ...]
) -> None:
    urgent.set_time(clock)
    busy(home, 48)
    priorities = (1, 5, 8, 10, 20, 30)
    for level, (limit, priority) in enumerate(zip(limits, priorities, strict=True)):
        turn = Runner(worker(home, f"%u:{level} go", timestamp=f"2026122912010{level}"))
        assert not turn.poll()
        assert turn.admission_limit() == limit
        marker = turn.marker()
        assert marker["wait_priority"] == priority
        assert _from_level(marker) == (level, True, True)


# -- who a level covers -------------------------------------------------------


def _coder(home: Path, prompt: str) -> Path:
    return boot_turn(home, CODER, prompt=prompt, role="worker")


def _no_role(home: Path, prompt: str) -> Path:
    return boot_turn(home, CODER, prompt=prompt)


def _planner(home: Path, prompt: str) -> Path:
    return boot_turn(home, CODER, prompt=prompt, role="planner")


def _researcher(home: Path, prompt: str) -> Path:
    return boot_turn(home, CODER, prompt=prompt, role="researcher")


def _borrowing_planner(home: Path, prompt: str) -> Path:
    grant = new_role_grant(
        {"agent_role": "planner", "queue_weight": 1.0},
        role="worker",
        weight=4.0,
        reason="Run the slow check",
        how=GRANT_QUEUED,
        requested_at="2026-12-29T12:00:00+00:00",
    )
    return boot_turn(home, CODER, prompt=prompt, role="worker", role_grant=grant)


_MACHINE, _U0, _U2, _U3, _U5 = 32, 48, 28, 24, 16


@pytest.mark.parametrize(
    ("boot", "limits"),
    [
        (worker, (_U3, _U2, _U0)),
        (_coder, (_U3, _U2, _U0)),
        (_no_role, (_MACHINE, _U2, _U0)),
        (_planner, (_MACHINE, _MACHINE, _U0)),
        (_researcher, (_MACHINE, _MACHINE, _U0)),
        (_borrowing_planner, (_MACHINE, _MACHINE, _U0)),
    ],
)
@pytest.mark.parametrize("typed", [None, 2, 0])
def test_who_a_level_covers(
    home: Path, boot: Any, limits: tuple[int, int, int], typed: int | None
) -> None:
    busy(home, 48)
    turn = Runner(boot(home, "go" if typed is None else f"%u:{typed} go"))
    assert not turn.poll()
    assert turn.admission_limit() == limits[(None, 2, 0).index(typed)]


@pytest.mark.parametrize("boot", [worker, _coder, _no_role, _planner, _researcher])
@pytest.mark.parametrize(("typed", "limit"), [(None, _U5), (2, _U2), (0, _U0)])
def test_a_job_covers_every_turn_of_its_session(
    home: Path, boot: Any, typed: int | None, limit: int
) -> None:
    busy(home, 48)
    # The turn's directory already names the job when its own process boots.
    write_turn(home, CODER, {"urgency_level": 5, "urgency_source": "job"})
    turn = Runner(boot(home, "go" if typed is None else f"%u:{typed} go"))
    assert turn.meta["urgency_source"] == "job"
    assert not turn.poll()
    assert turn.admission_limit() == limit


def test_without_levels_a_turn_queues_as_before(
    home: Path, urgent: UrgentMachine
) -> None:
    urgent.write(None)
    busy(home, 48)
    turn = Runner(worker(home))
    assert not turn.poll()
    assert turn.admission_limit() == _MACHINE
    assert _from_level(turn.marker()) == (None, None, None)
    assert "urgency_level" not in turn.meta


# -- what wins ----------------------------------------------------------------


@pytest.fixture
def parked(home: Path, urgent: UrgentMachine) -> Any:
    """Return what parks a worker on a full machine, with a limit on its role."""
    urgent.write(LEVELS, capacity=12)
    busy(home, 48)

    def park(prompt: str, **directives: Any) -> Runner:
        from sase.macro.directives import extract_prompt_directives

        typed = extract_prompt_directives(prompt)[1].queue_roles
        turn = Runner(worker(home, prompt, queue_roles=typed), **directives)
        assert not turn.poll()
        return turn

    return park


def _result(turn: Runner) -> tuple[Any, ...]:
    marker = turn.marker()
    return (turn.admission_limit(), marker["wait_priority"], *_from_level(marker))


def test_a_level_beats_the_roles_configured_limit(parked: Any) -> None:
    assert _result(parked("go")) == (_U3, 10, 3, True, True)


def test_a_role_line_beats_the_level_value_by_value(parked: Any) -> None:
    assert _result(parked("%q(20, role=worker)\ngo")) == (20, 10, 3, None, True)


def test_a_role_lines_priority_leaves_the_levels_limit(parked: Any) -> None:
    assert _result(parked("%q(p=7, role=worker)\ngo")) == (_U3, 7, 3, True, None)


def test_a_plain_queue_beats_a_role_line_and_the_level(parked: Any) -> None:
    turn = parked("%u:2\n%q(20, p=7, role=worker)\ngo", directive_threshold=40)
    assert _result(turn) == (40, 7, None, None, None)


def test_a_plain_priority_leaves_the_levels_limit(parked: Any) -> None:
    assert _result(parked("%u:2\ngo", directive_priority=2)) == (
        _U2,
        2,
        2,
        True,
        None,
    )


def test_an_edit_beats_all_of_them(parked: Any) -> None:
    turn = parked("%u:2\ngo", directive_threshold=40)
    turn.edit_marker(queue_capacity=6, queue_capacity_explicit=True)
    assert not turn.poll()
    assert turn.admission_limit() == 6


def test_an_edit_replaces_what_the_level_supplied(parked: Any) -> None:
    turn = parked("%u:2\ngo")
    turn.edit_marker(
        (*_LEVEL_KEYS, "queue_capacity_from_role"),
        queue_capacity=6,
        queue_capacity_explicit=True,
        wait_priority=3,
        wait_priority_explicit=True,
    )
    assert not turn.poll()
    assert _result(turn) == (6, 3, None, None, None)


@pytest.mark.parametrize(("typed", "priority"), [(None, 5), (4, 20)])
def test_only_a_typed_level_replaces_the_priority_of_a_hold(
    parked: Any, typed: int | None, priority: int
) -> None:
    prompt = "go" if typed is None else f"%u:{typed} go"
    turn = parked(prompt, directive_priority_implied=5)
    assert turn.marker()["wait_priority"] == priority
    assert turn.admission_limit() == (_U3 if typed is None else 20)


def test_keep_free_never_goes_below_the_agents_own_weight(
    home: Path, urgent: UrgentMachine
) -> None:
    levels = levels_with(
        levels={"u3": {"description": "Waits for an empty machine.", "keep_free": 99}}
    )
    urgent.write({**levels, "job_level": None})
    turn = Runner(worker(home))
    assert turn.poll()


# -- what an agent saves ------------------------------------------------------


@pytest.mark.parametrize("parks", [False, True])
@pytest.mark.parametrize("prompt", ["go", "%u:2 go"])
def test_a_started_turn_saves_its_level_and_no_number(
    home: Path, prompt: str, parks: bool
) -> None:
    turn = Runner(worker(home, prompt))
    other = busy(home, 48 if parks else 1)
    assert turn.poll() is not parks
    if parks:
        (other / "done.json").write_text('{"outcome": "completed"}', "utf-8")
        assert turn.poll()
    saved = read_turn(turn.path)
    assert not {
        "queue_capacity",
        "queue_capacity_multiplier",
        "role_capacity",
    } & set(saved)
    typed = {"urgency_level": 2, "urgency_source": "typed"}
    expected = typed if "%u" in prompt else {}
    assert {key: saved[key] for key in saved if key.startswith("urgency")} == expected


# -- a change of profile ------------------------------------------------------


def _wait_in_thread(turn: Runner) -> tuple[threading.Thread, threading.Event]:
    """Run the real wait loop, and return the event that stops it."""
    stopped = threading.Event()

    def wait() -> None:
        try:
            run_agent_wait_slots.wait_for_runner_slot(
                str(turn.path),
                "cl",
                turn.path.name,
                turn.meta,
                wait_runners=None,
                queue_weight=turn.meta["queue_weight"],
                queue_weight_explicit=turn.meta["queue_weight_explicit"],
                claim=turn.claim,
            )
        except SystemExit:
            pass

    thread = threading.Thread(target=wait, daemon=True)
    return thread, stopped


@pytest.mark.parametrize(("occupied", "starts"), [(26, True), (30, False)])
def test_switching_to_sleeping_starts_a_worker_that_now_fits(
    home: Path, urgent: UrgentMachine, occupied: int, starts: bool
) -> None:
    urgent.set_time("18:00")
    busy(home, occupied)
    turn = Runner(worker(home))
    thread, stopped = _wait_in_thread(turn)
    # After its first checks only the signal can wake it, for a minute.
    settled = threading.Event()

    def pause(attempt: int, **_kwargs: Any) -> float:
        if not attempt:
            return 0.1
        settled.set()
        return 60.0

    with (
        patch("sase.axe.run_agent_wait_slot_poll._runner_slot_poll_interval", pause),
        patch.object(run_agent_wait_slots, "_RUNNER_SLOT_POLL_INTERVAL", 0.1),
        patch.object(run_agent_wait_slots, "was_killed", stopped.is_set),
    ):
        thread.start()
        assert settled.wait(20)
        assert turn.admission_limit() == 28
        set_urgency_profile("sleeping", source="test")
        thread.join(10 if starts else 2)
        assert thread.is_alive() is not starts
        assert ("run_started_at" in read_turn(turn.path)) is starts
        if not starts:
            assert turn.admission_limit() == 32
            stopped.set()
            thread.join(10)
    assert not thread.is_alive()


def test_going_back_to_the_schedule_holds_a_waiter_again(home: Path) -> None:
    busy(home, 30)
    turn = Runner(worker(home))
    set_urgency_profile("sleeping", source="test")
    assert not turn.poll()
    assert turn.admission_limit() == 32
    assert clear_urgency_profile()
    assert not clear_urgency_profile()
    assert turn.admission_limit() == 24
    assert not turn.poll()
    assert turn.marker()["queue_capacity"] == 24


def test_five_pm_needs_no_scheduler(home: Path, urgent: UrgentMachine) -> None:
    urgent.set_time("16:59")
    busy(home, 24)
    turn = Runner(worker(home))
    assert not turn.poll()
    with patch(
        "sase.core.runner_slots._signal.notify_runner_slot_state_changed",
        side_effect=AssertionError("nobody signals a change of the clock"),
    ):
        urgent.set_time("17:00")
        assert turn.admission_limit() == 28
    assert turn.poll()


def test_an_edit_of_the_levels_reaches_a_waiter(
    home: Path, urgent: UrgentMachine
) -> None:
    busy(home, 26)
    turn = Runner(worker(home))
    assert not turn.poll()
    edited = levels_with()
    edited["levels"]["u3"]["keep_free"] = 2
    urgent.write(edited)
    assert turn.poll()


# -- a broken configuration ---------------------------------------------------


def _bad_hours(urgent: UrgentMachine) -> None:
    broken = levels_with()
    broken["profiles"]["sleeping"]["hours"] = "23:00-06:00"
    urgent.write(broken)


def _bad_yaml(urgent: UrgentMachine) -> None:
    urgent.write_text("urgency: [unclosed\n")


@pytest.mark.parametrize("breaks", [_bad_hours, _bad_yaml])
@pytest.mark.parametrize("prompt", ["go", "%u:2 go"])
def test_breaking_the_config_frees_no_waiter(
    home: Path, urgent: UrgentMachine, prompt: str, breaks: Any
) -> None:
    busy(home, 26)
    turn = Runner(worker(home, prompt))
    assert not turn.poll()
    before = turn.marker()
    breaks(urgent)
    for _ in range(3):
        assert not turn.poll()
    after = turn.marker()
    for key in (*_LEVEL_KEYS, "queue_capacity", "wait_priority"):
        assert after.get(key) == before.get(key)
    assert turn.admission_limit() == before["queue_capacity"]
    # A new agent runs as if there were no levels, still under the machine's limit.
    fresh = Runner(boot_turn(home, "20261229120500", role="worker"))
    fresh.meta.update(queue_weight=4.0, queue_weight_explicit=True)
    assert fresh.poll()
    # Once it is repaired, the level counts again.
    urgent.write(LEVELS)
    set_urgency_profile("sleeping", source="test")
    (fresh.path / "done.json").write_text('{"outcome": "completed"}', "utf-8")
    assert turn.poll()


def test_an_unreadable_choice_parks_only_agents_with_a_level(home: Path) -> None:
    with patch(
        "sase.axe.run_agent_wait_slots.urgency_state",
        side_effect=ValueError("the choice cannot be read"),
    ):
        planner = boot_turn(home, "20261229120500", role="planner")
        assert Runner(planner).poll()
        covered = Runner(worker(home))
        assert not covered.poll()
        assert "the choice cannot be read" in str(covered.marker())
    assert covered.poll()
