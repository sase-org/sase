"""Tests for killing, forking, and retrying mobile agents."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

import pytest

from sase.agent.launcher import AgentLaunchResult
from sase.agent.running import KillResult
import sase.integrations._mobile_agent_lifecycle as lifecycle
from sase.integrations import mobile_agents
from sase.integrations.mobile_agents import handle_mobile_agent_bridge
import tests._mobile_agents_fixtures as fixtures


def test_kill_mobile_agent_returns_result_and_persists_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    agent = fixtures._agent(tmp_path, name="alpha")
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [agent])
    monkeypatch.setattr(
        mobile_agents,
        "kill_named_agent",
        lambda name, *, exact_name, retain_for_retry=False: KillResult(
            True,
            f"Killed agent '{name}' (PID 1234)",
            status="killed",
            pid=1234,
            changed=True,
            artifacts_dir=agent.artifacts_dir,
            project="sase",
            timestamp="20260506143000",
        ),
    )

    payload = lifecycle.kill_mobile_agent(
        {
            "schema_version": 1,
            "name": "alpha",
            "reason": "mobile",
            "device_id": "device_123",
        }
    )

    assert payload == {
        "schema_version": 1,
        "name": "alpha",
        "status": "killed",
        "pid": 1234,
        "changed": True,
        "message": "Killed agent 'alpha' (PID 1234)",
    }
    context_path = tmp_path / "mobile_gateway" / "agent_kill_contexts" / "alpha.json"
    context = json.loads(context_path.read_text(encoding="utf-8"))
    assert context["agent_name"] == "alpha"
    assert context["artifact_dir"] == agent.artifacts_dir
    assert context["project"] == "sase"
    assert context["raw_prompt"] == "Line one\nLine two"
    assert context["killed_pid"] == 1234
    assert context["device_id"] == "device_123"


def test_kill_mobile_agent_bridge_returns_success_for_stale_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    agent = fixtures._agent(tmp_path, name="stale")
    monkeypatch.setattr(lifecycle, "find_mobile_agent_summary", lambda _name: agent)
    monkeypatch.setattr(
        lifecycle,
        "kill_named_agent",
        lambda name, *, exact_name, retain_for_retry=False: KillResult(
            True,
            f"Agent '{name}' was not running; cleaned up stale state",
            status="not_running",
            changed=True,
            artifacts_dir=agent.artifacts_dir,
            project="sase",
            timestamp="20260506143000",
        ),
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    code = handle_mobile_agent_bridge(
        argparse.Namespace(mobile_agent_bridge_subcommand="kill-agent"),
        stdin=io.StringIO('{"schema_version":1,"name":"stale"}'),
        stdout=stdout,
        stderr=stderr,
    )

    assert code == 0
    assert stderr.getvalue() == ""
    assert json.loads(stdout.getvalue()) == {
        "schema_version": 1,
        "name": "stale",
        "status": "not_running",
        "pid": None,
        "changed": True,
        "message": "Agent 'stale' was not running; cleaned up stale state",
    }


def test_kill_mobile_agent_threads_retain_for_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    agent = fixtures._agent(tmp_path, name="alpha")
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [agent])
    captured: dict[str, object] = {}

    def _kill(
        name: str, *, exact_name: bool, retain_for_retry: bool = False
    ) -> KillResult:
        captured["retain_for_retry"] = retain_for_retry
        return KillResult(
            True,
            f"Killed agent '{name}' (PID 1234)",
            status="killed",
            pid=1234,
            changed=True,
            artifacts_dir=agent.artifacts_dir,
            project="sase",
            timestamp="20260506143000",
        )

    monkeypatch.setattr(mobile_agents, "kill_named_agent", _kill)
    monkeypatch.setattr(lifecycle, "find_mobile_agent_summary", lambda _name: agent)
    payload = lifecycle.kill_mobile_agent(
        {
            "schema_version": 1,
            "name": "alpha",
            "retain_for_retry": True,
        }
    )
    assert payload["status"] == "killed"
    assert captured["retain_for_retry"] is True


@pytest.mark.parametrize(
    ("result", "expected_code", "expected_message"),
    [
        (
            KillResult(
                False,
                "No agent found with name 'missing'",
                reason="not_found",
            ),
            4,
            "No agent found",
        ),
        (
            KillResult(
                False,
                "Agent 'done' already completed",
                reason="already_completed",
            ),
            5,
            "already completed",
        ),
        (
            KillResult(
                False,
                "Could not find PID for agent 'stale'",
                reason="missing_pid",
            ),
            5,
            "Could not find PID",
        ),
        (
            KillResult(
                False,
                "Permission denied killing agent 'alpha' (PID 1234)",
                reason="permission_denied",
            ),
            6,
            "Permission denied",
        ),
    ],
)
def test_kill_mobile_agent_maps_lifecycle_errors(
    monkeypatch: pytest.MonkeyPatch,
    result: KillResult,
    expected_code: int,
    expected_message: str,
) -> None:
    monkeypatch.setattr(mobile_agents, "kill_named_agent", lambda *_a, **_k: result)
    stderr = io.StringIO()

    code = handle_mobile_agent_bridge(
        argparse.Namespace(mobile_agent_bridge_subcommand="kill-agent"),
        stdin=io.StringIO('{"schema_version":1,"name":"alpha"}'),
        stderr=stderr,
    )

    assert code == expected_code
    assert expected_message in stderr.getvalue()


def test_fork_mobile_agent_composes_fork_prompt_and_launches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    agent = fixtures._agent(tmp_path, name="athena.worker")
    captured: dict[str, object] = {}

    def fake_launch(prompt: str, request: dict, **kwargs: object) -> dict[str, object]:
        captured["prompt"] = prompt
        return {"schema_version": 1, "primary": {"name": "athena.fork"}}

    monkeypatch.setattr(lifecycle, "find_mobile_agent_summary", lambda name: agent)
    monkeypatch.setattr(lifecycle, "launch_mobile_prompt", fake_launch)
    monkeypatch.setattr(
        lifecycle, "persist_last_mobile_project_context", lambda *_a, **_k: None
    )
    payload = lifecycle.fork_mobile_agent(
        {"schema_version": 1, "name": "athena.worker", "prompt": "continue"}
    )
    assert captured["prompt"] == "#fork:athena.worker continue"
    assert payload["source_agent"] == "athena.worker"
    assert payload["launch"]["primary"]["name"] == "athena.fork"


def _capture_launch_prompts(
    monkeypatch: pytest.MonkeyPatch, *, pid: int, timestamp: str
) -> list[str]:
    captured: list[str] = []

    def fake_launch(prompt: str) -> list[AgentLaunchResult]:
        captured.append(prompt)
        return [
            AgentLaunchResult(
                pid=pid,
                workspace_num=0,
                workspace_dir="/tmp/ws",
                output_path="/tmp/out",
                project_name="sase",
                timestamp=timestamp,
            )
        ]

    monkeypatch.setattr(mobile_agents, "launch_agents_from_cwd", fake_launch)
    return captured


def test_retry_mobile_agent_prefers_artifact_prompt_and_allocates_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    artifact_dir = tmp_path / "projects" / "sase" / "artifacts" / "ace-run" / "ts1"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "raw_xprompt.md").write_text("%id:alpha\nDo work", encoding="utf-8")
    store = tmp_path / "mobile_gateway" / "agent_launch_contexts.jsonl"
    store.parent.mkdir(parents=True)
    store.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "agent_name": "alpha",
                "artifact_dir": str(artifact_dir),
                "artifacts_timestamp": "ts1",
                "project": "sase",
                "prompt_snapshot": "fallback prompt",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    captured = _capture_launch_prompts(monkeypatch, pid=333, timestamp="260506_150000")
    monkeypatch.setattr(mobile_agents, "allocate_retry_name", lambda _name: "alpha.r0")

    payload = lifecycle.retry_mobile_agent(
        {"schema_version": 1, "name": "alpha", "request_id": "req-retry-1"}
    )

    assert captured == ["%id:alpha.r0\nDo work"]
    assert payload["source_agent"] == "alpha"
    assert payload["launch"]["primary"]["name"] == "alpha.r0"
    contexts = store.read_text(encoding="utf-8")
    assert '"agent_name": "alpha.r0"' in contexts
    assert '"source_agent_name": "alpha"' in contexts
    assert '"request_id": "req-retry-1"' in contexts


def test_retry_mobile_agent_session_phase_allocates_base_and_preserves_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    artifact_dir = tmp_path / "projects" / "sase" / "artifacts" / "ace-run" / "ts1"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "raw_xprompt.md").write_text(
        "%id:alpha\n%auto\nDo work",
        encoding="utf-8",
    )
    store = tmp_path / "mobile_gateway" / "agent_launch_contexts.jsonl"
    store.parent.mkdir(parents=True)
    store.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "agent_name": "alpha--plan",
                "artifact_dir": str(artifact_dir),
                "artifacts_timestamp": "ts1",
                "project": "sase",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    allocated_from: list[str] = []

    def allocate(name: str) -> str:
        allocated_from.append(name)
        return "alpha.r0"

    monkeypatch.setattr(mobile_agents, "allocate_retry_name", allocate)
    launched_prompts = _capture_launch_prompts(
        monkeypatch, pid=335, timestamp="260506_150002"
    )

    payload = lifecycle.retry_mobile_agent(
        {
            "schema_version": 1,
            "name": "alpha--plan",
            "request_id": "agent-session-retry",
        }
    )

    assert allocated_from == ["alpha"]
    assert launched_prompts == ["%id:alpha.r0\n%auto\nDo work"]
    assert payload["source_agent"] == "alpha--plan"
    assert payload["launch"]["primary"]["name"] == "alpha.r0"
    retry_context = json.loads(store.read_text(encoding="utf-8").splitlines()[-1])
    assert retry_context["source_agent_name"] == "alpha--plan"
    assert retry_context["retry_of_agent"] == "alpha--plan"


def test_retry_mobile_agent_falls_back_to_mobile_kill_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    context_dir = tmp_path / "mobile_gateway" / "agent_kill_contexts"
    context_dir.mkdir(parents=True)
    (context_dir / "killed.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "agent_name": "killed",
                "raw_prompt": "Do killed work",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mobile_agents, "allocate_retry_name", lambda _name: "killed.r0")
    captured = _capture_launch_prompts(monkeypatch, pid=334, timestamp="260506_150001")

    payload = lifecycle.retry_mobile_agent({"schema_version": 1, "name": "killed"})

    assert captured == ["%id:killed.r0\nDo killed work"]
    assert payload["source_agent"] == "killed"


def test_retry_mobile_agent_missing_context_returns_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    stderr = io.StringIO()

    code = handle_mobile_agent_bridge(
        argparse.Namespace(mobile_agent_bridge_subcommand="retry-agent"),
        stdin=io.StringIO('{"schema_version":1,"name":"missing"}'),
        stderr=stderr,
    )

    assert code == 4
    assert "No retry context found" in stderr.getvalue()


# Keep the original pytest node IDs, collection order, and assertion diagnostics.
pytest.register_assert_rewrite("tests._test_mobile_agent_retry_source")
from tests._test_mobile_agent_retry_source import (  # noqa: E402
    phone,
    test_a_retried_researcher_stays_in_its_swarm,
    test_a_templated_clan_resolves_to_the_one_the_source_ran_in,
    test_a_retried_declarer_joins_the_generation_it_declared,
    test_a_planner_is_a_clan_member_and_not_a_turn_of_a_session,
    test_the_facts_are_read_before_the_source_is_killed,
    test_a_prompt_that_cannot_be_retried_does_not_cost_the_source,
    test_an_edited_retry_keeps_only_what_the_edit_leaves,
    test_only_the_segment_of_the_source_becomes_the_retry,
    test_a_directory_that_now_holds_another_agent_proves_nothing,
    test_a_retry_outside_any_clan_keeps_its_launch_bead,
    test_a_dry_run_validates_the_joined_name_and_starts_nothing,
)
