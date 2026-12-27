"""Tests for the epic re-arm facade, through the real sase_core_rs binding."""

from __future__ import annotations

from typing import Any

import pytest

from sase.core import epic_rearm_facade as facade

NOW_BOOT = "boot-now"
OLD_BOOT = "boot-old"
CUTOFF = 1_800_000_000.0


def _waiter(name: str, role: str, **overrides: Any) -> dict[str, Any]:
    slot: dict[str, Any] = {
        "name": name,
        "artifact_dir": f"/artifacts/{name}",
        "role": role,
        "pending_wait": True,
        "liveness": "dead",
        "identity_boot_id": OLD_BOOT,
        "started_at": CUTOFF + 60.0,
    }
    slot.update(overrides)
    return slot


def _epic(epic_id: str, *slots: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    epic: dict[str, Any] = {
        "project_id": "proj",
        "epic_id": epic_id,
        "epic_status": "in_progress",
        "slots": list(slots),
    }
    epic.update(overrides)
    return epic


def _payload(*epics: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": facade.EPIC_REARM_WIRE_SCHEMA_VERSION,
        "current_boot_id": NOW_BOOT,
        "cutoff": CUTOFF,
        "guard": False,
        "epics": list(epics),
    }
    payload.update(overrides)
    return payload


def test_previous_boot_waiters_rearm_through_real_binding() -> None:
    report = facade.evaluate_epic_rearm(
        _payload(
            _epic(
                "e",
                _waiter("e.land", "land"),
                _waiter("e.1", "phase"),
                _waiter("e.2", "phase", identity_boot_id=NOW_BOOT),
            )
        )
    )

    assert report.schema_version == facade.EPIC_REARM_WIRE_SCHEMA_VERSION
    assert report.verdicts == (
        facade.EpicRearmVerdict(
            project_id="proj",
            epic_id="e",
            action=facade.EPIC_REARM_ACTION_REARM,
            reason="eligible",
            rearm_slots=("e.1", "e.land"),
            crashed_slots=(
                facade.EpicRearmCrashedSlot(name="e.2", artifact_dir="/artifacts/e.2"),
            ),
            live_slots=(),
            land_agent="e.land",
            slot_skips={"same_boot": 1},
        ),
    )
    assert report.counts["epic_eligible"] == 1
    assert report.counts["slot_previous_boot"] == 2
    assert report.counts["slot_same_boot"] == 1


def test_live_owner_and_skip_verdicts_through_real_binding() -> None:
    report = facade.evaluate_epic_rearm(
        _payload(
            _epic(
                "b",
                _waiter("b.land", "land"),
                _waiter(
                    "b.1",
                    "phase",
                    pending_wait=False,
                    liveness="alive",
                    identity_boot_id=NOW_BOOT,
                ),
            ),
            _epic("a", _waiter("a.land", "land"), epic_status="closed"),
            _epic("c", _waiter("c.land", "land"), zombie_state="zombie"),
        )
    )

    by_epic = {verdict.epic_id: verdict for verdict in report.verdicts}
    assert [verdict.epic_id for verdict in report.verdicts] == ["a", "b", "c"]
    assert by_epic["a"].action == facade.EPIC_REARM_ACTION_SKIP
    assert by_epic["a"].reason == "epic_closed"
    assert by_epic["b"].action == facade.EPIC_REARM_ACTION_NOTIFY_LIVE_OWNER
    assert by_epic["b"].reason == "live_owner"
    assert by_epic["b"].live_slots == ("b.1",)
    assert by_epic["b"].rearm_slots == ()
    assert by_epic["c"].reason == "zombie_deferred"


def test_unarmed_cutoff_reports_every_reason_at_zero_or_more() -> None:
    report = facade.evaluate_epic_rearm(
        _payload(_epic("e", _waiter("e.land", "land")), cutoff=None)
    )

    (verdict,) = report.verdicts
    assert verdict.action == facade.EPIC_REARM_ACTION_SKIP
    assert verdict.reason == "pre_cutoff"
    assert report.counts["epic_pre_cutoff"] == 1
    assert report.counts["epic_no_boot_id"] == 0
    assert report.counts["slot_pre_cutoff"] == 1
    assert len(report.counts) == 22


def test_guard_mode_ignores_cutoff_and_rearm_record() -> None:
    epic = _epic(
        "e",
        _waiter("e.land", "land", started_at=CUTOFF - 3_600.0),
        already_rearmed=True,
    )

    unguarded = facade.evaluate_epic_rearm(_payload(epic))
    guarded = facade.evaluate_epic_rearm(_payload(epic, guard=True))

    assert unguarded.verdicts[0].reason == "pre_cutoff"
    assert guarded.verdicts[0].action == facade.EPIC_REARM_ACTION_REARM


def test_a_restart_that_still_looks_for_agents_defers_the_epic() -> None:
    payload = _payload(_epic("e", _waiter("e.land", "land")))
    payload["restarts"] = {"recovers": True, "scan_complete": False}

    (verdict,) = facade.evaluate_epic_rearm(payload).verdicts

    assert verdict.action == facade.EPIC_REARM_ACTION_SKIP
    assert verdict.reason == "restart_active"


def test_binding_rejections_surface_as_value_error() -> None:
    with pytest.raises(ValueError, match="EpicRearmInputWire"):
        facade.evaluate_epic_rearm({"current_boot_id": NOW_BOOT, "surprise": 1})
    with pytest.raises(ValueError, match="schema_version 99"):
        facade.evaluate_epic_rearm(_payload(schema_version=99))


def test_missing_binding_raises_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(facade, "optional_rust_binding", lambda _name: None)

    with pytest.raises(RuntimeError, match="predates the epic re-arm contract"):
        facade.evaluate_epic_rearm(_payload())


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ([], "non-mapping report"),
        ({"schema_version": True, "verdicts": [], "counts": {}}, "schema_version"),
        ({"schema_version": 1, "verdicts": "x", "counts": {}}, "non-list verdicts"),
        ({"schema_version": 1, "verdicts": [], "counts": None}, "non-mapping counts"),
        (
            {
                "schema_version": 1,
                "verdicts": [
                    {
                        "project_id": "proj",
                        "epic_id": "e",
                        "action": "launch",
                        "reason": "eligible",
                    }
                ],
                "counts": {},
            },
            "unknown action",
        ),
        (
            {"schema_version": 1, "verdicts": [], "counts": {"epic_eligible": "1"}},
            "malformed counts entry",
        ),
    ],
)
def test_malformed_reports_raise_runtime_error(
    monkeypatch: pytest.MonkeyPatch, raw: object, message: str
) -> None:
    monkeypatch.setattr(facade, "optional_rust_binding", lambda _name: lambda _p: raw)

    with pytest.raises(RuntimeError, match=message):
        facade.evaluate_epic_rearm(_payload())
