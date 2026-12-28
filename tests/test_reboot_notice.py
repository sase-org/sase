"""What the summary of a restart says, and which commands it names."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.notifications.store import load_notifications
from sase.reboot.notice import is_worth_a_notice, post_restart_notice
from sase.reboot.records import TurnRecords
from sase.reboot.state import Turn

BOOTED_AT = 1_800_000_000.0


class Restart:
    """A settled restart, put together agent by agent."""

    def __init__(self, **facts: Any) -> None:
        self.turns: dict[str, Turn] = {}
        self.record: dict[str, Any] = {
            "restart_id": "boot-b",
            "host": "athena",
            "booted_at": BOOTED_AT,
            "repeated": False,
            "agents": {},
            **facts,
        }

    def add(
        self, name: str, state: str, reason: str, *, epic: str | None = None, **row: Any
    ) -> None:
        key = f"/turns/{name}"
        self.turns[key] = Turn(turn_dir=key, artifacts_dir=key, epic_id=epic)
        self.record["agents"][key] = {
            "name": name,
            "state": state,
            "reason": reason,
            "after": None,
            "text": f"has the reason {reason}",
            "note": None,
            "launches": 0,
            **row,
        }

    def notes(self) -> list[str]:
        """Post the summary, and return what it says after the headline."""
        assert post_restart_notice(self.record, self.turns)
        (row,) = load_notifications()
        return row.notes


@pytest.fixture
def restart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Restart:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.restart.plan_agent_restart", _plan)
    return Restart()


def _plan(name: str, **_options: object) -> SimpleNamespace:
    """Every agent can be started over, except those whose name says otherwise."""
    if name.startswith("odd"):
        raise RuntimeError("it is one of many")
    directory = "newer" if name.startswith("taken") else name
    return SimpleNamespace(presented_name=name, artifacts_dir=Path("/turns", directory))


def test_every_agent_has_its_reason_and_its_command(restart: Restart) -> None:
    restart.add("one", "back", "not_started", after="start")
    restart.add("two", "back", "not_started", after="start")
    restart.add("busy", "held", "working", after="hold")
    restart.add("committing", "held", "finishing", after="hold")
    restart.add("lost", "needs_you", "not_started", launches=2, note="it vanished")
    restart.add("odd", "needs_you", "no_saved_start")
    restart.add("taken", "needs_you", "no_saved_start")
    restart.add("canceled", "left_alone", "bead_canceled", after="stay_stopped")
    restart.add("remote", "left_alone", "remote", after="unchanged")

    headline, back, *rest = restart.notes()

    assert headline.startswith("athena restarted at ")
    assert headline.endswith(": 2 agents are back, 5 need you")
    assert back == "Back in their place: one, two"
    assert rest == [
        "busy has the reason working. It begins again from its prompt, so look at "
        "what it already did first. To start it over, run: sase agent restart busy",
        "committing has the reason finishing. Look for an unfinished commit first. "
        "To start it over, run: sase agent restart committing",
        "lost has the reason not_started (it vanished). It may already have run, so "
        "look at it first. To start it over, run: sase agent restart lost",
        "odd has the reason no_saved_start. It cannot be started over as it was. "
        "See: sase agent show odd",
        # Another agent has this name now. The command would stop that one.
        "taken has the reason no_saved_start. It cannot be started over as it was. "
        "See: sase agent show taken",
        "canceled has the reason bead_canceled",
    ]


def test_commands_get_their_own_lines(
    restart: Restart, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A monitor cannot be started over, not even as a part of its epic."""

    def read(turn: str) -> TurnRecords:
        name = Path(turn).name
        if "--mon" not in name:
            return TurnRecords(turn, {})
        meta = {
            "turn_kind": "monitor",
            "monitor_state": "lost",
            "monitor_id": f"{name[:2]}c123def456",
            "monitor_followup_agent": "ab--1" if name == "ab--mon" else None,
        }
        return TurnRecords(turn, meta)

    monkeypatch.setattr("sase.reboot.notice.read_turn_records", read)
    restart.add("ab--mon", "back", "command_cut_off", how="hand_over")
    restart.add("cd--mon", "needs_you", "commits_on_success", how=None)
    restart.add("ef--mon", "needs_you", "no_follow_up", how=None, epic="sase-9")
    restart.add("gh--mon", "held", "repeated_restart", how="hand_over")
    restart.add("sase-9.2", "needs_you", "no_saved_start", epic="sase-9")

    headline, back, *rest = restart.notes()

    assert headline.endswith("1 agent is back, 4 need you")
    assert back.endswith("with an unknown result: ab--mon to ab--1")
    assert [note.split()[0] for note in rest] == [
        "sase-9.2",
        "To",
        "cd--mon",
        "ef--mon",
        "gh--mon",
    ]
    assert rest[2:] == [
        "cd--mon has the reason commits_on_success. Nothing was committed. To "
        "continue, run: sase monitor resume cdc123",
        "ef--mon has the reason no_follow_up. See: sase monitor show efc123",
        "gh--mon has the reason repeated_restart. To continue, run: sase monitor "
        "resume ghc123",
    ]


def test_an_epic_gets_one_command(restart: Restart) -> None:
    restart.add("sase-9.1", "held", "working", epic="sase-9", after="hold")
    restart.add("sase-9.2", "needs_you", "no_saved_start", epic="sase-9")
    restart.add("sase-9.land", "back", "not_started", epic="sase-9", after="start")

    notes = restart.notes()

    assert [note.split()[0] for note in notes[2:4]] == ["sase-9.1", "sase-9.2"]
    assert notes[4:] == [
        "To relaunch what is missing from epic sase-9, run: sase bead work sase-9"
    ]


@pytest.mark.parametrize("repeated", [False, True])
def test_an_epic_of_old_waiters_is_relaunched_as_a_whole(
    restart: Restart, repeated: bool
) -> None:
    restart.record["repeated"] = repeated
    restart.add("sase-9.2", "needs_you", "no_saved_start", epic="sase-9")
    restart.add("sase-9.land", "needs_you", "no_saved_start", epic="sase-9")
    restart.add("sase-9.1", "left_alone", "finished", epic="sase-9", after="unchanged")

    last = restart.notes()[-1]

    assert last.endswith("run: sase bead work sase-9")
    # After a repeated restart, nothing does that by itself.
    assert last.startswith("SASE relaunches epic sase-9 by itself") is not repeated


@pytest.mark.parametrize(
    ("agents", "result"),
    [
        ([("a", "back")], "1 agent is back"),
        ([("a", "back"), ("b", "held")], "1 agent is back, 1 needs you"),
        ([("a", "held")], "1 of its agents needs you"),
        ([("a", "held"), ("b", "needs_you")], "2 of its agents need you"),
    ],
)
def test_the_headline(
    restart: Restart, agents: list[tuple[str, str]], result: str
) -> None:
    for name, state in agents:
        restart.add(name, state, "not_started")

    assert restart.notes()[0].partition(": ")[2] == result


def test_only_what_the_user_has_to_know_is_worth_a_notice(restart: Restart) -> None:
    assert not is_worth_a_notice(restart.record)
    restart.add("done", "left_alone", "finished", after="unchanged")
    restart.add("stopped", "left_alone", "stop_requested", after="stay_stopped")
    assert not is_worth_a_notice(restart.record)
    restart.add("off", "left_alone", "recovery_off", after="stay_stopped")
    assert is_worth_a_notice(restart.record)
    assert restart.notes()[0].endswith("no agent was started again")


def test_paused_phase_keeps_its_place_beside_a_missing_waiter(restart: Restart) -> None:
    restart.add(
        "sase-9.1",
        "held",
        "finishing",
        how="continue",
        epic="sase-9",
        after="hold",
        hold={"work_saved": False, "finishing": True},
    )
    restart.add("sase-9.2", "needs_you", "no_saved_start", epic="sase-9")
    restart.add(
        "alone",
        "held",
        "working",
        how="continue",
        after="hold",
        hold={"work_saved": True, "finishing": False},
    )
    restart.add(
        "uncertain",
        "needs_you",
        "working",
        how="continue",
        launches=1,
        hold={"work_saved": True, "finishing": False},
        epic="sase-8",
    )

    text = "\n".join(restart.notes())

    assert "sase reboot resume sase-9.1" in text
    assert "unfinished commit" in text and "Work not saved" in text
    assert "sase reboot resume alone" in text and "sase agent restart" not in text
    assert "SASE relaunches epic sase-9 by itself" in text
    assert text.count("sase bead work sase-9") == 1
    assert "sase bead work sase-8" not in text
    assert "sase reboot resume uncertain" not in text and "sase reboot status" in text
