"""fs-trigger coverage for the shipped chops behind the project completion pulse.

The per-project pulse (``artifacts/.ace_refresh_pulse``) backs
``bead_cancel_checks``/``bead_claim_checks``/``wait_checks``: completions,
dependency waits, and refreshed beads syncs touch it, other run-dir writes do not.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sase.axe.config import ChopConfig
from sase.core.paths import sase_home
from sase.core.time import get_timezone

from tests._axe_default_chop_triggers_helpers import (
    default_chop,
    fire_and_record,
    tick,
)

# Pulse-triggered chops and the lane each lives in. Per-agent pulses written
# inside run directories never match this project-level glob; only the
# project ``artifacts/.ace_refresh_pulse`` does.
_PULSE_CHOPS = (
    ("waits", "bead_cancel_checks"),
    ("waits", "bead_claim_checks"),
    ("agent_waits", "wait_checks"),
)


def _real_run_dir(artifacts: Path, timestamp: str) -> Path:
    """Create a run dir on the real day-sharded ``ace-run/YYYYMM/DD/<run>`` layout."""
    run_dir = artifacts / "ace-run" / timestamp[:6] / timestamp[6:8] / timestamp
    run_dir.mkdir(parents=True)
    return run_dir


def _pulse_baseline(
    lane: str, chop_name: str
) -> tuple[ChopConfig, datetime, Path, Path]:
    """Record the pulse trigger checkpoint for one pulse-triggered chop.

    Returns the chop, the baseline instant, the project's artifacts dir, and
    one pre-existing real-layout run dir. The project pulse file does not
    exist yet, so the baseline token is the stable no-pulse state.
    """
    chop = default_chop(lane, chop_name)
    tz = get_timezone()
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=tz)

    artifacts = sase_home() / "projects" / "demo" / "artifacts"
    run_dir = _real_run_dir(artifacts, "20260101120500")

    fire_and_record(lane, chop, now=t0)
    return chop, t0, artifacts, run_dir


@pytest.mark.parametrize(("lane", "chop_name"), _PULSE_CHOPS)
def test_pulse_chops_skip_idle(lane: str, chop_name: str) -> None:
    chop, t0, _, _ = _pulse_baseline(lane, chop_name)

    idle = tick(lane, chop, now=t0 + timedelta(seconds=10))
    assert idle.outcome == "skip", idle.reason


@pytest.mark.parametrize(("lane", "chop_name"), _PULSE_CHOPS)
def test_pulse_chops_fire_on_done_marker(lane: str, chop_name: str) -> None:
    """A completion written through ``write_done_marker_and_update_index`` fires."""
    from sase.axe.run_agent_exec_markers import (  # noqa: PLC0415
        write_done_marker_and_update_index,
    )

    chop, t0, _, run_dir = _pulse_baseline(lane, chop_name)

    idle = tick(lane, chop, now=t0 + timedelta(seconds=10))
    assert idle.outcome == "skip", idle.reason

    write_done_marker_and_update_index(
        str(run_dir),
        {"patch_name": "dep", "cl_name": "dep", "outcome": "completed"},
    )

    changed = tick(lane, chop, now=t0 + timedelta(seconds=20))
    assert changed.outcome == "fire"
    assert "changed" in changed.reason


@pytest.mark.parametrize(("lane", "chop_name"), _PULSE_CHOPS)
def test_pulse_chops_fire_on_dependency_waiting_marker(
    lane: str, chop_name: str
) -> None:
    """A dependency ``write_waiting_marker`` touches the pulse and fires."""
    from sase.axe.run_agent_wait_markers import write_waiting_marker  # noqa: PLC0415

    chop, t0, artifacts, _ = _pulse_baseline(lane, chop_name)

    waiter_dir = _real_run_dir(artifacts, "20260101120600")
    write_waiting_marker(
        str(waiter_dir),
        {
            "waiting_for": ["dep"],
            "patch_name": "waiter",
            "cl_name": "waiter",
            "timestamp": "20260101120600",
        },
    )

    changed = tick(lane, chop, now=t0 + timedelta(seconds=10))
    assert changed.outcome == "fire"
    assert "changed" in changed.reason


@pytest.mark.parametrize(("lane", "chop_name"), _PULSE_CHOPS)
def test_pulse_chops_skip_slot_queue_marker(lane: str, chop_name: str) -> None:
    """A slot-queue-style marker (no dependency fields) neither pulses nor fires."""
    from sase.axe.run_agent_wait_markers import write_waiting_marker  # noqa: PLC0415

    chop, t0, artifacts, _ = _pulse_baseline(lane, chop_name)

    queued_dir = _real_run_dir(artifacts, "20260101120700")
    write_waiting_marker(
        str(queued_dir),
        {
            "patch_name": "queued",
            "cl_name": "queued",
            "timestamp": "20260101120700",
            "queue_capacity": 0,
            "queue_capacity_explicit": True,
            "slot_requested_at": "2026-01-01T12:07:00+00:00",
        },
    )

    assert not (artifacts / ".ace_refresh_pulse").exists()
    skipped = tick(lane, chop, now=t0 + timedelta(seconds=10))
    assert skipped.outcome == "skip", skipped.reason


@pytest.mark.parametrize(("lane", "chop_name"), _PULSE_CHOPS)
def test_pulse_chops_skip_finalizer_status_writes(lane: str, chop_name: str) -> None:
    """Status-only finalizer writes nudge the agent's own pulse, never the project's."""
    from sase.finalizers.status_summary import (  # noqa: PLC0415
        FinalizerStatusTracker,
    )

    chop, t0, artifacts, run_dir = _pulse_baseline(lane, chop_name)
    (run_dir / "agent_meta.json").write_text("{}", encoding="utf-8")

    tracker = FinalizerStatusTracker(str(run_dir))
    tracker.seal_planned(plan_digest="digest", instance_ids=["commit"])
    tracker.mark_declaring(run_id="run-1", plan_digest="digest")
    tracker.note_instance_started("commit", attempt=1, max_attempts=2, op="stage")
    tracker.note_op("commit", "commit", step="writing")
    tracker.note_step("commit", "pushing")
    tracker.note_instance_finished("commit", status="success")
    tracker.mark_settled(status="success")

    assert (run_dir / ".ace_refresh_pulse").exists()
    assert not (artifacts / ".ace_refresh_pulse").exists()
    skipped = tick(lane, chop, now=t0 + timedelta(seconds=10))
    assert skipped.outcome == "skip", skipped.reason


@pytest.mark.parametrize(("lane", "chop_name"), _PULSE_CHOPS)
def test_pulse_chops_skip_lock_files_and_new_day_dir(lane: str, chop_name: str) -> None:
    """Leaked scheduler lock files and new (empty) day shards do not fire."""
    chop, t0, artifacts, _ = _pulse_baseline(lane, chop_name)

    ace_run = artifacts / "ace-run"
    (ace_run / "..gate-shell-abc123.lock").write_text("locked", encoding="utf-8")
    (ace_run / "..monitor-start-xyz.lock").write_text("locked", encoding="utf-8")
    (ace_run / "202601" / "02").mkdir(parents=True)

    skipped = tick(lane, chop, now=t0 + timedelta(seconds=10))
    assert skipped.outcome == "skip", skipped.reason


def test_post_sync_pulse_fires_only_for_refreshed_beads_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only a refreshed beads-role sync touches the project completion pulse."""
    import sase.scripts.sase_chop_sidecar_auto_sync as sidecar_sync_chop  # noqa: PLC0415
    from sase.sdd._store_types import BEADS_SIDECAR_ROLE  # noqa: PLC0415
    from tests._axe_chop_sidecar_auto_sync_support import (  # noqa: PLC0415
        configure_sidecar_sync,
        make_project,
        make_runtime,
    )

    record = make_project(tmp_path, name="proj")
    configure_sidecar_sync(
        monkeypatch,
        tmp_path,
        records=[record],
        roles_by_project={"proj": (BEADS_SIDECAR_ROLE,)},
        hinted_by_project={"proj": (BEADS_SIDECAR_ROLE,)},
    )

    touched: list[str] = []
    monkeypatch.setattr(
        "sase.turns.settlement.touch_turn_refresh_pulse",
        lambda project: touched.append(project),
    )

    def refreshed_beads(*_a: object, **_k: object) -> MagicMock:
        return MagicMock(status="refreshed", skipped=False, clone_dir=None)

    monkeypatch.setattr(sidecar_sync_chop, "sync_primary_sidecar_role", refreshed_beads)
    monkeypatch.setattr(
        sidecar_sync_chop, "_publish_pending_goals_outboxes", lambda *a, **k: 0
    )
    sidecar_sync_chop._run(make_runtime(tmp_path))
    assert touched == ["proj"]

    touched.clear()

    def up_to_date_beads(*_a: object, **_k: object) -> MagicMock:
        return MagicMock(status="up_to_date", skipped=False, clone_dir=None)

    monkeypatch.setattr(
        sidecar_sync_chop, "sync_primary_sidecar_role", up_to_date_beads
    )
    sidecar_sync_chop._run(make_runtime(tmp_path))
    assert touched == []
