"""``sase role request`` through the real execution loop and the pipe adopter."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.fakey.harness import (
    FakeyRetryHarness,
    _wait_for_condition,
    successful_attempt,
)

from sase.agent.role_request import STAGED, request_role
from sase.axe import runner_signals
from sase.core.agent_artifact_paths import iter_agent_artifact_dirs
from sase.core.process_identity import process_identity_token
from sase.core.runner_slots import collect_runner_slot_records, runner_capacity_snapshot

LIMIT = 5
OTHER = "20260710110000"
WHY = "Run cargo test to confirm the claim race"


def _write(path: Path, meta: dict[str, Any]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _read(path: Path) -> dict[str, Any]:
    return json.loads((path / "agent_meta.json").read_text(encoding="utf-8"))


def _occupied() -> dict[str, float]:
    snapshot = runner_capacity_snapshot(
        collect_runner_slot_records(), lambda _record: True, effective_limit=LIMIT
    )
    return {
        claim["lineage_key"]: claim["occupied_capacity"]
        for claim in snapshot["claims"]
        if claim["occupied_capacity"]
    }


def test_a_request_without_room_becomes_the_next_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = FakeyRetryHarness(tmp_path, monkeypatch, expose_to_agent_loader=True)
    monkeypatch.setenv("SASE_AGENT", "1")
    # A start time from before this host booted would read as a dead process.
    running = {"run_started_at": datetime.now(UTC).isoformat(), "queue_weight": 1.0}
    _write(
        harness.artifacts,
        {
            "name": harness.agent_name,
            "pid": os.getpid(),
            "process_identity": process_identity_token(os.getpid()),
            "model": "fakey-large",
            "llm_provider": "fakey",
            "workspace_dir": str(harness.workspace),
            "workspace_num": 1,
            "agent_role": "planner",
            "runner_claim_owner_key": harness.artifacts.name,
            **running,
        },
    )
    other = harness.artifacts.parent / OTHER
    _write(
        other,
        {
            "name": "other",
            "pid": os.getppid(),
            "runner_claim_owner_key": OTHER,
            **running,
            "queue_weight": 2.0,
        },
    )
    hang = harness.barrier("light")
    harness.use_scenario(
        monkeypatch,
        [
            {"succeed": {"reply": "no room, so I stop here"}, "steps": hang.steps()},
            successful_attempt("cargo test passed"),
        ],
    )

    def worker_dir() -> Path | None:
        paths = iter_agent_artifact_dirs(harness.project_name, newest_first=False)
        return next((path for path in paths if (path / "waiting.json").exists()), None)

    with (
        patch(
            "sase.core.runner_slots._queue_weight._role_config",
            return_value={"worker": {"weight": 4, "capacity": "0.75x"}},
        ),
        patch("sase.axe.role_grant.get_max_running_agents", return_value=LIMIT),
        patch(
            "sase.axe.run_agent_wait_slots.get_max_running_agents", return_value=LIMIT
        ),
        patch("sase.axe.run_agent_wait_slots._RUNNER_SLOT_POLL_INTERVAL", 0.1),
    ):
        handle = harness.run_in_background("Plan the claim fix.")
        try:
            hang.wait_until_started()
            assert request_role("worker", WHY).outcome == STAGED
            hang.open()
            _wait_for_condition(
                lambda: worker_dir() is not None,
                3 * LOAD_TOLERANT_TIMEOUT,
                "the queued worker turn",
            )
            worker = worker_dir()
            assert worker is not None
            # The first turn gave its unit back, so only the other agent holds any.
            assert _occupied() == {OTHER: 2.0}
            assert _read(worker)["queue_weight"] == 4.0
            (other / "done.json").write_text(
                json.dumps({"outcome": "completed"}), encoding="utf-8"
            )
            result = handle.finish(timeout=3 * LOAD_TOLERANT_TIMEOUT)
        finally:
            hang.open()
            runner_signals.reset_killed()

    assert result.success is True
    asked, ran = _read(harness.artifacts), _read(worker)
    assert ran["name"] == f"{harness.agent_name}--worker"
    assert ran["workspace_dir"] == str(harness.workspace)
    assert ran["model"] == "fakey-large"
    assert ran["pipe_reason"] == WHY
    # Both records are closed, and the session is back on its own weight.
    assert asked["role_grant"]["how"] == "handed_on"
    assert asked["role_grant"]["granted_at"] is None
    grant = ran["role_grant"]
    assert grant["how"] == "queued"
    assert (
        grant["requested_at"]
        == asked["role_grant"]["requested_at"]
        < grant["granted_at"]
        < grant["ended_at"]
    )
    assert asked["role_grant"]["ended_at"]
    assert (ran["queue_weight"], ran["agent_role"]) == (1.0, "planner")

    # Only the light turn was told how to ask, and only its provider saw that.
    first, second = [record["prompt"] for record in harness.invocation_records()]
    notice = "Host notice: you hold 1 capacity unit."
    assert first.rstrip().splitlines()[-1].startswith(notice)
    assert WHY in second and "You hold 4 units until this turn ends" in second
    assert notice not in second
    chat = Path(str(asked["chat_path"])).expanduser()
    if not chat.is_absolute():
        chat = harness.home / chat
    assert notice not in chat.read_text(encoding="utf-8")
