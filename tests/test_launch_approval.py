"""Tests for LaunchApproval request and response infrastructure."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.launch_preview import LAUNCH_REQUEST_FILE
from sase.agent.launch_request import (
    cancel_launch_approval_request,
    create_launch_approval_request,
    wait_for_launch_approval,
)
from sase.agent.launch_request_followup import launch_next_action
from sase.agent.launch_request_types import LaunchRequestError
from sase.agent.launch_types import AgentLaunchResult
from sase.gate_turn.followup_policy import resolve_gate_branch_presentation
from sase.launch_approval_actions import (
    _LaunchApprovalActionContext,
    LaunchApprovalActionError,
    execute_launch_approval_response,
)
from sase.notification_gates.failure_notifications import GATE_EXECUTION_FAILED_ACTION
from sase.notifications.store import load_notifications


def test_execute_launch_approval_response_writes_once(tmp_path: Path) -> None:
    response_dir = tmp_path / "launch"
    response_dir.mkdir()
    (response_dir / LAUNCH_REQUEST_FILE).write_text("{}", encoding="utf-8")
    context = _LaunchApprovalActionContext(
        id="launch-notification",
        host_files=(),
        host_action_data={"response_dir": str(response_dir)},
    )

    result = execute_launch_approval_response(context, "reject", feedback="Too broad")

    assert result.response_file == "launch_response.json"
    assert result.response_json == {"action": "reject", "feedback": "Too broad"}
    assert json.loads(result.response_path.read_text(encoding="utf-8")) == {
        "action": "reject",
        "feedback": "Too broad",
    }
    with pytest.raises(LaunchApprovalActionError) as exc_info:
        execute_launch_approval_response(context, "approve")
    assert exc_info.value.code == "conflict_already_handled"


def test_create_launch_request_writes_preview_and_notification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.chdir(tmp_path)

    result = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "%i(reviewer, session=foo)\nDo work",
            "reason": "Need reviewer follow-up",
            "approval": "required",
            "max_slots": 1,
        },
        source_surface="agent_skill",
    )

    envelope = json.loads(result.request_path.read_text(encoding="utf-8"))
    written = envelope["payload"]
    assert envelope["request_id"] == result.request_id
    assert envelope["kind"] == "launch"
    assert envelope["continuation_mode"] == "wait_for_launch"
    assert written["source_surface"] == "agent_skill"
    assert written["launch_request"]["reason"] == "Need reviewer follow-up"
    assert written["requester_continuation"]["mode"] == "terminal_handoff"
    assert written["dispatch"] == {
        "cwd": str(tmp_path),
        "prompt": "%i(reviewer, session=foo)\nDo work",
    }
    assert envelope["query"] == "approve OR reject"
    assert envelope["primary_branch"] == ["approve"]
    # Rejecting with a note is one decision: the third option id that existed
    # only to carry a string is gone, and `feedback` is a declared input.
    assert [option["id"] for option in envelope["options"]] == ["approve", "reject"]
    reject_option = next(
        option for option in envelope["options"] if option["id"] == "reject"
    )
    assert [field["id"] for field in reject_option["inputs"]] == ["feedback"]
    assert reject_option["input_schema"]["properties"]["feedback"] == {"type": "string"}
    assert reject_option["input_schema"]["required"] == []
    assert all(
        (result.response_dir / option["command"]["argv"][0]).is_file()
        for option in envelope["options"]
    )
    assert result.request_path.name == "request.json"
    assert result.response_path.name == "response.json"
    preview = result.preview_path.read_text(encoding="utf-8")
    assert preview.startswith("# Launch Preview\n")
    assert "## Requester continuation" in preview
    assert "mode `terminal_handoff`" in preview

    from sase.notifications.store import load_notifications

    notifications = load_notifications(include_dismissed=False)
    assert len(notifications) == 1
    assert notifications[0].action == "LaunchApproval"
    assert notifications[0].action_data["request_id"] == result.request_id
    assert notifications[0].action_data["request_path"] == str(result.request_path)
    assert notifications[0].action_data["response_path"] == str(result.response_path)


def test_agent_launch_request_uses_shell_gate_outcome_branches(
    gate_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del gate_home
    from sase.agent.launch_request_types import StagedLaunchRequestCreationResult
    from sase.agent.staged_handoff import read_staged_handoff
    from sase.gate_turn.publisher import publish_staged_gate
    from tests.monitor._fixtures import make_starter_agent, write_project_file

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_AGENT_NAME", "requester--0")
    monkeypatch.setenv("SASE_BEAD_ID", "sase-demo.1")
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    write_project_file("launch-shell-branches")
    creator_dir = make_starter_agent(
        "launch-shell-branches",
        "20261029120000",
        "requester--0",
        agent_session="requester--0",
        agent_session_role="root",
    )
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", creator_dir)

    result = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "%i(reviewer, session=review-session)\nReview",
            "reason": "Need reviewer",
            "max_slots": 1,
        }
    )

    assert isinstance(result, StagedLaunchRequestCreationResult)
    assert result.to_dict()["workspace_mode"] == "inherit"
    staged = read_staged_handoff(creator_dir)
    assert staged is not None
    assert staged["payload"]["spec"]["turn"]["workspace"] == "inherit"
    creation = publish_staged_gate(
        staged["payload"],
        staged_id=str(staged["staged_id"]),
        artifacts_dir=creator_dir,
    )
    assert creation.to_dict()["gate_turn"]["workspace_policy"] == "inherit"
    envelope = json.loads(creation.gate.request_path.read_text(encoding="utf-8"))
    continuation = envelope["payload"]["requester_continuation"]
    assert continuation["mode"] == "resume_requester"
    assert continuation["context"]["SASE_AGENT_NAME"] == "requester--0"
    assert continuation["context"]["SASE_BEAD_ID"] == "sase-demo.1"
    assert continuation["resume_branches"] == [
        "approve",
        "reject",
        "timeout",
        "failed",
    ]
    shell = envelope["turn"]
    assert shell["pending_status"] == "LAUNCH"
    assert shell["branches"]["approve"]["status"] == "LAUNCHED"
    assert shell["branches"]["approve"]["prompt"]
    assert shell["branches"]["reject"]["prompt"]
    assert shell["branches"]["timeout"]["prompt"]
    assert shell["branches"]["stopped"]["prompt"] is None
    assert shell["branches"]["failed"]["prompt"]
    assert shell["branches"]["reject"]["status"] == "LAUNCH REJECTED"
    assert resolve_gate_branch_presentation(
        envelope,
        gate_state="stopped",
        response={},
    ) == ("LAUNCH CANCELLED", "#FFAF00")
    assert resolve_gate_branch_presentation(
        envelope,
        gate_state="timeout",
        response={},
    ) == ("LAUNCH TIMED OUT", "#FFAF00")
    assert "Requester continuation: resume after" in (
        "\n".join(envelope["presentation"]["notes"])
    )


def test_agent_launch_request_rejects_competing_agent_session_successor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_AGENT_NAME", "requester--0")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(LaunchRequestError, match="requester's agent-session lane"):
        create_launch_approval_request(
            {
                "schema_version": 1,
                "prompt": "%i(reviewer, session=parent)\nReview",
                "reason": "Need reviewer",
                "max_slots": 1,
            }
        )


def test_launch_followup_next_action_reports_dispatch_failure() -> None:
    text = launch_next_action(
        envelope={
            "payload": {
                "requester_continuation": {
                    "schema_version": 1,
                    "mode": "resume_requester",
                    "required": True,
                    "checkpoint": "Finish bead work after launch settlement.",
                    "context": {
                        "SASE_AGENT_NAME": "requester--0",
                        "SASE_BEAD_ID": "sase-demo.1",
                    },
                    "resume_branches": [
                        "approve",
                        "reject",
                        "timeout",
                        "failed",
                    ],
                    "terminal_branches": ["stopped"],
                }
            }
        },
        response={
            "selected_option_ids": ["approve"],
            "option_results": [
                {
                    "id": "approve",
                    "result": {
                        "action": "approve",
                        "dispatch_status": "failed",
                        "dispatch_error": "workspace missing",
                    },
                }
            ],
        },
        gate_state="answered",
        declared="fallback",
    )

    assert text is not None
    assert "dispatch failed" in text
    assert "recoverable launch failure" in text
    assert "sase-demo.1" in text


def test_neutral_launch_shell_response_settles_gate_turn(
    gate_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del gate_home
    from sase.agent.staged_handoff import read_staged_handoff
    from sase.gate_turn.publisher import publish_staged_gate
    from tests.monitor._fixtures import make_starter_agent, write_project_file

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_AGENT_NAME", "requester--0")
    monkeypatch.setenv("SASE_BEAD_ID", "sase-demo.1")
    monkeypatch.chdir(tmp_path)
    write_project_file("launch-settles")
    creator_dir = make_starter_agent(
        "launch-settles",
        "20261029120001",
        "requester--0",
        agent_session="requester--0",
        agent_session_role="root",
    )
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", creator_dir)

    staged_result = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "Do work",
            "reason": "Need approval",
            "max_slots": 1,
        }
    )
    staged = read_staged_handoff(creator_dir)
    assert staged is not None
    creation = publish_staged_gate(
        staged["payload"],
        staged_id=str(staged["staged_id"]),
        artifacts_dir=creator_dir,
    )
    assert staged_result.request_id == creation.gate.request_id
    context = _LaunchApprovalActionContext(
        id=creation.gate.notification_id,
        host_files=(str(creation.gate.preview_path),),
        host_action_data={
            "request_id": creation.gate.request_id,
            "request_kind": "launch",
            "response_dir": str(creation.gate.bundle_path),
        },
    )
    fake_record = SimpleNamespace(artifacts_dir=str(tmp_path / "gate-shell"))
    settled: dict[str, Any] = {}

    monkeypatch.setattr(
        "sase.gate_turn.store.find_gate_turn_by_gate_id",
        lambda project, gate_id: fake_record,
    )
    monkeypatch.setattr(
        "sase.gate_turn.log.bind_gate_turn_execution_callbacks",
        lambda artifacts_dir: SimpleNamespace(as_kwargs=lambda: {}),
    )
    monkeypatch.setattr(
        "sase.gate_turn.settlement.settle_gate_turn",
        lambda record, **kwargs: settled.update(kwargs) or record,
    )

    result = execute_launch_approval_response(
        context,
        "reject",
        feedback="Too broad",
    )

    assert result.response_json["selected_option_ids"] == ["reject"]
    assert settled == {
        "gate_state": "answered",
        "reason": "launch approval answered",
    }


def test_neutral_launch_feedback_wait_and_cancellation_are_deterministic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.chdir(tmp_path)
    feedback_request = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "Do work",
            "reason": "Need follow-up",
            "max_slots": 1,
        }
    )
    context = _LaunchApprovalActionContext(
        id=feedback_request.notification_id,
        host_files=(str(feedback_request.preview_path),),
        host_action_data={
            "request_id": feedback_request.request_id,
            "request_kind": "launch",
            "response_dir": str(feedback_request.response_dir),
        },
    )

    action = execute_launch_approval_response(
        context, "reject", feedback="Use a smaller fanout"
    )
    outcome = wait_for_launch_approval(feedback_request, poll_interval=0.001)

    assert action.response_file == "response.json"
    assert action.response_json["selected_option_ids"] == ["reject"]
    assert action.response_json["option_inputs"] == {
        "reject": {"feedback": "Use a smaller fanout"}
    }
    assert action.response_json["option_results"] == [
        {
            "id": "reject",
            "result": {
                "action": "reject",
                "feedback": "Use a smaller fanout",
            },
        }
    ]
    assert action.response_json["feedback"] == "Use a smaller fanout"
    # A rejection carrying a note keeps its own reported status even though it
    # no longer answers through an option id of its own.
    assert outcome.status == "feedback"
    assert outcome.selected_option_ids == ("reject",)
    assert outcome.response == action.response_json
    with pytest.raises(LaunchApprovalActionError) as duplicate:
        execute_launch_approval_response(
            context, "reject", feedback="Use a smaller fanout"
        )
    assert duplicate.value.code == "conflict_already_handled"

    cancelled_request = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "Do different work",
            "reason": "Need a second follow-up",
            "max_slots": 1,
        }
    )
    cancel_launch_approval_request(cancelled_request)
    cancelled = wait_for_launch_approval(cancelled_request, poll_interval=0.001)
    assert cancelled.status == "cancelled"


def test_neutral_launch_approval_dispatch_failure_is_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    launch_cwd = tmp_path / "workspace"
    launch_cwd.mkdir()
    monkeypatch.chdir(launch_cwd)
    request = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "Do work",
            "reason": "Need dispatch coverage",
            "max_slots": 1,
        }
    )
    context = _LaunchApprovalActionContext(
        id=request.notification_id,
        host_files=(str(request.preview_path),),
        host_action_data={
            "request_id": request.request_id,
            "request_kind": "launch",
            "response_dir": str(request.response_dir),
        },
    )
    monkeypatch.chdir(tmp_path)
    launch_cwd.rmdir()

    with pytest.raises(LaunchApprovalActionError) as exc_info:
        execute_launch_approval_response(context, "approve")

    assert exc_info.value.code == "dispatch_failed"
    outcome = wait_for_launch_approval(request, poll_interval=0.001)
    assert outcome.status == "dispatch_failed"
    assert "does not exist" in outcome.message
    assert outcome.response["option_results"][0]["result"]["dispatch_status"] == (
        "failed"
    )


def test_launch_approval_execution_failure_is_actionable_for_requester(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = (
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "sys.stderr.write('launch stderr stays in the report')\n"
        "sys.exit(5)\n"
    )
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.chdir(tmp_path)
    from sase.agent.launch_request_gate import launch_gate_command_script

    def fake_launch_gate_command_script(option_id: str) -> str:
        return (
            command if option_id == "approve" else launch_gate_command_script(option_id)
        )

    monkeypatch.setattr(
        "sase.agent.launch_request_gate.launch_gate_command_script",
        fake_launch_gate_command_script,
    )
    monkeypatch.setattr(
        "sase.agent.launch_request.launch_gate_command_script",
        fake_launch_gate_command_script,
    )
    request = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": "Do work",
            "reason": "Need dispatch coverage",
            "max_slots": 1,
        }
    )
    context = _LaunchApprovalActionContext(
        id=request.notification_id,
        host_files=(str(request.preview_path),),
        host_action_data={
            "request_id": request.request_id,
            "request_kind": "launch",
            "response_dir": str(request.response_dir),
        },
    )

    with pytest.raises(LaunchApprovalActionError) as exc_info:
        execute_launch_approval_response(context, "approve")

    assert exc_info.value.code == "command_failed"
    outcome = wait_for_launch_approval(request, poll_interval=0.001)
    assert outcome.status == "failed"
    assert outcome.selected_option_ids == ()
    assert "Launch approval execution failed" in outcome.message
    assert "command: command_failed" in outcome.message
    assert "error report:" in outcome.message
    assert (
        f"resume: sase gate answer --kind launch --id {request.request_id} "
        "--option approve --resume"
    ) in outcome.message
    assert (
        f"restart: sase gate answer --kind launch --id {request.request_id} "
        "--option approve --restart"
    ) in outcome.message
    assert (
        f"cancel: sase gate cancel --kind launch --id {request.request_id}"
        in outcome.message
    )
    assert "launch stderr" not in outcome.message

    [failure] = [
        notification
        for notification in load_notifications()
        if notification.action == GATE_EXECUTION_FAILED_ACTION
    ]
    assert failure.tags == ["gate", "execution", "error"]
    assert failure.action_data["request_kind"] == "launch"
    assert failure.action_data["stage"] == "command"
    assert failure.action_data["code"] == "command_failed"


def test_approve_launch_response_dispatches_stored_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.env_contracts import SASE_LAUNCH_SUBMITTED_AT_ENV
    from sase.agent.launch_provenance import PROMPT_AUTHORSHIP_ENV

    response_dir = tmp_path / "launch"
    launch_cwd = tmp_path / "workspace"
    submitted_at = "2026-10-16T20:00:00.000000Z"
    response_dir.mkdir()
    launch_cwd.mkdir()
    (response_dir / LAUNCH_REQUEST_FILE).write_text(
        json.dumps(
            {
                "request_id": "launch-dispatch",
                "launch_submitted_at": submitted_at,
                "dispatch": {
                    "cwd": str(launch_cwd),
                    "prompt": "%i(reviewer, session=foo)\nDo work",
                },
            }
        ),
        encoding="utf-8",
    )
    context = _LaunchApprovalActionContext(
        id="launch-notification",
        host_files=(),
        host_action_data={"response_dir": str(response_dir)},
    )
    seen: dict[str, object] = {}

    def fake_launch(
        prompt: str,
        *,
        extra_env: dict[str, str] | None = None,
        launch_units: object = None,
        origin: object = None,
    ) -> list[AgentLaunchResult]:
        assert launch_units is None
        seen["prompt"] = prompt
        seen["cwd"] = Path.cwd()
        seen["extra_env"] = extra_env
        seen["origin"] = origin
        return [
            AgentLaunchResult(
                pid=123,
                workspace_num=1,
                workspace_dir=str(launch_cwd),
                output_path="/tmp/out",
            )
        ]

    monkeypatch.chdir(tmp_path)
    with patch("sase.agent.launcher.launch_agents_from_cwd", fake_launch):
        result = execute_launch_approval_response(context, "approve")

    assert seen == {
        "prompt": "%i(reviewer, session=foo)\nDo work",
        "cwd": launch_cwd,
        "extra_env": {
            SASE_LAUNCH_SUBMITTED_AT_ENV: submitted_at,
            PROMPT_AUTHORSHIP_ENV: "human",
        },
        "origin": "generated",
    }
    assert result.launched_count == 1
    assert result.response_json == {
        "action": "approve",
        "dispatch_status": "launched",
        "launched_count": 1,
    }
    assert json.loads(result.response_path.read_text(encoding="utf-8")) == {
        "action": "approve",
        "dispatch_status": "launched",
        "launched_count": 1,
    }
