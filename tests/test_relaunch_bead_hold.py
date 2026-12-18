"""Phase 2: durable relaunch hold store, collectors, and cache invalidation."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import sase.scripts._chop_wait_checks_stranded as stranded_cache
from sase.bead import zombie as zombie_module
from sase.bead.relaunch_hold import (
    EDIT_HOLD_TTL_SECONDS,
    SETTLE_HOLD_TTL_SECONDS,
    active_relaunch_held_beads,
    acquire_relaunch_bead_holds,
    attach_relaunch_hold_procs,
    extract_relaunch_bead_ids_from_prompt,
    release_relaunch_holds,
    release_tui_relaunch_holds,
    relaunch_hold_target_for_agent,
    rename_relaunch_hold_proc_id,
    restore_relaunch_holds_to_editing,
    settle_relaunch_holds_for_proc,
    transition_relaunch_holds_to_launching,
)
from sase.bead.stranded_facts import collect_stranded_work_input
from sase.core.stranded_work_facade import reduce_stranded_work

from tests._stranded_collector_helpers import (
    PROJECT,
    bead_facts,
    phase,
    record,
    wire_collector,
)


def _op() -> str:
    import uuid

    return uuid.uuid4().hex


def _holds_dir() -> Path:
    from sase.core.paths import sase_home

    return sase_home() / "relaunch_bead_holds"


def _read_raw(operation_id: str) -> dict:
    path = _holds_dir() / f"{operation_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_acquire_and_active_editing_hold() -> None:
    op = _op()
    assert acquire_relaunch_bead_holds(op, [("proj", "sase-1.2")]) is True
    assert active_relaunch_held_beads("proj") == frozenset({"sase-1.2"})
    assert active_relaunch_held_beads("other") == frozenset()
    # Empty targets write nothing.
    assert acquire_relaunch_bead_holds(_op(), []) is False


def test_acquire_dedupes_and_refreshes() -> None:
    op = _op()
    now = time.time()
    assert (
        acquire_relaunch_bead_holds(op, [("p", "sase-1.2"), ("p", "sase-1.2")], now=now)
        is True
    )
    raw = _read_raw(op)
    assert len(raw["targets"]) == 1
    later = now + 60.0
    assert acquire_relaunch_bead_holds(op, [("p", "sase-1.2")], now=later) is True
    refreshed = float(_read_raw(op)["targets"][0]["expires_at"])
    assert refreshed == pytest.approx(later + EDIT_HOLD_TTL_SECONDS)


def test_transition_to_launching_filters_by_bead_ids() -> None:
    op = _op()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2"), ("p", "sase-1.3")])
    assert (
        transition_relaunch_holds_to_launching(
            op, launch_id="L1", bead_ids=["sase-1.2"]
        )
        is True
    )
    # The untouched bead stays editing: releasing only editing drops it.
    assert release_relaunch_holds(op, phase_filter=("editing",)) is True
    assert active_relaunch_held_beads("p") == frozenset({"sase-1.2"})
    raw = _read_raw(op)
    assert raw["targets"][0]["phase"] == "launching"
    assert raw["targets"][0]["launch_id"] == "L1"


def test_transition_all_editing_when_bead_ids_none() -> None:
    op = _op()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2"), ("p", "sase-1.3")])
    assert transition_relaunch_holds_to_launching(op, launch_id="L9") is True
    raw = _read_raw(op)
    assert {t["bead_id"] for t in raw["targets"]} == {"sase-1.2", "sase-1.3"}
    assert all(t["phase"] == "launching" for t in raw["targets"])


def test_attach_rename_restore_settle_cycle() -> None:
    op = _op()
    now = time.time()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2")], now=now)
    assert transition_relaunch_holds_to_launching(op, launch_id="L1", now=now) is True
    assert (
        attach_relaunch_hold_procs(op, launch_id="L1", proc_ids=["proc-a"], now=now)
        is True
    )
    assert _read_raw(op)["targets"][0]["launch_proc_ids"] == ["proc-a"]
    assert rename_relaunch_hold_proc_id("proc-a", "proc-b", now=now) is True
    assert _read_raw(op)["targets"][0]["launch_proc_ids"] == ["proc-b"]
    # Restore to editing clears the launch binding.
    assert restore_relaunch_holds_to_editing(op, launch_id="L1", now=now) is True
    target = _read_raw(op)["targets"][0]
    assert target["phase"] == "editing"
    assert target["launch_id"] is None
    assert target["launch_proc_ids"] == []
    # Re-launch, attach, then settle on success keeps a settling hold.
    assert transition_relaunch_holds_to_launching(op, launch_id="L2", now=now) is True
    assert (
        attach_relaunch_hold_procs(op, launch_id="L2", proc_ids=["proc-b"], now=now)
        is True
    )
    assert settle_relaunch_holds_for_proc("proc-b", succeeded=True, now=now) is True
    target = _read_raw(op)["targets"][0]
    assert target["phase"] == "settling"
    assert active_relaunch_held_beads("p", now=now + 10.0) == frozenset({"sase-1.2"})
    # Failure drops the target entirely.
    op2 = _op()
    acquire_relaunch_bead_holds(op2, [("p", "sase-9.9")], now=now)
    transition_relaunch_holds_to_launching(op2, launch_id="L3", now=now)
    attach_relaunch_hold_procs(op2, launch_id="L3", proc_ids=["proc-f"], now=now)
    assert settle_relaunch_holds_for_proc("proc-f", succeeded=False, now=now) is True
    assert active_relaunch_held_beads("p", now=now) == frozenset({"sase-1.2"})


def test_settle_never_clobbers_restored_editing() -> None:
    op = _op()
    now = time.time()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2")], now=now)
    transition_relaunch_holds_to_launching(op, launch_id="L1", now=now)
    attach_relaunch_hold_procs(op, launch_id="L1", proc_ids=["proc-x"], now=now)
    # The user cancelled back to editing before the proc completed.
    assert restore_relaunch_holds_to_editing(op, launch_id="L1", now=now) is True
    assert settle_relaunch_holds_for_proc("proc-x", succeeded=True, now=now) is False
    target = _read_raw(op)["targets"][0]
    assert target["phase"] == "editing"


def test_release_filters_and_cancel_grace() -> None:
    op = _op()
    now = time.time()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2"), ("p", "sase-1.3")], now=now)
    assert release_relaunch_holds(op, bead_ids=["sase-1.2"], now=now) is True
    assert active_relaunch_held_beads("p", now=now) == frozenset({"sase-1.3"})
    # Cancel grace downgrades to settling instead of removing.
    assert (
        release_relaunch_holds(
            op, bead_ids=["sase-1.3"], settle_ttl_seconds=120.0, now=now
        )
        is True
    )
    assert active_relaunch_held_beads("p", now=now + 10.0) == frozenset({"sase-1.3"})
    assert active_relaunch_held_beads("p", now=now + 200.0) == frozenset()
    # Settling file with no active targets is pruned on read.
    assert not (_holds_dir() / f"{op}.json").exists()


def test_release_tui_holds_keeps_proc_backed_and_settling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = time.time()
    op_edit = _op()
    acquire_relaunch_bead_holds(op_edit, [("p", "sase-1.2")], now=now)
    # Proc-backed launching hold in a second operation from the same TUI.
    op_launch = _op()
    acquire_relaunch_bead_holds(op_launch, [("p", "sase-1.3")], now=now)
    transition_relaunch_holds_to_launching(op_launch, launch_id="L1", now=now)
    attach_relaunch_hold_procs(
        op_launch, launch_id="L1", proc_ids=["proc-keep"], now=now
    )

    def fake_get_proc(proc_id: str, **_kwargs: object) -> object | None:
        assert proc_id == "proc-keep"
        return SimpleNamespace(status="running", finished_at=None)

    monkeypatch.setattr("sase.procs.store.get_proc", fake_get_proc)
    monkeypatch.setattr(
        "sase.procs.store.read_proc_snapshot", lambda **_k: SimpleNamespace()
    )
    assert release_tui_relaunch_holds() is True
    assert active_relaunch_held_beads("p", now=now) == frozenset({"sase-1.3"})
    assert not (_holds_dir() / f"{op_edit}.json").exists()
    assert (_holds_dir() / f"{op_launch}.json").exists()


def test_dead_tui_pid_fails_open_inactive_and_prunes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    op = _op()
    now = time.time()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2")], now=now)
    monkeypatch.setattr(
        "sase.agent.process_tree.process_is_running", lambda _pid: False
    )
    assert active_relaunch_held_beads("p", now=now) == frozenset()
    assert not (_holds_dir() / f"{op}.json").exists()


def test_expired_hold_inactive_and_pruned() -> None:
    op = _op()
    now = time.time()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2")], now=now, ttl_seconds=10.0)
    assert active_relaunch_held_beads("p", now=now + 5.0) == frozenset({"sase-1.2"})
    assert active_relaunch_held_beads("p", now=now + 60.0) == frozenset()
    assert not (_holds_dir() / f"{op}.json").exists()


def test_corrupt_file_pruned() -> None:
    op = _op()
    _holds_dir().mkdir(parents=True, exist_ok=True)
    (_holds_dir() / f"{op}.json").write_text("{not json", encoding="utf-8")
    assert active_relaunch_held_beads("p") == frozenset()
    assert not (_holds_dir() / f"{op}.json").exists()


def test_proc_lifecycle_states(monkeypatch: pytest.MonkeyPatch) -> None:
    now = time.time()
    finished_recent = datetime.fromtimestamp(now - 10.0, UTC).isoformat()
    finished_old = datetime.fromtimestamp(now - 500.0, UTC).isoformat()
    states = {
        "proc-run": ("running", None),
        "proc-done": ("success", finished_recent),
        "proc-stale": ("success", finished_old),
        "proc-fail": ("error", finished_recent),
        "proc-killed": ("killed", finished_recent),
    }

    def fake_get_proc(proc_id: str, **_kwargs: object) -> object | None:
        if proc_id not in states:
            return None
        status, finished_at = states[proc_id]
        return SimpleNamespace(status=status, finished_at=finished_at)

    monkeypatch.setattr("sase.procs.store.get_proc", fake_get_proc)
    monkeypatch.setattr(
        "sase.procs.store.read_proc_snapshot", lambda **_k: SimpleNamespace()
    )

    cases = [
        ("proc-run", True),
        ("proc-done", True),
        ("proc-stale", False),
        ("proc-fail", False),
        ("proc-killed", False),
        ("proc-missing", False),
    ]
    for index, (proc_id, expected) in enumerate(cases):
        op = _op()
        acquire_relaunch_bead_holds(op, [(f"proj-{index}", f"bead-{index}")], now=now)
        transition_relaunch_holds_to_launching(
            op, launch_id=f"L-{index}", now=now, ttl_seconds=300.0
        )
        attach_relaunch_hold_procs(
            op, launch_id=f"L-{index}", proc_ids=[proc_id], now=now
        )
        held = active_relaunch_held_beads(f"proj-{index}", now=now)
        assert (f"bead-{index}" in held) is expected, proc_id


def test_proc_hold_survives_tui_exit_while_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = time.time()
    op = _op()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2")], now=now)
    transition_relaunch_holds_to_launching(op, launch_id="L1", now=now)
    attach_relaunch_hold_procs(op, launch_id="L1", proc_ids=["proc-live"], now=now)

    def fake_get_proc(proc_id: str, **_kwargs: object) -> object | None:
        assert proc_id == "proc-live"
        return SimpleNamespace(status="running", finished_at=None)

    monkeypatch.setattr("sase.procs.store.get_proc", fake_get_proc)
    monkeypatch.setattr(
        "sase.procs.store.read_proc_snapshot", lambda **_k: SimpleNamespace()
    )
    # The owning TUI died, but the durable proc is still running.
    monkeypatch.setattr(
        "sase.agent.process_tree.process_is_running", lambda _pid: False
    )
    assert active_relaunch_held_beads("p", now=now) == frozenset({"sase-1.2"})


def test_extract_bead_ids_from_prompt() -> None:
    assert extract_relaunch_bead_ids_from_prompt("") == frozenset()
    assert extract_relaunch_bead_ids_from_prompt("no directives here") == frozenset()
    assert extract_relaunch_bead_ids_from_prompt(
        "%id(worker, bead=sase-8f.2)\nDo work"
    ) == frozenset({"sase-8f.2"})
    assert extract_relaunch_bead_ids_from_prompt(
        "%id(sase-1n6.2)\nDo work"
    ) == frozenset({"sase-1n6.2"})
    multi = "first\n---\n%id(worker, bead=sase-1.2)\nDo\n---\n%id(worker, bead=sase-1.3)\nDo"
    assert extract_relaunch_bead_ids_from_prompt(multi) == frozenset(
        {"sase-1.2", "sase-1.3"}
    )
    # .land names derive the epic id.
    assert extract_relaunch_bead_ids_from_prompt(
        "%id(land, clan=proj-epic, bead=proj-epic)\nWork"
    ) == frozenset({"proj-epic"})


def test_target_for_agent_prefers_phase_bead_then_prompt_then_name() -> None:
    phase_agent = SimpleNamespace(
        project_file="/tmp/proj/proj.sase",
        phase_bead_id="sase-1.2",
        presented_agent_name="other",
        agent_name="other",
        agent_session="other",
    )
    assert relaunch_hold_target_for_agent(phase_agent) == ("proj", "sase-1.2")

    prompt_agent = SimpleNamespace(
        project_file="/tmp/proj/proj.sase",
        phase_bead_id=None,
        presented_agent_name="worker",
        agent_name="worker",
        agent_session="worker",
    )
    assert relaunch_hold_target_for_agent(
        prompt_agent, prepared_prompt="%id(worker, bead=sase-8f.2)\nDo"
    ) == ("proj", "sase-8f.2")
    # Ambiguous multi-bead prompts fall through to the agent name.
    assert relaunch_hold_target_for_agent(
        SimpleNamespace(
            project_file="/tmp/proj/proj.sase",
            phase_bead_id=None,
            presented_agent_name="sase-1.5",
            agent_name="sase-1.5",
            agent_session="sase-1.5",
        ),
        prepared_prompt=("%id(a, bead=sase-1.2)\n---\n%id(b, bead=sase-1.3)"),
    ) == ("proj", "sase-1.5")
    land_agent = SimpleNamespace(
        project_file="/tmp/proj/proj.sase",
        phase_bead_id=None,
        presented_agent_name="sase-1.land",
        agent_name="sase-1.land",
        agent_session="sase-1.land",
    )
    assert relaunch_hold_target_for_agent(land_agent) == ("proj", "sase-1")
    assert (
        relaunch_hold_target_for_agent(
            SimpleNamespace(project_file=None, phase_bead_id="sase-1.2")
        )
        is None
    )
    assert (
        relaunch_hold_target_for_agent(
            SimpleNamespace(
                project_file="/tmp/proj/proj.sase",
                phase_bead_id=None,
                presented_agent_name="plain",
                agent_name="plain",
                agent_session="plain",
            )
        )
        is None
    )


def test_stranded_collector_sets_relaunch_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    now = 1_700_000_000.0
    artifact = tmp_path / "turn"
    artifact.mkdir()
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [record(artifact, name="sase-1.2", session="sase-1.2")],
    )
    payload = collect_stranded_work_input(PROJECT, now=now)
    assert "relaunch_in_flight" not in bead_facts(payload, "sase-1.2")

    assert acquire_relaunch_bead_holds(_op(), [(PROJECT, "sase-1.2")], now=now) is True
    held_payload = collect_stranded_work_input(PROJECT, now=now)
    assert bead_facts(held_payload, "sase-1.2")["relaunch_in_flight"] is True
    report = reduce_stranded_work(held_payload)
    verdict = next(v for v in report.verdicts if v.bead_id == "sase-1.2")
    assert verdict.state == "owned"
    assert verdict.reason == "relaunch"


def test_zombie_owner_facts_set_relaunch_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = time.time()
    monkeypatch.setattr(
        zombie_module, "session_record_cache", lambda _project, _keys: {}
    )
    beads = [
        {
            "id": "sase-1",
            "title": "Epic",
            "status": "in_progress",
            "issue_type": "plan",
            "tier": "epic",
            "assignee": "sase-1.land",
        }
    ]
    owners = zombie_module._owner_facts("proj", beads, now=now)
    assert "relaunch_in_flight" not in owners[0]

    assert acquire_relaunch_bead_holds(_op(), [("proj", "sase-1")], now=now) is True
    held_owners = zombie_module._owner_facts("proj", beads, now=now)
    assert held_owners[0]["relaunch_in_flight"] is True


def test_zombie_evaluate_with_hold_is_owned_not_zombie() -> None:
    from sase.core.zombie_facade import evaluate_zombie_plans

    snapshot = {
        "schema_version": 1,
        "complete": True,
        "unknown_reason": None,
        "beads": [
            {
                "id": "sase-1",
                "title": "Epic sase-1",
                "status": "in_progress",
                "issue_type": "plan",
                "tier": "epic",
                "parent_id": None,
                "assignee": "sase-1.land",
                "closed_at": None,
                "close_event_id": None,
            },
            {
                "id": "sase-1.1",
                "title": "Phase",
                "status": "closed",
                "issue_type": "phase",
                "parent_id": "sase-1",
                "closed_at": "2026-01-01T00:00:00Z",
                "close_event_id": "phase-close",
            },
        ],
    }
    owners = [
        {
            "plan_id": "sase-1",
            "records_available": True,
            "unknown_reason": None,
            "members": [
                {
                    "name": "sase-1.land",
                    "turn_kind": "agent",
                    "lifecycle": "done",
                    "started_at": 1_767_225_600.0,
                    "ended_at": 1_767_225_700.0,
                }
            ],
            "relaunch_in_flight": True,
        }
    ]
    report = evaluate_zombie_plans(
        {"schema_version": 1, "snapshot": snapshot, "owners": owners}
    )
    row = next(r for r in report.rows if r.plan_id == "sase-1")
    assert row.state == "owned"
    assert row.ownership_reason == "relaunch"
    assert row.zombie is False
    assert row.recovery_eligible is False


def test_wait_checks_cache_invalidates_on_hold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    beads_dir = tmp_path / "beads"
    beads_dir.mkdir()
    monkeypatch.setattr(
        stranded_cache, "canonical_beads_dir_for_project", lambda _p: beads_dir
    )
    fingerprint = ["store-v1"]
    monkeypatch.setattr(
        stranded_cache.bead_read_facade,
        "store_fingerprint",
        lambda _path: SimpleNamespace(token=fingerprint[0]),
    )
    calls: list[tuple[str, ...]] = []

    def fake_collect(project: str, *, now: float, bead_ids):  # type: ignore[no-untyped-def]
        calls.append(tuple(bead_ids))
        return {"now": now, "beads": []}

    monkeypatch.setattr(stranded_cache, "collect_stranded_work_input", fake_collect)
    monkeypatch.setattr(stranded_cache, "collect_issue_titles", lambda *_a, **_k: {})
    monkeypatch.setattr(
        stranded_cache,
        "reduce_stranded_work",
        lambda facts: SimpleNamespace(verdicts=(), stranded_ids=(), blocked_ids=()),
    )
    # Wrap the fake report so the cache writer accepts it.
    from sase.core.stranded_work_facade import StrandedWorkReport

    def reduce_and_wrap(facts):  # type: ignore[no-untyped-def]
        del facts
        return StrandedWorkReport()

    monkeypatch.setattr(stranded_cache, "reduce_stranded_work", reduce_and_wrap)

    project = "cache-proj"
    requested = ("sase-1.2",)
    stranded_cache.collect_targeted_stranded_report(project, requested, now=100.0)
    stranded_cache.collect_targeted_stranded_report(project, requested, now=101.0)
    assert len(calls) == 1
    first_key = stranded_cache._cache_key(project, requested, "store-v1", ())

    op = _op()
    assert acquire_relaunch_bead_holds(op, [(project, "sase-1.2")], now=102.0) is True
    stranded_cache.collect_targeted_stranded_report(project, requested, now=103.0)
    assert len(calls) == 2
    held_key = stranded_cache._cache_key(project, requested, "store-v1", ("sase-1.2",))
    assert held_key != first_key

    # A hold for an unrelated bead does not invalidate this request.
    assert (
        acquire_relaunch_bead_holds(_op(), [(project, "sase-9.9")], now=104.0) is True
    )
    stranded_cache.collect_targeted_stranded_report(project, requested, now=105.0)
    assert len(calls) == 2

    # Releasing the hold restores the original key; the earlier entry is
    # still within TTL here, so the collector correctly reuses it.
    assert release_relaunch_holds(op, now=106.0) is True
    assert stranded_cache._held_for_cache(project, requested, 107.0) == ()
    stranded_cache.collect_targeted_stranded_report(project, requested, now=107.0)
    assert len(calls) == 2


def test_stranded_cache_fingerprint_changes_on_hold() -> None:
    from sase.ace.tui.models._agent_stranded_cache import _stranded_cache_fingerprint
    from sase.ace.tui.models._zombie_report_cache import _zombie_cache_fingerprint

    project = f"fp-proj-{_op()[:8]}"
    before = _stranded_cache_fingerprint(project)
    z_before = _zombie_cache_fingerprint(project)
    op = _op()
    assert acquire_relaunch_bead_holds(op, [(project, "sase-1.2")]) is True
    assert _stranded_cache_fingerprint(project) != before
    assert _zombie_cache_fingerprint(project) != z_before
    assert release_relaunch_holds(op) is True
    assert _stranded_cache_fingerprint(project) == before
    assert _zombie_cache_fingerprint(project) == z_before


def test_wait_checks_suppresses_held_stranded_bead(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tests._axe_chop_wait_checks_helpers import run_wait_checks
    from tests._axe_chop_wait_checks_stranded_beads_helpers import (
        STRANDED_BEAD_ID,
        STRANDED_PARENT_ID,
        ensure_projects_dir,
        make_waiters,
        point_wait_bead_status,
        wire_targeted_collector,
    )
    from sase.notifications.store import load_notifications

    point_wait_bead_status(monkeypatch)
    now = time.time()
    artifact = tmp_path / "stranded-turn"
    artifact.mkdir()
    from sase.core.agent_scan_wire import DoneMarkerWire

    issues = [
        phase(STRANDED_BEAD_ID, assignee=STRANDED_BEAD_ID, parent_id=STRANDED_PARENT_ID)
    ]
    records = [
        record(
            artifact,
            name=STRANDED_BEAD_ID,
            session=STRANDED_BEAD_ID,
            done=DoneMarkerWire(outcome="completed", finished_at=now - 3600),
        )
    ]
    wire_targeted_collector(monkeypatch, tmp_path, issues, records)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ensure_projects_dir(tmp_path)
    make_waiters(tmp_path, "phase-two")

    # Without a hold the dead terminal turn past settle grace alerts.
    run_wait_checks(tmp_path, monkeypatch)
    assert len(load_notifications()) == 1

    # A hold suppresses the alert and invalidates the 60s report cache.
    op = _op()
    assert acquire_relaunch_bead_holds(op, [("proj", STRANDED_BEAD_ID)]) is True
    run_wait_checks(tmp_path, monkeypatch)
    assert load_notifications() == []

    # Releasing the hold resurfaces the alert without a replacement.
    assert release_relaunch_holds(op) is True
    run_wait_checks(tmp_path, monkeypatch)
    assert len(load_notifications()) == 1


def test_escalation_ignores_held_bead(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    now = 1_700_000_000.0
    artifact = tmp_path / "turn"
    artifact.mkdir()
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [record(artifact, name="sase-1.2", session="sase-1.2")],
    )
    assert acquire_relaunch_bead_holds(_op(), [(PROJECT, "sase-1.2")], now=now) is True
    payload = collect_stranded_work_input(PROJECT, now=now)
    report = reduce_stranded_work(payload)
    stranded = [v for v in report.verdicts if v.state == "stranded"]
    assert all(v.bead_id != "sase-1.2" for v in stranded)


def test_settling_hold_survives_proc_completion_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = time.time()
    finished_recent = datetime.fromtimestamp(now - 10.0, UTC).isoformat()

    def fake_get_proc(proc_id: str, **_kwargs: object) -> object | None:
        assert proc_id == "proc-settle"
        return SimpleNamespace(status="success", finished_at=finished_recent)

    monkeypatch.setattr("sase.procs.store.get_proc", fake_get_proc)
    monkeypatch.setattr(
        "sase.procs.store.read_proc_snapshot", lambda **_k: SimpleNamespace()
    )
    op = _op()
    acquire_relaunch_bead_holds(op, [("p", "sase-1.2")], now=now)
    transition_relaunch_holds_to_launching(op, launch_id="L1", now=now)
    attach_relaunch_hold_procs(op, launch_id="L1", proc_ids=["proc-settle"], now=now)
    # Still inside the 90s boot grace after proc completion.
    assert active_relaunch_held_beads("p", now=now + 10.0) == frozenset({"sase-1.2"})
    assert (
        active_relaunch_held_beads(
            "p", now=now + SETTLE_HOLD_TTL_SECONDS + 30.0, prune=False
        )
        == frozenset()
    )
