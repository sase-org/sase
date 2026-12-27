"""The runner records its launch scratch key so user kills can find its tree."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.axe import _run_agent_runner_bootstrap_meta, run_agent_markers
from sase.env_contracts import (
    SASE_LAUNCH_SCRATCH_KEY_ENV,
    SASE_LAUNCH_SUBMITTED_AT_ENV,
)
from sase.agent.auto_restart.provenance import PROVENANCE_ENV


def _bootstrap_meta(tmp_path: Path) -> dict[str, Any]:
    with patch.object(_run_agent_runner_bootstrap_meta, "write_agent_meta") as write:
        _run_agent_runner_bootstrap_meta.write_bootstrap_agent_meta(
            str(tmp_path), output_path="out.log", refreshed=False
        )
    return write.call_args.args[1]


def test_bootstrap_meta_records_the_launch_scratch_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SASE_LAUNCH_SCRATCH_KEY_ENV, "agent-ws3-20260924")

    meta = _bootstrap_meta(tmp_path)

    assert meta["launch_scratch_key"] == "agent-ws3-20260924"
    assert meta["pid"] == os.getpid()
    assert meta["runner_capabilities"] == ["hijack"]


def test_bootstrap_meta_stamps_hijack_runner_capability(tmp_path: Path) -> None:
    meta = _bootstrap_meta(tmp_path)
    assert meta["runner_capabilities"] == ["hijack"]


def test_bootstrap_refresh_adds_hijack_capability_to_existing_meta(
    tmp_path: Path,
) -> None:
    metadata_path = tmp_path / "agent_meta.json"
    metadata_path.write_text(json.dumps({"pid": 1}), encoding="utf-8")
    with patch.object(_run_agent_runner_bootstrap_meta, "write_agent_meta") as write:
        _run_agent_runner_bootstrap_meta.write_bootstrap_agent_meta(
            str(tmp_path), output_path="out.log", refreshed=True
        )
    assert write.call_args.args[1]["runner_capabilities"] == ["hijack"]


def test_bootstrap_meta_omits_the_key_when_the_launch_set_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SASE_LAUNCH_SCRATCH_KEY_ENV, raising=False)

    assert "launch_scratch_key" not in _bootstrap_meta(tmp_path)


def test_bootstrap_meta_persists_submission_stamp_and_refresh_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    submitted_at = "2026-01-01T12:00:00.900000Z"
    monkeypatch.setenv(SASE_LAUNCH_SUBMITTED_AT_ENV, submitted_at)
    initial = _bootstrap_meta(tmp_path)
    assert initial["launch_submitted_at"] == submitted_at

    monkeypatch.delenv(SASE_LAUNCH_SUBMITTED_AT_ENV)
    metadata_path = tmp_path / "agent_meta.json"
    metadata_path.write_text(json.dumps(initial), encoding="utf-8")
    with patch.object(_run_agent_runner_bootstrap_meta, "write_agent_meta") as write:
        _run_agent_runner_bootstrap_meta.write_bootstrap_agent_meta(
            str(tmp_path), output_path="out.log", refreshed=True
        )

    assert write.call_args.args[1]["launch_submitted_at"] == submitted_at


def test_bootstrap_consumes_auto_restart_provenance_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provenance = {
        "of_artifacts_dir": "/tmp/failed",
        "ledger_key": "sase__lineage",
        "episode_id": "sase@9fd8a08",
    }
    monkeypatch.setenv(PROVENANCE_ENV, json.dumps(provenance))

    meta = _bootstrap_meta(tmp_path)

    assert meta["auto_restart"] == provenance
    assert PROVENANCE_ENV not in os.environ


def _marker_meta(pid: int, tmp_path: Path) -> dict[str, Any]:
    meta: dict[str, Any] = {"pid": pid}
    with patch.object(run_agent_markers, "write_agent_meta_atomic"):
        run_agent_markers.write_agent_meta(str(tmp_path), meta)
    return meta


def test_marker_write_records_the_key_only_for_the_writing_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SASE_LAUNCH_SCRATCH_KEY_ENV, "runner-key")

    assert _marker_meta(os.getpid(), tmp_path)["launch_scratch_key"] == "runner-key"
    # A TUI or CLI rewriting another agent's meta must never stamp its own key.
    assert "launch_scratch_key" not in _marker_meta(os.getpid() + 1, tmp_path)


def test_marker_write_keeps_an_already_recorded_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SASE_LAUNCH_SCRATCH_KEY_ENV, "new-key")
    meta: dict[str, Any] = {"pid": os.getpid(), "launch_scratch_key": "old-key"}

    with patch.object(run_agent_markers, "write_agent_meta_atomic"):
        run_agent_markers.write_agent_meta(str(tmp_path), meta)

    assert meta["launch_scratch_key"] == "old-key"
