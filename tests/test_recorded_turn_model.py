"""Notifications name the model and effort the run recorded."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.axe.recorded_turn_model import read_recorded_turn_model
from sase.axe.run_agent_runner_finalize import send_completion_notification

pytest_plugins = ("tests._run_agent_runner_notification_fixtures",)

_ASTRA = {
    "model": "gpt-6.3-astra",
    "llm_provider": "codex",
    "reasoning_effort": "xhigh",
}


def _write_meta(artifacts_dir: Path, payload: object) -> str:
    artifacts_dir.mkdir(exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload)
    (artifacts_dir / "agent_meta.json").write_text(text, encoding="utf-8")
    return str(artifacts_dir)


def _model_fields(action_data: dict[str, str]) -> dict[str, str]:
    return {key: action_data[key] for key in _ASTRA if key in action_data}


def _send(base_kwargs: dict[str, Any]) -> dict[str, Any]:
    with patch("sase.notifications.senders.notify_workflow_complete") as notify:
        send_completion_notification(**base_kwargs)
    return notify.call_args.kwargs


def test_missing_provider_is_filled_only_for_the_same_model(tmp_path: Path) -> None:
    artifacts_dir = _write_meta(
        tmp_path / "run", {"model": "opus", "reasoning_effort": "high"}
    )

    same = read_recorded_turn_model(
        artifacts_dir, fallback_model="opus", fallback_llm_provider="claude"
    )
    other = read_recorded_turn_model(
        artifacts_dir, fallback_model="gpt-6.3-astra", fallback_llm_provider="codex"
    )

    assert same.action_data() == {
        "model": "opus",
        "llm_provider": "claude",
        "reasoning_effort": "high",
    }
    assert other.action_data() == {"model": "opus", "reasoning_effort": "high"}


def test_unsupported_effort_is_left_out(tmp_path: Path) -> None:
    artifacts_dir = _write_meta(
        tmp_path / "run",
        {
            "model": "gemini-4-neon-xhigh",
            "llm_provider": "agy",
            "reasoning_effort": "xhigh",
        },
    )

    assert read_recorded_turn_model(artifacts_dir).reasoning_effort is None


@pytest.mark.parametrize(
    "payload",
    [None, "{not json", {"reasoning_effort": "high"}, {"model": 3}],
    ids=["missing", "malformed", "no-model", "bad-model"],
)
def test_unusable_record_keeps_the_callers_model_without_effort(
    base_kwargs: dict[str, Any], payload: object
) -> None:
    if payload is not None:
        _write_meta(Path(base_kwargs["current_artifacts_dir"]), payload)

    sent = _send(base_kwargs)

    assert sent["notes"][0] == "CLAUDE(opus) completed: nightly_docs"
    assert _model_fields(sent["action_data"]) == {
        "model": "opus",
        "llm_provider": "claude",
    }


@pytest.mark.parametrize("with_report", [True, False])
@pytest.mark.parametrize("success", [True, False])
def test_recorded_model_beats_a_stale_runner_model(
    base_kwargs: dict[str, Any], tmp_path: Path, success: bool, with_report: bool
) -> None:
    # A retry that fell back to another model leaves the runner's copy behind.
    _write_meta(
        Path(base_kwargs["current_artifacts_dir"]), {**_ASTRA, "retry_attempt": 1}
    )
    report = tmp_path / "error.md"
    report.write_text("boom\n", encoding="utf-8")
    base_kwargs["success"] = success
    base_kwargs["error_report_path"] = str(report) if with_report else None

    sent = _send(base_kwargs)

    verb = "completed" if success else "failed"
    assert sent["notes"][0] == f"CODEX(gpt-6.3-astra) {verb}: nightly_docs"
    assert sent["action"] == (
        "ViewErrorReport" if with_report and not success else "JumpToAgent"
    )
    assert _model_fields(sent["action_data"]) == _ASTRA
    assert sent["action_data"].get("outcome") == (None if success else "failed")


def test_resurfaced_failure_names_the_recorded_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.auto_restart import _notifications
    from sase.notifications.store import load_notifications

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifacts_dir = _write_meta(tmp_path / "20260827120000", _ASTRA)

    _notifications.resurface_failure(
        agent_name="worker", reason_text="gave up", artifacts_dir=artifacts_dir
    )

    [row] = load_notifications()
    assert row.action == "ViewErrorReport"
    assert row.action_data == _ASTRA
    assert row.notes == [
        "worker failed and was not restarted automatically.",
        "gave up",
    ]
    assert row.dedup_key == "agent-auto-restart-resurfaced:worker:20260827120000"
