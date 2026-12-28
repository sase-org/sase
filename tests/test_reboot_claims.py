"""Who decides about the claims of an agent that a restart cut off.

The files, the store, the scan and the core's rules are real. Only the boots and
the clock are the test's.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from sase.reboot.claims import RestartClaims
from tests._reboot_helpers import Agents, Machine, change_json


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.now += 3600
    return machine


@pytest.fixture
def agents(machine: Machine, tmp_path: Path) -> Agents:
    return Agents(machine, tmp_path)


def _owner(directory: Path) -> str | None:
    """Ask the way a cleanup does, with what the turn says about its process."""
    meta = json.loads((directory / "agent_meta.json").read_text(encoding="utf-8"))
    return RestartClaims().owner(directory, meta["process_identity"])


def _new_process(directory: Path, identity: str) -> None:
    change_json(
        directory / "agent_meta.json",
        lambda meta: meta.update(process_identity=identity),
    )


def _launch(directory: Path, name: str) -> dict[str, Any]:
    return {"event": name, "key": str(directory), "launch_id": "launch-1"}


def test_an_agent_is_kept_from_the_boot_until_it_is_back(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting")
    legacy = agents.waiting("legacy", workspace=13, saved_start=False)
    working = agents.working("working", workspace=14)
    everybody = (waiting, legacy, working)
    assert {_owner(turn) for turn in everybody} == {"nobody"}

    # The service host has not started, then not searched, then not finished.
    machine.boot("b")
    assert {_owner(turn) for turn in everybody} == {"restart"}
    machine.store.observe_boot()
    assert {_owner(turn) for turn in everybody} == {"restart"}
    assert not machine.scan(seconds=0).complete
    assert {_owner(turn) for turn in everybody} == {"restart"}

    assert machine.scan().complete
    # The restart can release its protection once hijack custody is durable.
    assert [_owner(turn) for turn in everybody] == ["restart", "nobody", "nobody"]
    assert machine.rows()["working"]["hold"]["turn_dir"] == str(working)

    machine.advance(_launch(waiting, "agent_starting"))
    assert _owner(waiting) == "restart"
    _new_process(waiting, "b:5000")
    assert _owner(waiting) == "restart"

    machine.advance(_launch(waiting, "agent_back"), {"event": "settled"})
    # From here on, its end is one like any other in this boot.
    assert _owner(waiting) == "nobody"


def test_an_agent_that_came_back_is_kept_through_the_next_restart(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting")
    machine.boot("b")
    machine.scan()
    machine.advance(_launch(waiting, "agent_starting"))
    _new_process(waiting, "b:5000")
    machine.advance(_launch(waiting, "agent_back"), {"event": "settled"})
    agents.touch(waiting)

    machine.boot("c")
    assert _owner(waiting) == "restart"
    machine.scan()
    assert _owner(waiting) == "restart"


def test_a_repeated_restart_leaves_the_claims_to_the_user(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting")
    machine.restart("b")
    machine.boot("c", after=60)
    assert machine.scan().complete

    assert machine.outcomes()["waiting"][0] == "held"
    assert _owner(waiting) == "user"
    assert RestartClaims().keeps(waiting, "a:1001")


def test_an_unclear_launch_keeps_its_claims(machine: Machine, agents: Agents) -> None:
    waiting = agents.waiting("waiting")
    machine.boot("b")
    machine.scan()
    machine.advance(
        _launch(waiting, "agent_starting"),
        {**_launch(waiting, "agent_unclear"), "note": "nobody knows"},
        {"event": "settled"},
    )

    assert _owner(waiting) == "user"


def test_an_old_casualty_is_not_kept(machine: Machine, agents: Agents) -> None:
    machine.boot("b")
    machine.scan()
    # It died in a boot that is handled, or that nobody ever noted.
    for boot in ("a", "long-ago"):
        old = agents.waiting(f"old-{boot}", process_identity=f"{boot}:7")
        assert _owner(old) == "nobody"


def test_a_death_after_the_restart_is_none_of_its_business(
    machine: Machine, agents: Agents
) -> None:
    machine.boot("b")
    assert _owner(agents.waiting("new")) == "nobody"


def test_a_machine_without_an_account_has_no_opinion(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting")
    machine.store.path.unlink()
    machine.boot("b")

    assert _owner(waiting) is None
    assert RestartClaims().history() == {"recovers": True, "scan_complete": True}


def test_an_unreadable_account_gives_no_agent_up(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting")
    machine.boot("b")
    machine.store.path.write_text("not json", encoding="utf-8")
    claims = RestartClaims()

    assert claims.owner(waiting, "a:1001") == "restart"
    assert claims.owner(waiting) == "restart"
    assert claims.owner(waiting, "b:3") == "nobody"
    assert not claims.is_readable
    assert claims.history() == {"recovers": True, "scan_complete": False}


def test_the_history_names_the_agents_of_an_epic(
    machine: Machine, agents: Agents
) -> None:
    phase = agents.waiting("proj-7.1", epic_bead_id="proj-7", workspace=0)
    agents.waiting("proj-8.1", epic_bead_id="proj-8", workspace=0)
    machine.boot("b")
    assert RestartClaims().history()["scan_complete"] is False
    machine.scan()

    claims = RestartClaims()
    assert claims.epic_keys("proj", "proj-7") == [str(phase)]
    assert claims.epic_keys("other", "proj-7") == []
    assert claims.key(phase) == str(phase)
    history = claims.history()
    assert history["scan_complete"] and history["handled_boot_ids"] == ["a"]
    assert [record["restart_id"] for record in history["records"]] == ["boot-b"]


def test_a_replaced_agent_is_not_asked_about_after_the_next_restart(
    machine: Machine, agents: Agents
) -> None:
    legacy = agents.waiting("legacy", saved_start=False)
    machine.boot("b")
    machine.scan()
    assert machine.outcomes() == {"legacy": ("needs_you", "no_saved_start")}
    machine.advance({"event": "settled"})

    shutil.rmtree(legacy)
    machine.boot("c")
    assert machine.scan().complete
    assert machine.rows()[str(legacy)]["state"] == "left_alone"
