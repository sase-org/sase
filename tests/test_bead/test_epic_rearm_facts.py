"""Epic re-arm fact collection: slot identity, per-slot facts, fail-closed.

Slots are real agent artifact dirs resolved through the agent owner view,
and verdicts come from the real sase-core reducer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.bead.epic_rearm import (
    SLOT_ROLE_LAND,
    SLOT_ROLE_OTHER,
    SLOT_ROLE_PHASE,
    _collect_epic_rearm_facts,
    epic_slot_identity,
    evaluate_rearm,
)
from sase.bead.model import IssueType
from sase.bead.project import BeadProject
from sase.bead.zombie import ZombieReport
from sase.core.epic_rearm_facade import (
    EPIC_REARM_ACTION_REARM,
    EPIC_REARM_ACTION_SKIP,
)
from sase.core.zombie_facade import ZombieEvaluationReport, ZombieVerdict

from ._epic_rearm_helpers import (
    BOOT_NOW,
    BOOT_OLD,
    PROJECT,
    STARTED_EPOCH,
    land_name,
    pin_boot,
    route_home,
    route_store,
    write_slot,
)
from .cli_work_helpers import seed_diamond

CUTOFF = STARTED_EPOCH - 60.0


@pytest.fixture
def epic(project_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    pin_boot(monkeypatch)
    home = route_home(monkeypatch, project_dir)
    route_store(monkeypatch, project_dir)
    epic_id, phase_ids = seed_diamond(project_dir)
    return {
        "home": home,
        "project_dir": project_dir,
        "epic_id": epic_id,
        "phase_ids": phase_ids,
    }


def _facts(epic_id: str, **kwargs: Any) -> dict[str, Any]:
    options: dict[str, Any] = {
        "current_boot_id": BOOT_NOW,
        "cutoff": CUTOFF,
        "include_zombie": False,
    }
    options.update(kwargs)
    payload = _collect_epic_rearm_facts(PROJECT, [epic_id], **options)
    (epic_facts,) = payload["epics"]
    return epic_facts


def _verdict(epic_id: str, **kwargs: Any) -> Any:
    options: dict[str, Any] = {
        "current_boot_id": BOOT_NOW,
        "cutoff": CUTOFF,
        "include_zombie": False,
    }
    options.update(kwargs)
    report = evaluate_rearm(PROJECT, [epic_id], **options)
    (verdict,) = report.verdicts
    return verdict


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ({"epic_bead_id": "e-1", "name": "e-1.3"}, ("e-1", SLOT_ROLE_PHASE)),
        ({"epic_bead_id": "e-1", "name": "e-1.land"}, ("e-1", SLOT_ROLE_LAND)),
        ({"epic_bead_id": "e-1", "name": "e-1"}, ("e-1", SLOT_ROLE_LAND)),
        (
            {"agent_clan": "e-1", "clan_tribe": "epic", "name": "e-1.2"},
            ("e-1", SLOT_ROLE_PHASE),
        ),
        (
            {"epic_bead_id": "e-1", "name": "renamed", "phase_bead_id": "renamed"},
            ("e-1", SLOT_ROLE_PHASE),
        ),
        ({"epic_bead_id": "e-1", "name": "e-1.1--plan"}, ("e-1", SLOT_ROLE_OTHER)),
        ({"epic_bead_id": "e-1", "name": "e-1.2.land"}, ("e-1", SLOT_ROLE_OTHER)),
        ({"agent_clan": "e-1", "clan_tribe": "team", "name": "e-1.2"}, None),
        ({"name": "e-1.2"}, None),
        (None, None),
    ],
)
def test_epic_slot_identity(meta: Any, expected: tuple[str, str] | None) -> None:
    assert epic_slot_identity(meta) == expected


def test_previous_boot_land_waiter_rearms(epic: dict[str, Any]) -> None:
    epic_id = epic["epic_id"]
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)

    verdict = _verdict(epic_id)

    assert verdict.action == EPIC_REARM_ACTION_REARM
    assert verdict.reason == "eligible"
    assert verdict.rearm_slots == (land_name(epic_id),)
    assert verdict.land_agent == land_name(epic_id)


def test_slot_facts_carry_every_contract_field(epic: dict[str, Any]) -> None:
    epic_id = epic["epic_id"]
    phase_id = epic["phase_ids"][0]
    land_dir = write_slot(
        epic["home"],
        land_name(epic_id),
        epic_id=epic_id,
        booted_at=None,
        extra_meta={
            "run_started_at": "2026-12-15T12:00:30+00:00",
            "launch_submitted_at": "2026-12-15T11:00:00Z",
        },
    )
    phase_dir = write_slot(
        epic["home"],
        phase_id,
        epic_id=epic_id,
        phase_bead_id=phase_id,
        stopped=True,
        kill_intent=True,
        source_machine="apollo",
    )

    facts = _facts(epic_id, observed_dirs=[str(phase_dir)])
    slots = {slot["name"]: slot for slot in facts["slots"]}

    assert facts["epic_status"] == "open"
    assert facts["zombie_state"] is None
    assert facts["already_rearmed"] is False
    assert slots[land_name(epic_id)] == {
        "name": land_name(epic_id),
        "artifact_dir": str(land_dir),
        "role": SLOT_ROLE_LAND,
        "pending_wait": True,
        "done": False,
        "remote": False,
        "liveness": "dead",
        "identity_boot_id": BOOT_OLD,
        "stopped": False,
        "user_kill_intent": False,
        "started_at": STARTED_EPOCH + 30.0,
        "observed_alive_after_cutoff": False,
        "restart_key": None,
    }
    phase = slots[phase_id]
    assert phase["role"] == SLOT_ROLE_PHASE
    assert phase["stopped"] is True
    assert phase["user_kill_intent"] is True
    assert phase["remote"] is True
    assert phase["started_at"] == STARTED_EPOCH
    assert phase["observed_alive_after_cutoff"] is True


def test_pending_wait_follows_the_wait_marker_rules(epic: dict[str, Any]) -> None:
    epic_id = epic["epic_id"]
    p1, p2, p3, _p4 = epic["phase_ids"]
    released = write_slot(epic["home"], p1, epic_id=epic_id, phase_bead_id=p1)
    (released / "ready.json").write_text("{}", encoding="utf-8")
    hijacked = write_slot(epic["home"], p2, epic_id=epic_id, phase_bead_id=p2)
    (hijacked / "waiting.json").write_text(
        '{"cancelled_by_hijack": true}', encoding="utf-8"
    )
    write_slot(epic["home"], p3, epic_id=epic_id, phase_bead_id=p3, done=True)
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)

    slots = {slot["name"]: slot for slot in _facts(epic_id)["slots"]}

    assert slots[p1]["pending_wait"] is False
    assert slots[p2]["pending_wait"] is False
    assert slots[p3]["pending_wait"] is False
    assert slots[p3]["done"] is True
    assert slots[land_name(epic_id)]["pending_wait"] is True


def test_records_of_another_epic_are_not_slots(epic: dict[str, Any]) -> None:
    """A record under the legacy land name that names a different epic."""
    epic_id = epic["epic_id"]
    write_slot(
        epic["home"],
        epic_id,
        epic_id="other-epic",
        suffix="foreign",
        alive=True,
    )
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)

    facts = _facts(epic_id)

    assert [slot["name"] for slot in facts["slots"]] == [land_name(epic_id)]
    assert _verdict(epic_id).action == EPIC_REARM_ACTION_REARM


def test_live_phase_runner_is_a_live_owner(epic: dict[str, Any]) -> None:
    epic_id = epic["epic_id"]
    phase_id = epic["phase_ids"][0]
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)
    write_slot(
        epic["home"],
        phase_id,
        epic_id=epic_id,
        phase_bead_id=phase_id,
        waiting=False,
        alive=True,
    )

    verdict = _verdict(epic_id)

    assert verdict.reason == "live_owner"
    assert verdict.live_slots == (phase_id,)


def test_already_rearmed_and_cutoff_inputs_reach_the_reducer(
    epic: dict[str, Any],
) -> None:
    epic_id = epic["epic_id"]
    land_dir = write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)

    assert _verdict(epic_id, already_rearmed={epic_id}).reason == "already_rearmed"
    assert _verdict(epic_id, cutoff=None).reason == "pre_cutoff"
    assert _verdict(epic_id, cutoff=STARTED_EPOCH + 60).reason == "pre_cutoff"
    observed = _verdict(
        epic_id, cutoff=STARTED_EPOCH + 60, observed_dirs=[str(land_dir)]
    )
    assert observed.action == EPIC_REARM_ACTION_REARM


def test_unreadable_store_fails_closed(
    epic: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id = epic["epic_id"]
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project", lambda _p: None
    )

    assert _facts(epic_id)["epic_status"] == "unknown"
    verdict = _verdict(epic_id)
    assert (verdict.action, verdict.reason) == (EPIC_REARM_ACTION_SKIP, "epic_unknown")


def test_unreadable_plan_fails_closed(
    epic: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id = epic["epic_id"]
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)

    def broken_plan(*_args: Any) -> Any:
        raise RuntimeError("plan unreadable")

    monkeypatch.setattr(
        "sase.bead.work.build_epic_work_plan_from_beads_dir", broken_plan
    )

    facts = _facts(epic_id)
    assert (facts["epic_status"], facts["slots"]) == ("unknown", [])
    assert _verdict(epic_id).reason == "epic_unknown"


def test_unreadable_agent_index_fails_closed(
    epic: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id = epic["epic_id"]
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)
    loads: list[int] = []

    def broken_view() -> Any:
        loads.append(1)
        raise OSError("index unreadable")

    monkeypatch.setattr(
        "sase.bead.cli_work_cleanup_targets.load_agent_owner_view", broken_view
    )

    with BeadProject(epic["project_dir"]) as project:
        second = project.create("Second epic", IssueType.PLAN)
    payload = _collect_epic_rearm_facts(
        PROJECT,
        [epic_id, second.id],
        current_boot_id=BOOT_NOW,
        cutoff=CUTOFF,
        include_zombie=False,
    )

    assert [item["epic_status"] for item in payload["epics"]] == [
        "unknown",
        "unknown",
    ]
    assert loads == [1]


def test_closed_and_missing_epics_skip_slot_collection(
    epic: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id = epic["epic_id"]
    monkeypatch.setattr(
        "sase.bead.cli_work_cleanup_targets.load_agent_owner_view",
        lambda: pytest.fail("closed and missing epics must not scan agents"),
    )
    with BeadProject(epic["project_dir"]) as project:
        project.close(epic["phase_ids"])
        project.close([epic_id])

    payload = _collect_epic_rearm_facts(
        PROJECT,
        [epic_id, "nope-404"],
        current_boot_id=BOOT_NOW,
        cutoff=CUTOFF,
        include_zombie=False,
    )

    assert [item["epic_status"] for item in payload["epics"]] == [
        "closed",
        "missing",
    ]


def _zombie_report(*rows: ZombieVerdict, failed: bool = False) -> ZombieReport:
    return ZombieReport(
        report=ZombieEvaluationReport(rows=tuple(rows)),
        project=PROJECT,
        titles={},
        generated_at=0.0,
        collection_failed=failed,
        failure_reason="store unreadable" if failed else None,
    )


def test_zombie_state_is_read_once_and_defers(
    epic: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id = epic["epic_id"]
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)
    loads: list[str] = []

    def load(project: str) -> ZombieReport:
        loads.append(project)
        return _zombie_report(
            ZombieVerdict(plan_id=epic_id, state="zombie", zombie=True)
        )

    monkeypatch.setattr("sase.bead.zombie.load_zombie_report", load)

    payload = _collect_epic_rearm_facts(
        PROJECT,
        [epic_id, epic_id, "nope-404"],
        current_boot_id=BOOT_NOW,
        cutoff=CUTOFF,
        include_zombie=True,
    )

    assert loads == [PROJECT]
    assert [item["epic_id"] for item in payload["epics"]] == [epic_id, "nope-404"]
    assert payload["epics"][0]["zombie_state"] == "zombie"
    assert _verdict(epic_id, include_zombie=True).reason == "zombie_deferred"


def test_failed_zombie_report_fails_closed(
    epic: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id = epic["epic_id"]
    write_slot(epic["home"], land_name(epic_id), epic_id=epic_id)
    monkeypatch.setattr(
        "sase.bead.zombie.load_zombie_report",
        lambda _project: _zombie_report(failed=True),
    )

    assert _verdict(epic_id, include_zombie=True).reason == "epic_unknown"
    # Without the zombie report the same facts re-arm.
    assert _verdict(epic_id).action == EPIC_REARM_ACTION_REARM
