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


def _observation(restart_id: str, *, saved: bool = True) -> dict[str, Any]:
    turn = {
        "turn_dir": "a",
        "artifacts_dir": "/launch/20261226121512",
        "project_file": "/project",
        "pid": 42,
        "process_identity": f"{OLD_BOOT}:555",
        "claim": "#4 | 42 | agent | demo | 20261226121512",
    }
    return {
        "turn": turn,
        "agent": _working("a", pause="restart"),
        "hijack": {
            "schema_version": 1,
            "revision": 3,
            "hijack_id": "h1",
            "state": "held",
            "origin": "reboot",
            "restart_id": restart_id,
            "project_file": "/project",
            "artifacts_dir": "a",
            "workspace_num": 4,
            "expected_claim_owner_pid": 42,
            "interrupted_turn": {**turn, "turn_phase": "provider_running"},
            "save_result": (
                {"state": "verified"}
                if saved
                else {"state": "failed", "reason": "broken pack"}
            ),
        },
        "pinned_claim": f"{turn['claim']} | PINNED",
    }


def test_a_planned_restart_survives_json_and_brings_its_agent_back() -> None:
    [preview] = facade.judge_before_restart([_working("a", liveness="alive")])
    record = facade.advance_restart(
        _begin(),
        [
            {"event": "agent_listed", "verdict": preview, "name": "agent-a"},
            {"event": "pausing_began"},
            {"event": "agent_pausing", "key": "a"},
        ],
        at=NOW + 1,
    )
    observation = _observation("planned")
    hold = facade.judge_restart_hold(record, observation)["verdict"]["hold"]
    record = facade.advance_restart(
        record,
        [
            {"event": "agent_paused", "key": "a", "hold": hold},
            {"event": "reboot_ordered"},
        ],
        at=NOW + 1,
    )
    record = json.loads(json.dumps(record))
    assert facade.restart_is_active(record)

    opened = _open(previous=record)
    assert opened["outcome"] == "came_back"
    assert opened["superseded"] is None

    decision = facade.judge_restart_hold(opened["record"], observation)
    assert decision["continue_agreed"] and not decision["resume_requested"]
    verdict = decision["verdict"]
    assert verdict["verdict"] == "continue" and verdict["consent"] == "planned"
    record = facade.advance_restart(
        opened["record"],
        [
            {"event": "agent_decided", "verdict": verdict},
            {
                "event": "agent_starting",
                "key": "a",
                "launch_id": "launch-1",
                "hold": hold,
            },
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


def test_resume_after_settlement_is_exact_and_survives_a_deferral() -> None:
    def advance(record: dict[str, Any], *events: dict[str, Any]) -> dict[str, Any]:
        return facade.advance_restart(record, events, at=NOW + 30)

    record = advance(_open()["record"], {"event": "agent_pausing", "key": "a"})
    observation = _observation(record["restart_id"], saved=False)
    decision = facade.judge_restart_hold(record, observation)
    assert not decision["eligible"]
    verdict = decision["verdict"]
    assert verdict["reason"] == "work_not_saved"
    record = advance(
        record, {"event": "agent_decided", "verdict": verdict}, {"event": "settled"}
    )
    assert facade.judge_restart_hold(record, observation)["eligible"]

    resume = {"event": "agent_resumed", "key": "a", "observation": observation}
    for facts in [
        {"stop_requested": True},
        {"bead_canceled": True},
        {"finished": True},
    ]:
        unsafe = {**observation, "agent": {**observation["agent"], **facts}}
        assert not facade.judge_restart_hold(record, unsafe)["eligible"]
        with pytest.raises(ValueError, match="ineligible hold"):
            advance(record, {**resume, "observation": unsafe})

    record = advance(
        record, resume, {"event": "agent_deferred", "key": "a", "note": "offline"}
    )
    decision = facade.judge_restart_hold(json.loads(json.dumps(record)), observation)
    assert decision["resume_requested"] and not decision["eligible"]
    assert decision["verdict"]["consent"] == "explicit"
    start = {
        "event": "agent_starting",
        "key": "a",
        "launch_id": "l",
        "hold": verdict["hold"],
    }
    with pytest.raises(ValueError, match="unconfirmed continuation"):
        advance(record, start)
    record = advance(
        record, {"event": "agent_decided", "verdict": decision["verdict"]}, start
    )
    assert record["agents"]["a"]["state"] == "starting"


def test_processless_pause_and_expiry_use_real_bindings() -> None:
    from sase.agent.hijack.core import (
        agent_hijack_reboot_expiry,
        agent_hijack_reboot_pause,
    )

    observation = _observation("restart")
    request = {
        "restart_id": "restart",
        "current_boot_id": NEW_BOOT,
        "ended_boot_ids": [OLD_BOOT],
        "turn": observation["turn"],
        "observed": observation["turn"],
        "agent": _working("a"),
        "finalizer_alive": False,
        "has_staged_handoff": False,
    }
    assert agent_hijack_reboot_pause(request)["adapter"] == "processless"
    assert not agent_hijack_reboot_pause({**request, "finalizer_alive": True})[
        "eligible"
    ]
    expiry = {
        "record": observation["hijack"],
        "hijacked_at": NOW,
        "ttl_days": 1,
        "now": NOW + 86400,
    }
    warning = agent_hijack_reboot_expiry(expiry)
    assert warning["action"] == "warn"
    assert warning["warn_at"] == NOW + 43200
    expiry.update(warned_at=expiry["now"], warned_key=warning["warning_key"])
    assert agent_hijack_reboot_expiry(expiry)["action"] == "keep"
    expiry["now"] = NOW + 86500
    assert agent_hijack_reboot_expiry(expiry)["action"] == "verify"


def test_a_planned_pause_requires_its_own_verified_hold() -> None:
    [preview] = facade.judge_before_restart([_working("a", liveness="alive")])
    record = facade.advance_restart(
        _begin(),
        [
            {"event": "agent_listed", "verdict": preview},
            {"event": "pausing_began"},
            {"event": "agent_pausing", "key": "a"},
        ],
        at=NOW + 1,
    )
    observation = _observation("planned")
    hold = facade.judge_restart_hold(record, observation)["verdict"]["hold"]
    for change in [
        {"restart_id": "earlier"},
        {"turn_dir": "b"},
        {"revision": 0},
        {"hijack_id": ""},
        {"work_saved": False},
    ]:
        with pytest.raises(ValueError, match="unverified pause"):
            facade.advance_restart(
                record,
                [{"event": "agent_paused", "key": "a", "hold": {**hold, **change}}],
                at=NOW + 2,
            )
    paused = facade.advance_restart(
        record,
        [
            {"event": "agent_paused", "key": "a", "hold": hold},
            {"event": "cancel_began"},
        ],
        at=NOW + 3,
    )
    assert (
        facade.judge_restart_hold(paused, observation)["verdict"]["consent"]
        == "planned"
    )
    off = facade.judge_restart_hold(paused, {**observation, "recovery_off": True})
    assert off["verdict"]["reason"] == "recovery_off"
    for change in [{"hijack_id": "h2"}, {"restart_id": "r2"}, {"revision": 2}]:
        different = {**observation, "hijack": {**observation["hijack"], **change}}
        decision = facade.judge_restart_hold(paused, different)
        assert decision["reason"] == "stale_hold" and decision["verdict"] is None


def test_legacy_rows_confer_no_consent_or_launch_permission() -> None:
    record = _open()["record"]
    record["agents"]["a"] = {
        "state": "held",
        "after": "hold",
        "how": "continue",
        "reason": "working",
        "updated_at": NOW,
    }
    observation = _observation(record["restart_id"])
    assert not facade.judge_restart_hold(record, observation)["eligible"]
    with pytest.raises(ValueError, match="no live hold"):
        facade.advance_restart(record, [{"event": "agent_resumed", "key": "a"}], at=NOW)
    record["agents"]["a"].update(state="pending", after="continue")
    with pytest.raises(ValueError, match="unconfirmed continuation"):
        facade.advance_restart(
            record,
            [{"event": "agent_starting", "key": "a", "launch_id": "bad"}],
            at=NOW,
        )


def test_planned_actions_require_the_same_finisher_and_a_live_checkpoint() -> None:
    key = "a"
    (finishing, working) = facade.judge_before_restart(
        [
            _working(key, liveness="alive", turn_phase="finalizing"),
            _working("b", liveness="alive"),
        ]
    )
    observation = _observation("planned", saved=False)
    finisher = {
        "turn": observation["turn"],
        "verdict": finishing,
        "finishing_seconds": 180,
    }
    worker = {"turn": {**observation["turn"], "turn_dir": "b"}, "verdict": working}
    action = facade.next_restart_action
    record = _begin()
    assert action(
        record, [finisher, worker], canceled=False, interactive=True, rescanned=False
    ) == {"action": "ask_finishers", "keys": [key]}
    assert action(
        record,
        [finisher, worker],
        confirmed=[finisher],
        worker_wait_seconds=5.0,
        worker_elapsed_seconds=5.0,
        canceled=False,
        interactive=True,
        rescanned=False,
    ) == {"action": "pause", "keys": ["b"]}
    changed = {**finisher, "turn": {**observation["turn"], "pid": 45}}
    assert action(
        record,
        [changed],
        confirmed=[finisher],
        canceled=False,
        interactive=False,
        rescanned=True,
    ) == {"action": "cancel"}

    (preview,) = facade.judge_before_restart([_working(key, liveness="alive")])
    record = facade.advance_restart(
        record,
        [
            {"event": "agent_listed", "verdict": preview},
            {"event": "pausing_began"},
            {"event": "agent_pausing", "key": key},
        ],
        at=NOW + 1,
    )
    choice = action(
        record,
        [],
        observations=[observation],
        canceled=False,
        interactive=True,
        rescanned=False,
    )
    assert choice["action"] == "ask_failures"
    (hold,) = choice["holds"]
    event = {
        "event": "agent_pause_unsaved",
        "key": key,
        "hold": hold,
        "observation": observation,
    }
    record = facade.advance_restart(record, [event], at=NOW + 2)
    assert not record["agents"][key]["continue_agreed"]
    record = json.loads(json.dumps(record))
    assert action(record, [], canceled=False, interactive=True, rescanned=False) == {
        "action": "rescan"
    }
    assert action(record, [], canceled=False, interactive=True, rescanned=True) == {
        "action": "cancel"
    }
    assert action(
        record,
        [],
        observations=[observation],
        canceled=False,
        interactive=True,
        rescanned=True,
    ) == {"action": "ready_to_order"}
