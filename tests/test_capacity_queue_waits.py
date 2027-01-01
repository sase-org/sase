"""Tests for counting the agents that queued for capacity."""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import sase.telemetry._config as telemetry_config
from sase.agent.start_refusal import StartRefusedError
from sase.axe.capacity_queue_waits import (
    QueueWaits,
    RecoveryStoppedError,
    forget_queue_wait,
    record_queue_wait,
)
from sase.axe.run_agent_markers import record_run_started_at
from sase.axe.run_agent_successor_admission import admit_inprocess_successor
from sase.core.paths import sase_home, sase_projects_dir
from sase.telemetry._config import _TelemetryConfig
from tests._axe_run_agent_runner_retry_helpers import (
    ADMISSION,
    LAUNCH,
    base_patches,
    exec_result,
    run_main,
)
from tests._capacity_days_helpers import IndexRow, index_runs, save_start

_ALWAYS = (0.0, 4e9)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> QueueWaits:
    """Return the index that runners write to, with telemetry on."""
    monkeypatch.setattr(
        telemetry_config,
        "_cached_config",
        _TelemetryConfig(store_path=tmp_path / "metrics.sqlite"),
    )
    sase_home().mkdir(parents=True, exist_ok=True)
    return QueueWaits()


def _meta(artifacts_dir: str | Path) -> dict[str, Any]:
    return json.loads((Path(artifacts_dir) / "agent_meta.json").read_text("utf-8"))


def _start_after(path: Path, *, wall: float, monotonic: float) -> None:
    """Admit a run whose two clocks moved by these amounts while it queued."""
    with patch("sase.axe.run_agent_markers.time.monotonic", return_value=monotonic):
        record_run_started_at(
            str(path),
            {},
            slot_wait_started_at=time.time() - wall,
            slot_wait_started_monotonic=0.0,
        )


# --- what counts as queued ---


@pytest.mark.parametrize(
    ("waited", "queued"), [(59.0, 0), (59.9999, 0), (60.0, 1), (7200.25, 1)]
)
def test_only_a_wait_of_at_least_a_minute_counts(
    waits: QueueWaits, tmp_path: Path, waited: float, queued: int
) -> None:
    _start_after(tmp_path, wall=waited, monotonic=waited)
    record_queue_wait(str(tmp_path))
    assert waits.totals(*_ALWAYS) == (queued, waited if queued else 0)


@pytest.mark.parametrize(("wall", "monotonic"), [(3600.0, 5.0), (-3600.0, 90.0)])
def test_setting_the_clock_does_not_change_a_wait(
    waits: QueueWaits, tmp_path: Path, wall: float, monotonic: float
) -> None:
    _start_after(tmp_path, wall=wall, monotonic=monotonic)
    record_queue_wait(str(tmp_path))
    assert _meta(tmp_path)["runner_slot_wait_s"] == monotonic
    assert waits.totals(*_ALWAYS)[0] == (monotonic >= 60)


def test_a_wait_counts_at_its_start_and_only_once(
    waits: QueueWaits, tmp_path: Path
) -> None:
    run = save_start(tmp_path, "20261230235900", 1_000.0, 500.0)
    record_queue_wait(run)
    record_queue_wait(run)
    with index_runs([run]):
        waits.recover(0.0, now=2_000.0)
    assert waits.totals(1_000.0, 1_001.0) == (1, 500.0)
    assert waits.totals(500.0, 1_000.0) == (0, 0.0)
    # The run keeps its entry when its directory moves.
    moved = tmp_path / "elsewhere" / "20261230235900"
    shutil.move(run, moved)
    record_queue_wait(str(moved))
    assert waits.totals(*_ALWAYS) == (1, 500.0)


def test_the_index_is_private(waits: QueueWaits, tmp_path: Path) -> None:
    record_queue_wait(save_start(tmp_path, "a", 1_000.0, 500.0))
    index = sase_home() / "capacity_queue_waits.sqlite"
    assert stat.S_IMODE(index.stat().st_mode) == 0o600


def test_a_broken_index_never_stops_a_launch(waits: QueueWaits, tmp_path: Path) -> None:
    run = save_start(tmp_path, "a", 1_000.0, 500.0)
    (sase_home() / "capacity_queue_waits.sqlite").write_bytes(b"damaged" * 200)
    record_queue_wait(run)
    forget_queue_wait(run)


def test_disabled_telemetry_writes_no_index(
    waits: QueueWaits, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        telemetry_config, "_cached_config", _TelemetryConfig(enabled=False)
    )
    record_queue_wait(save_start(tmp_path, "a", 1_000.0, 500.0))
    assert not (sase_home() / "capacity_queue_waits.sqlite").exists()


# --- recovery ---


def test_a_recovery_finds_the_runs_that_the_index_missed(
    waits: QueueWaits, tmp_path: Path
) -> None:
    # It died just after its start was saved, two days after it was launched.
    crashed = save_start(tmp_path, "20261228090000", 5_000.0, 172_800.0)
    ended = save_start(tmp_path, "b", 5_100.0, 100.0)
    rows: list[str | IndexRow] = [
        crashed,
        (ended, 6_000.0, None, None),
        (save_start(tmp_path, "early", 1_000.0, 100.0), 4_999.0, None, None),
        save_start(tmp_path, "untouched", 1_000.0, 100.0),
        (save_start(tmp_path, "imported", 5_000.0, 100.0), None, "athena", None),
        str(tmp_path / "removed"),
    ]
    with index_runs(rows):
        waits.recover(5_000.0, now=9_000.0)
    assert waits.totals(*_ALWAYS) == (2, 172_900.0)
    assert waits.recovered() == (5_000.0, 9_000.0)


def test_a_recovery_reads_the_real_artifact_index(waits: QueueWaits) -> None:
    run = sase_projects_dir() / "proj" / "artifacts" / "ace-run" / "20261230140000"
    run.mkdir(parents=True)
    _start_after(run, wall=75.0, monotonic=75.0)  # Indexes the run as a runner does.
    assert waits.totals(*_ALWAYS) == (0, 0.0)
    waits.recover(time.time() - 60, now=time.time())
    assert waits.totals(*_ALWAYS) == (1, 75.0)


def test_a_cleaned_up_run_stays_counted_until_it_is_too_old(
    waits: QueueWaits, tmp_path: Path
) -> None:
    run = save_start(tmp_path, "a", 5_000.0, 100.0)
    record_queue_wait(run)
    shutil.rmtree(run)
    with index_runs([]):
        waits.recover(0.0, now=9_000.0)
    assert waits.totals(*_ALWAYS) == (1, 100.0)
    waits.forget_before(5_001.0)
    assert waits.totals(*_ALWAYS) == (0, 0.0)


def test_recovered_spans_join_only_when_they_touch(waits: QueueWaits) -> None:
    with index_runs([]):
        waits.recover(1_000.0, now=2_000.0)
        waits.recover(1_900.0, now=3_000.0)
        assert waits.recovered() == (1_000.0, 3_000.0)
        waits.recover(4_000.0, now=5_000.0)
        assert waits.recovered() == (4_000.0, 5_000.0)


def test_a_failed_recovery_claims_nothing(waits: QueueWaits, tmp_path: Path) -> None:
    run = save_start(tmp_path, "a", 5_000.0, 100.0)
    with index_runs([run]):
        with pytest.raises(RecoveryStoppedError):
            waits.recover(0.0, now=9_000.0, should_stop=lambda: True)
        with (
            patch.object(Path, "read_text", side_effect=PermissionError("denied")),
            pytest.raises(PermissionError),
        ):
            waits.recover(0.0, now=9_000.0)
    assert waits.recovered() is None


def test_a_refused_start_is_forgotten_for_good(
    waits: QueueWaits, tmp_path: Path
) -> None:
    run = save_start(tmp_path, "a", 5_000.0, 100.0)
    record_queue_wait(run)
    forget_queue_wait(run)
    assert waits.totals(*_ALWAYS) == (0, 0.0)
    with index_runs([run]):
        waits.recover(0.0, now=9_000.0)
    assert waits.totals(*_ALWAYS) == (0, 0.0)


# --- both ways to start ---


def _run_first_turn(
    tmp_path: Path, *, waited: float, canceled: bool = False
) -> MagicMock:
    artifacts = str(tmp_path / "20261230120000")
    patches = base_patches(artifacts)

    def queue(*_args: Any, claim: Callable[[], str], **_kwargs: Any) -> str:
        later = time.monotonic() + waited
        with patch("sase.axe.run_agent_markers.time.monotonic", return_value=later):
            return claim()

    loop = MagicMock(return_value=exec_result(artifacts))
    patches[f"{ADMISSION}.wait_for_runner_slot"] = queue
    patches[f"{LAUNCH}.run_execution_loop"] = loop
    if canceled:
        refused = MagicMock(reason="its bead was canceled")
        patches["sase.axe.run_agent_runner_canceled.canceled_start"] = MagicMock(
            side_effect=[None, refused]
        )
    run_main(patches, tmp_path)
    return loop


def test_a_first_turn_that_queued_is_counted(waits: QueueWaits, tmp_path: Path) -> None:
    _run_first_turn(tmp_path, waited=90.0).assert_called_once()
    queued, waited = waits.totals(*_ALWAYS)
    assert queued == 1
    assert waited == pytest.approx(90.0, abs=5.0)


def test_a_first_turn_canceled_in_the_queue_is_not(
    waits: QueueWaits, tmp_path: Path
) -> None:
    _run_first_turn(tmp_path, waited=90.0, canceled=True).assert_not_called()
    run = tmp_path / "20261230120000"
    assert _meta(run)["runner_slot_wait_s"] >= 90
    with index_runs([str(run)]):
        waits.recover(0.0, now=9_000.0)
    assert waits.totals(*_ALWAYS) == (0, 0.0)


@pytest.mark.parametrize("canceled", [False, True])
def test_a_later_turn_counts_its_own_wait(
    waits: QueueWaits, tmp_path: Path, canceled: bool
) -> None:
    run = tmp_path / "20261230130000"
    run.mkdir()
    (run / "agent_meta.json").write_text(
        json.dumps({"runner_claim_owner_key": run.name, "pid": os.getpid()}),
        encoding="utf-8",
    )
    ctx = MagicMock(artifacts_dir=str(tmp_path / "first"), agent_meta={})
    state = MagicMock(current_artifacts_dir=str(run), current_prompt="Implement")

    def queue(*_args: Any, claim: Callable[[], str], **_kwargs: Any) -> str:
        later = time.monotonic() + 90
        with patch("sase.axe.run_agent_markers.time.monotonic", return_value=later):
            return claim()

    module = "sase.axe.run_agent_successor_admission"
    with (
        patch(f"{module}.wait_for_runner_slot", queue),
        patch(f"{module}._release_own_turns", return_value=()),
        patch(
            f"{module}.refuse_canceled_start",
            side_effect=StartRefusedError("canceled") if canceled else None,
        ),
    ):
        if canceled:
            with pytest.raises(StartRefusedError):
                admit_inprocess_successor(ctx, state)
        else:
            admit_inprocess_successor(ctx, state)
            admit_inprocess_successor(ctx, state)  # Shares its claim now.
    assert waits.totals(*_ALWAYS)[0] == (0 if canceled else 1)
