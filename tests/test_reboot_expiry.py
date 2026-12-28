"""A reboot hold needs a delivered warning and a new proof before release."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from rich.text import Text

from sase.ace.scheduler import _stale_running_hijack as sweep
from sase.ace.scheduler.stale_running_sweep import cleanup_stale_running_entries
from sase.agent.hijack import ledger
from sase.agents.cli_show import _append_hijack_section
from sase.core.time import format_local
from sase.notifications import store
from sase.reboot import expiry, pause
from sase.reboot.facts import read_claims, turn_of_process
from sase.reboot.pause import pause_turn
from sase.reboot.records import read_record, read_turn_records
from sase.workspace_provider import snapshot_readback
from tests._reboot_helpers import DAY, Agents, Machine, project_file_of
from tests.workspace_provider.test_rescue._helpers import init_repo, redirect_state


@dataclass
class Pause:
    clock: Machine
    project: str
    directory: Path
    workspace: Path
    hijack_id: str
    start: float

    @property
    def record(self) -> dict[str, Any]:
        record = ledger.load_record(self.hijack_id)
        assert record
        return record

    @property
    def done(self) -> dict[str, Any]:
        return read_record(self.directory / "done.json")

    def sweep(self, after: float, days: int = 1) -> int:
        self.clock.now = self.start + after
        with patch.object(sweep, "held_claim_ttl_days", return_value=days):
            return cleanup_stale_running_entries()


@pytest.fixture
def paused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pause:
    redirect_state(tmp_path, monkeypatch)
    # Rescue retention compares the simulated clock with real filesystem mtimes.
    machine = Machine(monkeypatch, now=int(time.time()))
    machine.restart("a")
    agents = Agents(machine, tmp_path)
    init_repo(agents.workspace)
    (agents.workspace / "work").write_text("original")
    directory = agents.working("worker", workspace_dir=str(agents.workspace))
    turn = turn_of_process([read_turn_records(directory)])
    (claim,) = read_claims(turn.project_file)
    machine.restart("b")
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    result = pause_turn(
        machine.store, "boot-b", replace(turn, claim=claim.to_line().strip())
    )
    assert result.hijack_id and result.work_saved, result
    # The current boot may have assigned the old process number again.
    monkeypatch.setattr(sweep, "is_process_running", lambda pid: True)
    return Pause(
        machine,
        turn.project_file,
        directory,
        agents.workspace,
        result.hijack_id,
        machine.now,
    )


@pytest.mark.parametrize(("days", "warn"), [(14, 13 * DAY), (1, DAY / 2)])
def test_warn_once_then_read_back_current_work(
    paused: Pause, days: int, warn: float
) -> None:
    before = paused.record
    assert paused.sweep(warn - 1, days) == 0
    assert not store.load_notifications()
    assert paused.sweep(warn, days) == 0
    (row,) = store.load_notifications()
    assert row.dedup_key == f"reboot-expiry:{paused.hijack_id}"
    message = "\n".join(row.notes)
    assert "sase reboot resume worker" in message
    assert format_local(paused.start + days * DAY) in message
    assert paused.record == before  # Warning does not change consent.
    assert store.mark_dismissed(row.id)
    assert paused.sweep(warn + 1, days) == 0
    assert not store.load_notifications()
    assert expiry.expiry_status(before, days)["warned_at"] == paused.start + warn

    (paused.workspace / "work").write_text("new edit")
    assert paused.sweep(days * DAY, days) == 1
    assert not read_claims(paused.project)
    expired = paused.record
    assert expired["state"] == paused.done["recovery"]["state"] == "expired"
    assert expired["save_result"]["state"] == "verified"
    assert expired["save_result"]["snapshots"] != before["save_result"]["snapshots"]
    assert (paused.workspace / "work").read_text() == "new edit"
    assert paused.sweep(days * DAY + 1, days) == 0
    assert len(store.load_notifications(include_dismissed=True)) == 1


def test_missed_window_and_failed_delivery_keep_the_workspace(paused: Pause) -> None:
    record = ledger.cas_advance_record(
        paused.record,
        {
            "event": "record_save",
            "save_result": {"state": "failed", "reason": "unreadable pack"},
        },
    )
    with patch.object(store, "append_notification", side_effect=OSError("inbox full")):
        assert paused.sweep(2 * DAY) == 0
    assert paused.record == record and read_claims(paused.project)[0].pinned
    status = expiry.expiry_status(record, 1)
    assert status["warning_error"] == "inbox full"
    assert status["warned_at"] is None
    body = Text()
    _append_hijack_section(
        body, SimpleNamespace(artifacts_dir=paused.directory), paused.done
    )
    assert "Expiry warning failed (inbox full)" in body.plain
    assert "Work not saved (unreadable pack)" in body.plain

    assert paused.sweep(2 * DAY + 1) == 0
    (row,) = store.load_notifications()
    assert "unreadable pack" in "\n".join(row.notes)
    assert "next cleanup" in "\n".join(row.notes)
    assert expiry.expiry_status(record, 1)["warning_error"] is None
    assert paused.sweep(2 * DAY + 1) == 0
    assert paused.sweep(2 * DAY + 2) == 1


def test_post_survives_a_crash_before_the_receipt(paused: Pause) -> None:
    with patch.object(expiry, "atomic_write_json", side_effect=OSError("full disk")):
        assert paused.sweep(DAY) == 0
    (row,) = store.load_notifications()
    assert store.mark_dismissed(row.id)
    assert paused.sweep(DAY + 1) == 0
    (same,) = store.load_notifications(include_dismissed=True)
    assert same.id == row.id and not same.plus_ones
    assert paused.sweep(DAY + 2) == 1


def test_corrupt_saved_pack_cannot_authorize_expiry(paused: Pause) -> None:
    assert paused.sweep(DAY / 2) == 0
    (snapshot,) = paused.record["save_result"]["snapshots"]
    pack = Path(snapshot["manifest"]).with_name(snapshot_readback.SNAPSHOT_PACK_NAME)
    pack.write_bytes(b"corrupt")
    assert paused.sweep(DAY) == 0
    record = paused.record
    assert record["state"] == "held"
    assert record["save_result"]["state"] == "failed"
    assert record["save_result"]["reason"]
    assert paused.done["recovery"]["state"] == "pending"
    assert read_claims(paused.project)[0].pinned


def test_failed_capture_is_retried_without_another_warning(paused: Pause) -> None:
    assert paused.sweep(DAY / 2) == 0
    (paused.workspace / "work").write_text("changed since the pause")
    with patch.object(
        snapshot_readback, "refresh_repo_snapshot", side_effect=OSError("disk full")
    ):
        assert paused.sweep(DAY) == 0
    assert "disk full" in paused.record["save_result"]["reason"]
    assert read_claims(paused.project)[0].pinned
    assert paused.sweep(DAY + 1) == 1
    assert len(store.load_notifications()) == 1


def test_repeated_readback_errors_do_not_keep_invalidating_resume(
    paused: Pause,
) -> None:
    assert paused.sweep(DAY / 2) == 0
    with patch.object(pause, "verify_workspace_snapshots", side_effect=OSError("busy")):
        assert paused.sweep(DAY) == 0
        failed = paused.record
        assert failed["save_result"]["reason"] == "busy"
        assert paused.sweep(DAY + 1) == 0
        assert paused.record == failed
    assert paused.sweep(DAY + 2) == 1


@pytest.mark.parametrize("race", ["resume", "claim", "marker"])
def test_custody_changed_during_readback(paused: Pause, race: str) -> None:
    assert paused.sweep(DAY / 2) == 0
    original = paused.record
    verify = pause.verify_workspace_snapshots

    def concurrent_change(record: dict[str, Any]) -> Any:
        result = verify(record)
        assert result.work_saved
        if race == "resume":
            ledger.cas_advance_record(
                record, {"event": "begin_resolution", "action": "continue"}
            )
        elif race == "claim":
            project = Path(paused.project)
            project.write_text(
                project.read_text().replace(paused.directory.name, "270115_123456")
            )
        else:
            (paused.directory / "done.json").write_text('{"outcome":"completed"}')
        return result

    with patch.object(pause, "verify_workspace_snapshots", concurrent_change):
        assert paused.sweep(DAY) == 0
    assert read_claims(paused.project)[0].pinned
    if race == "resume":
        assert paused.record["state"] == "resolving"
    else:
        assert paused.record == original
    if race == "marker":
        assert paused.done == {"outcome": "completed"}


def test_disabled_expiry_neither_warns_nor_releases(paused: Pause) -> None:
    assert paused.sweep(60 * DAY, 0) == 0
    assert not store.load_notifications()
    assert paused.sweep(60 * DAY + 1) == 0
    assert paused.sweep(60 * DAY + 2, 0) == 0
    assert read_claims(paused.project)[0].pinned


def test_personal_hijack_uses_ordinary_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_state(tmp_path, monkeypatch)
    agents = Agents(Machine(monkeypatch), tmp_path)
    init_repo(agents.workspace)
    directory = agents.working("worker")
    project = str(project_file_of(directory))
    (claim,) = read_claims(project)
    record = ledger.create_record(
        ledger.new_requested_record(
            hijack_id="personal",
            agent_name="worker",
            artifacts_dir=str(directory),
            project_file=project,
            workspace_num=claim.workspace_num,
            workspace_dir=str(agents.workspace),
            pid=claim.pid,
            at="2000-01-01T00:00:00Z",
        )
    )
    for event in ("begin_stop", "confirmed_stop"):
        record = ledger.cas_advance_record(record, {"event": event})
    monkeypatch.setattr(sweep, "is_process_running", lambda pid: False)
    with patch.object(expiry, "sweep_reboot_hold") as reboot_sweep:
        assert cleanup_stale_running_entries() == 1
    reboot_sweep.assert_not_called()
    expired = ledger.load_record("personal")
    assert expired and expired["state"] == "expired"
    assert not store.load_notifications()
