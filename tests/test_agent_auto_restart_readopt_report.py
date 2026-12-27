"""What the sweep, report, notices, and CLI say about resumed handoffs."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent.auto_restart import ledger as ledger_mod
from sase.agent.auto_restart import sweep as sweep_mod
from sase.agent.auto_restart._notifications import _episode_notes
from sase.agent.auto_restart._notify_report import build_episode_report
from sase.agent.auto_restart.healer import HealerTarget
from sase.agent.auto_restart.replacement_outcome import replacement_end
from tests._agent_auto_restart_healer_helpers import (
    healer_quiet_notifications as healer_quiet_notifications,
    healer_tmp_home as healer_tmp_home,
)
from tests._held_handoff_helpers import (
    AGENT_NAME,
    STAGED_ID,
    held_origin,
    read_json,
    write_json,
)

EPISODE = "sase@6e73fa5"


@pytest.mark.parametrize(
    ("done", "ok", "note"),
    [
        ({"outcome": "completed"}, True, "replacement completed"),
        ({"outcome": "epic_approved"}, True, "replacement epic_approved"),
        ({"outcome": "failed"}, False, "replacement failed"),
        (
            {
                "outcome": "monitored",
                "monitor_state": "completed",
                "monitor_exit_code": 0,
            },
            True,
            "monitor completed",
        ),
        (
            {"outcome": "monitored", "monitor_state": "failed", "monitor_exit_code": 7},
            False,
            "monitor failed (exit 7)",
        ),
        ({"outcome": "monitored", "monitor_state": "lost"}, False, "monitor lost"),
        (
            {"outcome": "monitored", "monitor_state": "timeout"},
            False,
            "monitor timeout",
        ),
        (
            {
                "outcome": "monitored",
                "monitor_state": "completed",
                "monitor_followup_error": "workspace  is gone",
            },
            False,
            "monitor completed; follow-up did not start: workspace is gone",
        ),
        ({"outcome": "gated", "gate_state": "answered"}, True, "gate answered"),
        ({"outcome": "gated", "gate_state": "timeout"}, False, "gate timeout"),
        (
            {
                "outcome": "gated",
                "gate_state": "answered",
                "gate_followup_error": "no provider",
            },
            False,
            "gate answered; follow-up did not start: no provider",
        ),
    ],
)
def test_a_monitor_or_gate_ends_by_its_own_state(
    done: dict[str, Any], ok: bool, note: str
) -> None:
    end = replacement_end(done)
    assert end is not None
    assert (end.ok, end.note) == (ok, note)


def test_an_unfinished_replacement_has_no_end() -> None:
    assert replacement_end({}) is None
    assert replacement_end({"outcome": " "}) is None


def _launched(
    tmp_path: Path,
    name: str,
    *,
    readopt: bool,
    by_hand: bool = False,
    done: dict[str, Any] | None = None,
) -> ledger_mod.StoredLedgerRecord:
    """Store one launched record whose destination ended with *done*."""
    destination = tmp_path / "launched" / name
    write_json(destination / "agent_meta.json", {"name": name})
    if done is not None:
        write_json(destination / "done.json", done)
    stored = ledger_mod.claim_ledger_record(
        key=f"proj__{name}",
        lineage_root=name,
        agent_name=name,
        project="proj",
        failed_artifacts_dir=str(tmp_path / "failed" / name),
    )
    assert stored is not None
    extra: dict[str, Any] = {
        "python_verdict": {
            "signature": "ImportError: cannot import name 'x'",
            "phase_class": "plan_handoff" if readopt else "pre_provider",
        }
    }
    if readopt:
        extra[ledger_mod.ACTION_KEY] = ledger_mod.ACTION_READOPT
        extra[ledger_mod.STAGED_ID_KEY] = STAGED_ID
        extra[ledger_mod.ADOPTED_BY_HAND_KEY] = by_hand
    stored = ledger_mod.advance_ledger_record(stored, "begin_launch", extra=extra)
    record = dataclasses.replace(
        stored.record, launched_artifacts_dir=str(destination), episode_id=EPISODE
    )
    return ledger_mod.advance_ledger_record(
        ledger_mod.StoredLedgerRecord(record=record, extra=stored.extra), "launched"
    )


@pytest.mark.parametrize(
    ("done", "state", "now_cell"),
    [
        (
            {"outcome": "monitored", "monitor_state": "completed"},
            "settled_ok",
            "DONE",
        ),
        (
            {"outcome": "monitored", "monitor_state": "failed", "monitor_exit_code": 7},
            "settled_failed",
            "FAILED",
        ),
        ({"outcome": "gated", "gate_state": "answered"}, "settled_ok", "DONE"),
        ({"outcome": "completed"}, "settled_ok", "DONE"),
        (None, "launched", "RUNNING"),
    ],
)
def test_sweep_and_report_agree_on_the_destination(
    tmp_home: Path,
    tmp_path: Path,
    done: dict[str, Any] | None,
    state: str,
    now_cell: str,
) -> None:
    def now_cells() -> list[str]:
        report = build_episode_report(EPISODE)
        rows = next(b for b in report["blocks"] if b.get("kind") == "rows")
        return [row["cells"][5] for row in rows["rows"]]

    _launched(tmp_path, "worker--code", readopt=True, done=done)
    assert now_cells() == [now_cell], "before the sweep settles it"

    assert sweep_mod._settle_launched_records() == (done is not None)

    (stored,) = ledger_mod.iter_ledger_records()
    assert stored.record.state == state
    assert now_cells() == [now_cell], "after the sweep settled it"
    # Nothing is retried a second time, so the job has no work left.
    assert not sweep_mod._collect_job_work().deferred_keys


def test_a_mixed_episode_tells_handoffs_and_restarts_apart(
    tmp_home: Path, tmp_path: Path
) -> None:
    records = [
        _launched(tmp_path, "waiter", readopt=False),
        _launched(tmp_path, "coder", readopt=True),
        _launched(tmp_path, "by-hand", readopt=True, by_hand=True),
    ]

    notes = _episode_notes(EPISODE, records)
    assert "Restarted 1 agent and 1 handoff after sase update" in notes[0]
    text = "\n".join(notes)
    assert "waiter" in text and "relaunched under the same names" in text
    assert "coder" in text and "only its handoff started again" in text
    assert "by-hand" not in text

    report = build_episode_report(EPISODE, records)
    rows = next(b for b in report["blocks"] if b.get("kind") == "rows")["rows"]
    actions = {row["cells"][0]: row["cells"][4] for row in rows}
    assert actions == {
        "waiter": "relaunched",
        "coder": "handoff resumed",
        "by-hand": "handoff resumed by hand",
    }


def test_one_resumed_handoff_is_named_in_the_title(
    tmp_home: Path, tmp_path: Path
) -> None:
    notes = _episode_notes(EPISODE, [_launched(tmp_path, "coder", readopt=True)])
    assert "Restarted coder's handoff after sase update" in notes[0]
    assert "Nothing was lost" not in "\n".join(notes)


@pytest.mark.parametrize("reason", ["is disabled", "is paused"])
def test_an_idle_healer_names_the_readopt_command(
    tmp_home: Path,
    tmp_path: Path,
    quiet_notifications: dict[str, list],
    reason: str,
) -> None:
    origin = held_origin(tmp_path)
    work = sweep_mod._JobWork(targets=[HealerTarget(origin, "proj", AGENT_NAME)])

    assert sweep_mod._resurface_for_disabled(work, reason=reason) == 1

    (message,) = quiet_notifications["resurface"]
    assert f"sase agent readopt {AGENT_NAME}" in message["reason_text"]
    assert ",x" not in message["reason_text"]
    assert read_json(origin / "done.json")["recovery"]["state"] == "declined"


def test_an_idle_healer_keeps_quiet_about_a_canceled_bead(
    tmp_home: Path,
    tmp_path: Path,
    quiet_notifications: dict[str, list],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin = held_origin(tmp_path)
    monkeypatch.setattr(
        "sase.agent.bead_cancel.canceled_start",
        lambda _dir: SimpleNamespace(reason="its bead was canceled"),
    )
    work = sweep_mod._JobWork(targets=[HealerTarget(origin, "proj", AGENT_NAME)])

    assert sweep_mod._resurface_for_disabled(work, reason="is paused") == 0

    assert not any(quiet_notifications.values())
    assert read_json(origin / "done.json")["recovery"]["state"] == "declined"


def test_an_ordinary_failure_still_points_at_a_relaunch(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path)
    for leftover in origin.glob(".sase_handoff*"):
        leftover.unlink()
    work = sweep_mod._JobWork(targets=[HealerTarget(origin, "proj", AGENT_NAME)])

    assert sweep_mod._resurface_for_disabled(work, reason="is paused") == 1
    assert ",x" in quiet_notifications["resurface"][0]["reason_text"]


def test_scan_counts_readopt_verdicts(capsys: pytest.CaptureFixture[str]) -> None:
    from sase.agents import cli_auto_restart as cli
    from sase.core.agent_auto_restart_wire import RecoveryVerdictWire

    candidate = SimpleNamespace(
        name="coder", project="proj", died_at=None, artifacts_dir=None
    )
    rows = [
        cli._ScannedRow(candidate, None, RecoveryVerdictWire(1, mode=mode), None)  # type: ignore[arg-type]
        for mode in ("readopt", "relaunch", "readopt")
    ]

    cli._print_scan_table(rows, 3600.0, 50)

    assert "1 relaunch · 2 readopt · 0 defer" in " ".join(
        capsys.readouterr().out.split()
    )
