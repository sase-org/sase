"""What a person reads after canceling a bead, and before."""

from __future__ import annotations

from typing import Any

import pytest

from sase.agent.bead_stop import BeadAgent, BeadAgentsReport, LateBead
from sase.agent.bead_stop.report import ElsewhereAgent, SavedRepo
from sase.bead.cancel_agents import cancel_preview, _stop_reply


def _agent(name: str, outcome: str = "stopped", **fields: Any) -> BeadAgent:
    values: dict[str, Any] = {
        "key": f"/turns/{name}",
        "name": name,
        "project": "proj",
        "state": "working",
        "outcome": outcome,
        **fields,
    }
    return BeadAgent(**values)


def _report(*agents: BeadAgent, **fields: Any) -> BeadAgentsReport:
    stopped = tuple(agent.key for agent in agents if agent.outcome == "stopped")
    return BeadAgentsReport(
        "proj", ("x-1",), agents=agents, **{"newly_stopped": stopped, **fields}
    )


def test_it_counts_the_stopped_and_names_the_one_that_finishes() -> None:
    swarm = [_agent(f"x-1.{number}") for number in range(7)]
    last = _agent("x-1--code", "finishing", reason="it is already finishing")

    assert _stop_reply(_report(*swarm, last)) == [
        "Stopped 7 agents. x-1--code was already finishing, so it was left to finish."
    ]


def test_the_turns_of_one_agent_are_one_agent() -> None:
    turns = [_agent("x-1--code"), _agent("x-1--mon")]
    assert _stop_reply(_report(*turns)) == ["Stopped x-1."]
    assert _stop_reply(_report(turns[0])) == ["Stopped x-1--code."]


def test_only_what_this_call_stopped_is_counted() -> None:
    report = _report(_agent("a"), newly_stopped=())
    assert _stop_reply(report) == ["No agent was running on this bead."]


@pytest.mark.parametrize(
    ("report", "line"),
    [
        (
            _report(_agent("a", "running"), _agent("b", "running")),
            "a and b are still stopping. SASE finishes that in the background.",
        ),
        (
            _report(_agent("a", "running", survivor_pids=(7, 8))),
            "a has not stopped yet (PID 7, 8). SASE keeps trying.",
        ),
        (
            _report(_agent("a", "left_alone", reason="a person took it over")),
            "a was left alone: a person took it over.",
        ),
        (
            _report(elsewhere=(ElsewhereAgent("a", "bryan.apollo", "x-1"),)),
            "a runs on apollo and stops after that machine syncs its beads.",
        ),
        (
            _report(closed_beads=("x-1.1", "x-1.2")),
            "Also closed x-1.1, x-1.2, created after the cancel.",
        ),
        (
            _report(late_beads=(LateBead("x-1.1", "x-1", "e"),)),
            "x-1.1 came after the cancel and will be closed as well.",
        ),
        (
            _report(_agent("a", "finishing", reason="its gate was already answered")),
            "a was left to finish: its gate was already answered.",
        ),
        (
            _report(gaps=("a launch could not be read",)),
            "SASE could not check everything: a launch could not be read.",
        ),
    ],
)
def test_everything_that_is_not_simply_stopped_is_explained(
    report: BeadAgentsReport, line: str
) -> None:
    assert _stop_reply(report) == [line]


def test_an_agent_that_had_ended_is_not_mentioned() -> None:
    ended = _agent("a", "left_alone", state="ended", reason="a person took it over")
    assert _stop_reply(_report(ended, _agent("b", "ended"))) == [
        "No agent was running on this bead."
    ]


def test_it_says_where_the_work_is() -> None:
    saved = _agent("a", saved=(SavedRepo("sase", "/s/1.json"),))
    lost = _agent("b", save_errors=("no space left",), retained_workspace=12)

    assert _stop_reply(_report(saved, lost)) == [
        "Stopped 2 agents.",
        "Saved the unfinished work of a:",
        "  a: /s/1.json",
        "Some work of b could not be saved: no space left. Workspace #12 is kept.",
    ]
    assert "Saved the unfinished work of a." in _stop_reply(
        _report(saved, lost), name_snapshots=False
    )


def test_a_stored_name_cannot_restyle_the_terminal() -> None:
    assert _stop_reply(_report(_agent("a\x1b[31m"))) == ["Stopped a[31m."]


@pytest.mark.parametrize(
    ("agents", "keep", "line"),
    [
        ([], False, "No agent is running on this."),
        ([_agent("a", "running")], False, "Stops a."),
        (
            [_agent("a", "running"), _agent("b", "running"), _agent("c", "finishing")],
            False,
            "Stops 2 agents. c may finish first.",
        ),
        (
            [_agent("a", "running"), _agent("c", "finishing")],
            True,
            "Keeps 2 agents running.",
        ),
    ],
)
def test_the_dialog_says_what_canceling_would_do(
    agents: list[BeadAgent], keep: bool, line: str
) -> None:
    assert cancel_preview(_report(*agents), keep_agents=keep) == line


def test_the_dialog_does_not_guess() -> None:
    unknown = "SASE could not count the agents that work on this."
    assert cancel_preview(None, keep_agents=False) == unknown
    assert cancel_preview(_report(gaps=("?",)), keep_agents=False) == unknown
