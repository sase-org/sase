"""Tests for ``sase axe batch list`` and ``sase axe batch cancel``.

Covers the batch-cli phase: list/JSON output over a fixture store (including
a stale coordinator flag), cancel by clan and by routine/job with persisted
cancellation asserted, and the ordinary-recovery history backfill carrying a
valid 14-digit artifacts timestamp plus a real artifacts dir.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import pytest

from sase.axe import batch_cli, chop_batch_store
from tests.axe._test_axe_chop_batch_recovery_shared import (
    manifest,
    record_spawn,
    recovery_isolated_home,  # noqa: F401 (registers the isolated_home fixture)
)

__all__ = [
    "test_batch_list_json_shows_pending_batches",
    "test_batch_list_json_flags_stale_coordinator",
    "test_batch_cancel_by_clan_persists_cancellation",
    "test_batch_cancel_by_routine_job_cancels_single_batch",
    "test_batch_cancel_refuses_ambiguous_routine_job",
    "test_backfill_descriptor_carries_artifacts_timestamp_and_dir",
]


def _make_batch(
    batch_id: str,
    clan: str | None = "clan-a",
    routine: str = "docs",
    job: str = "refresh",
) -> dict[str, Any]:
    batch = manifest(batch_id, clan)
    batch["run"] = {"routine": routine, "job": job, "run_id": batch_id}
    return chop_batch_store.create_chop_batch(routine, job, batch)


def _list_args(**overrides: Any) -> argparse.Namespace:
    values: dict[str, Any] = {"routine": None, "job": None, "json": False}
    values.update(overrides)
    return argparse.Namespace(**values)


def _cancel_args(**overrides: Any) -> argparse.Namespace:
    values: dict[str, Any] = {
        "clan": None,
        "routine": None,
        "job": None,
        "batch_id": None,
        "reason": "test cancel",
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_batch_list_json_shows_pending_batches(
    isolated_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _make_batch("run-1", "clan-a")
    _make_batch("run-2", "clan-b")

    with pytest.raises(SystemExit) as exc:
        batch_cli.handle_axe_batch_list(_list_args(json=True))
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "list"
    assert {item["batch_id"] for item in payload["batches"]} == {"run-1", "run-2"}
    first = next(item for item in payload["batches"] if item["batch_id"] == "run-1")
    assert first["routine"] == "docs"
    assert first["job"] == "refresh"
    assert first["clan"] == "clan-a"
    assert first["launched"] == 0
    assert first["remaining"] == 3
    assert first["coordinator_pid"] is None
    assert first["coordinator_alive"] is False
    assert first["coordinator_stale"] is False


def test_batch_list_json_flags_stale_coordinator(
    isolated_home: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch = manifest("run-stale", "clan-a")
    batch["typed_bundle"] = {
        "bundle_id": "axe-chop-run-stale",
        "bundle_digest": "digest-stale",
    }
    batch["run"] = {"routine": "docs", "job": "refresh", "run_id": "run-stale"}
    chop_batch_store.create_chop_batch("docs", "refresh", batch)

    import sase.agent.launch_admission as admission
    import sase.agent.launch_admission_store as admission_store

    monkeypatch.setattr(admission_store, "live_coordinator_pid", lambda *a, **k: 4242)
    monkeypatch.setattr(admission, "coordinator_code_stale", lambda *a, **k: True)

    with pytest.raises(SystemExit) as exc:
        batch_cli.handle_axe_batch_list(_list_args(json=True))
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    row = next(item for item in payload["batches"] if item["batch_id"] == "run-stale")
    assert row["typed_bundle_id"] == "axe-chop-run-stale"
    assert row["coordinator_pid"] == 4242
    assert row["coordinator_alive"] is True
    assert row["coordinator_stale"] is True


def test_batch_cancel_by_clan_persists_cancellation(
    isolated_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _make_batch("run-1", "clan-a")

    with pytest.raises(SystemExit) as exc:
        batch_cli.handle_axe_batch_cancel(_cancel_args(clan="clan-a"))
    assert exc.value.code == 0
    assert "Cancelled batch docs/refresh/run-1" in capsys.readouterr().out
    stored = chop_batch_store.load_chop_batch("docs", "refresh", "run-1")
    assert stored["status"] == "cancelled"


def test_batch_cancel_by_routine_job_cancels_single_batch(
    isolated_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _make_batch("run-1", "clan-a")

    with pytest.raises(SystemExit) as exc:
        batch_cli.handle_axe_batch_cancel(_cancel_args(routine="docs", job="refresh"))
    assert exc.value.code == 0
    assert "Cancelled batch docs/refresh/run-1" in capsys.readouterr().out
    stored = chop_batch_store.load_chop_batch("docs", "refresh", "run-1")
    assert stored["status"] == "cancelled"


def test_batch_cancel_refuses_ambiguous_routine_job(
    isolated_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _make_batch("run-1", "clan-a")
    _make_batch("run-2", "clan-b")

    with pytest.raises(SystemExit) as exc:
        batch_cli.handle_axe_batch_cancel(_cancel_args(routine="docs", job="refresh"))
    assert exc.value.code == 2
    assert "matches 2 pending batches" in capsys.readouterr().err
    assert chop_batch_store.load_chop_batch("docs", "refresh", "run-1")["status"] != (
        "cancelled"
    )


def test_backfill_descriptor_carries_artifacts_timestamp_and_dir(
    isolated_home: Path,
) -> None:
    from sase.axe._chop_batch_recovery_resume_ordinary_history import (
        backfill_launched_history_descriptors,
    )

    batch = manifest("run-1", "clan-a")
    batch["members"][0]["status"] = "launched"
    batch["run"] = {"routine": "docs", "job": "refresh", "run_id": "run-1"}
    chop_batch_store.create_chop_batch("docs", "refresh", batch)
    record_spawn(
        routine="docs",
        job="refresh",
        run_id="run-1",
        index=0,
        proposal_id="proposal-0",
    )

    descriptors = backfill_launched_history_descriptors("docs", "refresh", "run-1", [0])

    assert len(descriptors) == 1
    descriptor = descriptors[0]
    assert re.fullmatch(r"\d{14}", descriptor["artifacts_timestamp"]) is not None
    assert descriptor["artifacts_timestamp"] == "20261118120000"
    assert descriptor["artifacts_dir"] != ""
    assert "20261118120000" in descriptor["artifacts_dir"]
