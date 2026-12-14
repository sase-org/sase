"""Launch approval request typed-plan behavior."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.agent.launch_admission import dispatch_typed_launch_request
from sase.agent.launch_request import create_launch_approval_request
from sase.agent.launch_request_response import dispatch_approved_launch_request
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.launch_admission_runtime import dispatch_agent_unit
from sase.core.agent_launch_facade import plan_typed_launch_units
from sase.core.agent_launch_wire import agent_launch_wire_to_json_dict
from tests._launch_admission_helpers import agent_result as _agent_result


def test_create_request_attaches_typed_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sase.agent.launch_submission.capture_launch_submitted_at",
        lambda: "2026-10-16T12:00:00.900000Z",
    )
    result = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "%hold(pending)\nDo work",
            "reason": "cover typed plan",
        }
    )
    written = json.loads(result.request_path.read_text(encoding="utf-8"))["payload"]
    assert written["typed_plan"]["units"][0]["payload"]["kind"] == "agent"
    assert written["plan_digest"] == written["typed_plan"]["content_digest"]
    assert written["launch_submitted_at"] == "2026-10-16T12:00:00.900000Z"
    preview = result.preview_path.read_text(encoding="utf-8")
    assert "## Typed launch plan" in preview
    assert written["typed_plan"]["content_digest"][:12] in preview


def test_typed_plan_preview_renders_holds_section_for_a_held_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.chdir(tmp_path)
    result = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "%hold(pending, ttl=30m)\nDo work",
            "reason": "cover typed hold preview",
        }
    )
    written = json.loads(result.request_path.read_text(encoding="utf-8"))["payload"]
    assert written["typed_plan"]["units"][0]["payload"]["hold"]["pending"] is True
    assert isinstance(written["launch_submitted_at"], str)
    preview = result.preview_path.read_text(encoding="utf-8")
    assert "## Holds" in preview
    assert "agent `" in preview
    assert "captures " in preview


def test_admission_dispatch_forwards_request_submission_stamp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = plan_typed_launch_units("Do work", selected_project="sase")
    unit = plan.units[0]
    stamp = "2026-10-16T12:00:00.900000Z"
    seen: dict[str, object] = {}

    def fake_launch(
        _prompt: str,
        *,
        extra_env: dict[str, str],
        origin: object = None,
    ) -> list[AgentLaunchResult]:
        seen["extra_env"] = extra_env
        seen["origin"] = origin
        return [_agent_result(tmp_path)]

    monkeypatch.setattr("sase.agent.launcher.launch_agents_from_cwd", fake_launch)

    dispatched = dispatch_agent_unit(
        unit,
        "fingerprint",
        launch_submitted_at=stamp,
    )

    assert dispatched[0] is True
    assert seen["extra_env"]["SASE_LAUNCH_SUBMITTED_AT"] == stamp  # type: ignore[index]


def test_old_request_without_typed_plan_uses_compat_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response_dir = tmp_path / "launch"
    launch_cwd = tmp_path / "workspace"
    response_dir.mkdir()
    launch_cwd.mkdir()
    (response_dir / "launch_request.json").write_text(
        json.dumps(
            {
                "request_id": "legacy",
                "dispatch": {"cwd": str(launch_cwd), "prompt": "Do work"},
            }
        ),
        encoding="utf-8",
    )
    seen: dict[str, object] = {}

    def fake_launch(
        prompt: str,
        *,
        extra_env: dict[str, str],
        launch_units: object = None,
        origin: object = None,
    ) -> list[AgentLaunchResult]:
        assert launch_units is None
        seen["prompt"] = prompt
        seen["cwd"] = Path.cwd()
        seen["extra_env"] = extra_env
        return [_agent_result(tmp_path)]

    monkeypatch.setattr("sase.agent.launcher.launch_agents_from_cwd", fake_launch)
    result = dispatch_approved_launch_request(response_dir)
    assert seen["prompt"] == "Do work"
    assert seen["cwd"] == launch_cwd
    assert seen["extra_env"]["SASE_LAUNCH_SUBMITTED_AT"] == (
        "__legacy_no_submission_stamp__"
    )
    assert result.launched_count == 1
    assert result.summary is None


def test_typed_dispatch_result_includes_summary(tmp_path: Path) -> None:
    pytest.importorskip("sase_core_rs")
    prompt = "%q(w=0.25)\nDo work"
    plan = plan_typed_launch_units(prompt, selected_project="sase")
    response_dir = tmp_path / "bundle"
    response_dir.mkdir()
    data = {
        "request_id": "typed-1",
        "typed_plan": agent_launch_wire_to_json_dict(plan),
        "dispatch": {"cwd": str(tmp_path), "prompt": prompt},
    }
    result = dispatch_typed_launch_request(
        response_dir,
        data,
        spawn_coordinator=False,
        agent_dispatcher=lambda unit, fingerprint: (
            True,
            "reviewer",
            None,
            [_agent_result(tmp_path)],
        ),
    )
    assert result.summary is not None
    assert result.launched_count == 1
    assert result.admission_complete is True
    assert result.summary.launched == 1
    receipt = json.loads(
        (response_dir / "launch_admission" / "receipt.json").read_text(encoding="utf-8")
    )
    assert receipt["plan_digest"] == plan.content_digest
    unit_receipt = json.loads(
        (
            response_dir
            / "launch_admission"
            / "units"
            / f"{plan.units[0].logical_id}.json"
        ).read_text(encoding="utf-8")
    )
    assert unit_receipt["queue_weight"] == 0.25
    assert unit_receipt["queue_weight_explicit"] is True
