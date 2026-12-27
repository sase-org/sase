"""Tests for the machine-restart facade, through the real sase_core_rs binding."""

from __future__ import annotations

import json
from typing import Any

import pytest

from sase.core import machine_restart_facade as facade

OLD_BOOT = "boot-old"
NEW_BOOT = "boot-new"
NOW = 1_800_000_000.0


def _agent(key: str, **overrides: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "key": key,
        "work": "agent",
        "remote": False,
        "liveness": "dead",
        "finished": False,
        "boot_id": OLD_BOOT,
        "stop_requested": False,
        "bead_canceled": False,
        "pause": "not_paused",
        "started": False,
        "start_saved": True,
        "own_workspace": True,
        "turn_phase": "waiting",
    }
    facts.update(overrides)
    return facts


def _working(key: str, **overrides: Any) -> dict[str, Any]:
    return _agent(key, **{"started": True, "turn_phase": "running", **overrides})


def _after(*agents: dict[str, Any], repeated: bool = False) -> list[dict[str, Any]]:
    return facade.judge_after_restart(
        agents,
        current_boot_id=NEW_BOOT,
        ended_boot_ids=[OLD_BOOT],
        repeated=repeated,
    )


def _open(
    boot_id: str = NEW_BOOT, previous: dict[str, Any] | None = None
) -> dict[str, Any]:
    return facade.open_restart_for_boot(
        restart_id=f"after-{boot_id}",
        host="athena",
        boot_id=boot_id,
        booted_at=NOW,
        ended_boot_id=OLD_BOOT,
        at=NOW + 20,
        previous=previous,
    )


def _begin(previous: dict[str, Any] | None = None) -> dict[str, Any]:
    return facade.begin_planned_restart(
        restart_id="planned",
        host="athena",
        boot_id=OLD_BOOT,
        at=NOW,
        previous=previous,
    )


def test_preview_says_what_happens_to_each_agent() -> None:
    verdicts = facade.judge_before_restart(
        [
            _working("working", liveness="alive"),
            _agent("waiting", liveness="alive"),
            _working("homeless", liveness="alive", own_workspace=False),
            {"key": "unreadable"},
        ]
    )

    assert [(row["key"], row["verdict"]) for row in verdicts] == [
        ("working", "pause"),
        ("waiting", "keep_place"),
        ("homeless", "needs_user"),
        ("unreadable", "needs_user"),
    ]
    assert verdicts[2]["text"] == "has no workspace to keep"
    assert verdicts[3]["missing_fact"] == "remote"


def test_only_untouched_work_starts_by_itself_after_an_unplanned_restart() -> None:
    agents = [
        _agent("waiting"),
        _working("working"),
        _agent("stopped", stop_requested=True),
        _agent("unreadable", bead_canceled=None),
    ]

    assert [(row["verdict"], row["how"]) for row in _after(*agents)] == [
        ("start", "start"),
        ("hold", "continue"),
        ("stay_stopped", None),
        ("needs_user", None),
    ]
    assert [row["verdict"] for row in _after(*agents, repeated=True)] == [
        "hold",
        "hold",
        "stay_stopped",
        "needs_user",
    ]


def test_nothing_comes_back_while_that_is_switched_off() -> None:
    (verdict,) = facade.judge_after_restart(
        [_agent("waiting")],
        current_boot_id=NEW_BOOT,
        ended_boot_ids=[OLD_BOOT],
        repeated=False,
        recovery_off=True,
    )

    assert (verdict["verdict"], verdict["reason"]) == ("stay_stopped", "recovery_off")


def test_an_agent_that_was_left_to_the_user_is_not_started() -> None:
    [verdict] = _after(_agent("held", left_to_user=True))
    assert (verdict["verdict"], verdict["how"]) == ("hold", "start")
    assert verdict["reason"] == "left_to_user"


def test_a_planned_restart_survives_json_and_brings_its_agent_back() -> None:
    [preview] = facade.judge_before_restart([_working("a", liveness="alive")])
    record = facade.advance_restart(
        _begin(),
        [
            {"event": "agent_listed", "verdict": preview, "name": "agent-a"},
            {"event": "pausing_began"},
            {"event": "agent_pausing", "key": "a"},
            {"event": "agent_paused", "key": "a"},
            {"event": "reboot_ordered"},
        ],
        at=NOW + 1,
    )
    record = json.loads(json.dumps(record))
    assert facade.restart_is_active(record)

    opened = _open(previous=record)
    assert opened["outcome"] == "came_back"
    assert opened["superseded"] is None

    paused = _working("a", pause="restart", continue_agreed=True, work_saved=True)
    [verdict] = _after(paused, repeated=opened["record"]["repeated"])
    assert verdict["verdict"] == "continue"
    record = facade.advance_restart(
        opened["record"],
        [
            {"event": "agent_decided", "verdict": verdict},
            {"event": "agent_starting", "key": "a", "launch_id": "launch-1"},
            {"event": "agent_back", "key": "a", "launch_id": "launch-1"},
            {"event": "settled"},
        ],
        at=NOW + 40,
    )
    assert record["state"] == "settled"
    assert record["agents"]["a"]["state"] == "back"
    assert record["agents"]["a"]["name"] == "agent-a"
    assert not facade.restart_is_active(record)


def test_the_same_boot_opens_only_one_record() -> None:
    first = _open()
    assert first["outcome"] == "created"
    again = _open(previous=first["record"])
    assert again == {**first, "outcome": "unchanged"}
    replaced = _open("boot-newest", previous=first["record"])
    assert replaced["record"]["repeated"] is True
    assert replaced["superseded"]["superseded_by"] == "after-boot-newest"


def test_a_record_names_the_agents_it_still_owes() -> None:
    verdicts = _after(_agent("waiting"), _working("working"), _agent("gone"))
    stopped = _after(_agent("stopped", stop_requested=True))
    record = facade.advance_restart(
        _open()["record"],
        [
            {"event": "agent_decided", "verdict": verdict}
            for verdict in [*verdicts, *stopped]
        ]
        + [
            {"event": "agent_starting", "key": "gone", "launch_id": "l"},
            {"event": "agent_back", "key": "gone", "launch_id": "l"},
        ],
        at=NOW + 30,
    )
    assert facade.outstanding_agents(record) == ["waiting", "working"]


def test_refusals_raise_value_error() -> None:
    record = _begin()
    with pytest.raises(ValueError, match="restart planned is already active"):
        _begin(previous=record)
    with pytest.raises(ValueError, match="illegal restart change"):
        facade.advance_restart(record, [{"event": "settled"}], at=NOW)
    with pytest.raises(ValueError, match="unknown field `typo`"):
        facade.judge_before_restart([_agent("a", typo=True)])
    with pytest.raises(ValueError, match="missing current_boot_id"):
        facade.judge_after_restart(
            [], current_boot_id="", ended_boot_ids=[], repeated=False
        )
