"""Redundant launch delivery against finished escalation incidents."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
from typing import Any

import pytest

from sase.agent import escalation_ledger as ledger_mod
from sase.agent.escalation_ledger import (
    apply_incident_event,
    incident_by_id,
    launch_incident,
    list_duplicate_launch_replays,
)

INCIDENT = "inc-replay"
SETTLEMENTS: dict[str, dict[str, str]] = {
    "resolved": {"event": "resolve"},
    "forwarded": {"event": "forward", "category": "stranded", "reason": "again"},
    "failed": {"event": "fail", "reason": "lost"},
    "cancelled": {"event": "cancel", "reason": "stopped"},
}


@pytest.fixture(autouse=True)
def _launched_incident(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    apply_incident_event(
        {
            "event": "reserve",
            "incident_id": INCIDENT,
            "trigger": "question",
            "episode_key": {"kind": "session_boundary", "session_id": "session-1"},
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "policy_digest": "v1",
            "staged_identity": "staged-1",
        }
    )
    assert _launch() is not None


def _launch(**overrides: str) -> dict[str, Any] | None:
    fields = {
        "incident_id": INCIDENT,
        "staged_identity": "staged-1",
        "launch_identity": "launch-1",
        "successor": "session-1--1",
        **overrides,
    }
    return launch_incident(**fields)


def _settle(state: str) -> dict[str, Any]:
    event = {**SETTLEMENTS[state], "incident_id": INCIDENT, "at": "2026-12-21T12:00Z"}
    incident = apply_incident_event(event)["incident"]
    assert incident["state"] == state
    return incident


@pytest.mark.parametrize("state", sorted(SETTLEMENTS))
def test_replayed_launch_of_a_finished_incident_changes_nothing(state: str) -> None:
    settled = _settle(state)
    before = ledger_mod._ledger_path().stat()

    result = _launch()

    assert result is not None
    assert result["replayed"] is True
    assert result["incident"] == settled == incident_by_id(INCIDENT)
    after = ledger_mod._ledger_path().stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert list_duplicate_launch_replays() == []


def test_replay_result_has_the_same_shape_as_a_core_replay() -> None:
    core_replay = _launch()
    _settle("resolved")
    guarded = _launch()

    assert core_replay is not None and guarded is not None
    assert core_replay.keys() == guarded.keys()
    assert core_replay["schema_version"] == guarded["schema_version"]


@pytest.mark.parametrize(
    "mismatch",
    [
        {"launch_identity": "launch-2"},
        {"staged_identity": "staged-2"},
        {"staged_identity": ""},
    ],
)
def test_a_different_launch_of_a_finished_incident_is_still_rejected(
    mismatch: dict[str, str],
) -> None:
    settled = _settle("resolved")

    with pytest.raises(Exception, match="escalation incident|identity"):
        _launch(**mismatch)

    assert incident_by_id(INCIDENT) == settled


def test_a_launch_never_recorded_is_not_mistaken_for_a_replay() -> None:
    apply_incident_event(
        {
            "event": "reserve",
            "incident_id": "inc-unlaunched",
            "trigger": "question",
            "episode_key": {"kind": "session_boundary", "session_id": "session-2"},
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "policy_digest": "v1",
            "staged_identity": "staged-1",
        }
    )
    apply_incident_event(
        {"event": "fail", "incident_id": "inc-unlaunched", "reason": "lost"}
    )

    with pytest.raises(Exception, match="failed \\+ launch"):
        _launch(incident_id="inc-unlaunched")


def test_missing_incident_returns_none() -> None:
    assert _launch(incident_id="inc-unknown") is None
    assert _launch(incident_id="  ") is None


def test_duplicate_launch_while_launched_is_still_counted() -> None:
    result = _launch()

    assert result is not None and result["replayed"] is True
    assert [item["incident_id"] for item in list_duplicate_launch_replays()] == [
        INCIDENT
    ]


def test_settlement_racing_a_replay_is_never_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A replay that starts first must not write its older row over a settlement."""
    reading = threading.Event()
    settle_started = threading.Event()
    original = ledger_mod._read_ledger_unlocked
    replay_thread: list[int] = []

    def _slow_read() -> dict[str, Any]:
        ledger = original()
        if threading.get_ident() in replay_thread and not reading.is_set():
            reading.set()
            assert settle_started.wait(timeout=5)
            # Give an unlocked settlement every chance to land in between.
            threading.Event().wait(0.2)
        return ledger

    monkeypatch.setattr(ledger_mod, "_read_ledger_unlocked", _slow_read)

    def _replay() -> dict[str, Any] | None:
        replay_thread.append(threading.get_ident())
        return _launch()

    def _resolve() -> dict[str, Any]:
        assert reading.wait(timeout=5)
        settle_started.set()
        return _settle("resolved")

    with ThreadPoolExecutor(max_workers=2) as pool:
        replay = pool.submit(_replay)
        settled = pool.submit(_resolve)
        assert replay.result(timeout=10) is not None
        assert settled.result(timeout=10)["state"] == "resolved"

    incident = incident_by_id(INCIDENT)
    assert incident is not None and incident["state"] == "resolved"
