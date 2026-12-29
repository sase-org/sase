"""End-to-end ``sase pipe`` coverage through the real executor and fakey.

These scenarios exercise the production execution loop, the staged
``sase pipe`` CLI, follow-up artifact creation, and the ACE agent loader.
Fakey runs as a real subprocess.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from sase.ace.tui.actions.agents._loading_helpers import (
    load_agents_from_disk_with_state,
)
from sase.axe import runner_signals
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    read_adoption_receipt,
    write_staged_handoff,
)
from sase.core.agent_artifact_paths import iter_agent_artifact_dirs
from sase.core.paths import sase_home
from sase.macro._disabled_regions import wrap_disabled_region
from sase.macro.workflow_executor_steps_embedded import EmbeddedWorkflowMixin
from sase.main.pipe_handler import handle_pipe_command

from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests._project_fanout_helpers import patch_fanout_catalog
from tests.fakey.harness import (
    FakeyBarrier,
    FakeyRetryHarness,
    _wait_for_condition,
    successful_attempt,
)

#: Hang guard for one pipeline stage (a successor appearing).
_PIPE_TIMEOUT = LOAD_TOLERANT_TIMEOUT
#: Hang guard for a join that spans the parent's finish plus a whole successor
#: run. Unloaded that window costs about 3.8 CPU-seconds across the test process
#: and its fakey children; at the contention soak's 1/13-1/20 CPU share that is
#: 50-75 s, so the single-stage guard is smaller than the work it waits for.
_SUCCESSOR_RUN_FINISH_TIMEOUT = 3 * LOAD_TOLERANT_TIMEOUT


def _hanging_success(reply: str, barrier: FakeyBarrier) -> dict[str, object]:
    return {
        "succeed": {"reply": reply},
        "steps": barrier.steps(),
    }


def _write_parent_meta(harness: FakeyRetryHarness, **extra: object) -> None:
    meta = {
        "name": harness.agent_name,
        "pid": 4242,
        "model": "fakey-large",
        "llm_provider": "fakey",
        "workspace_dir": str(harness.workspace),
        "workspace_num": 1,
        **extra,
    }
    (harness.artifacts / "agent_meta.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8"
    )


def _configure_pipe_chain(harness: FakeyRetryHarness, max_chain: int) -> None:
    payload = yaml.safe_load(
        (harness.workspace / "sase.yml").read_text(encoding="utf-8")
    )
    if not isinstance(payload, dict):
        payload = {}
    payload["max_agent_pipe_chain"] = max_chain
    (harness.workspace / "sase.yml").write_text(
        yaml.safe_dump(payload, sort_keys=False), encoding="utf-8"
    )


def _artifact_dirs(harness: FakeyRetryHarness) -> list[Path]:
    return list(
        iter_agent_artifact_dirs(
            harness.project_name,
            newest_first=False,
        )
    )


def _read_meta(artifacts_dir: Path) -> dict[str, Any]:
    return json.loads((artifacts_dir / "agent_meta.json").read_text(encoding="utf-8"))


def _wait_for_named_agent(
    harness: FakeyRetryHarness,
    name: str,
    *,
    timeout: float = _PIPE_TIMEOUT,
) -> Path:
    found: list[Path] = []

    def located() -> bool:
        for path in _artifact_dirs(harness):
            meta_path = path / "agent_meta.json"
            if not meta_path.is_file():
                continue
            try:
                if _read_meta(path).get("name") == name:
                    found.append(path)
                    return True
            except (json.JSONDecodeError, OSError):
                continue
        return False

    _wait_for_condition(located, timeout, f"agent {name!r}")
    return found[-1]


def _pipe(
    monkeypatch: pytest.MonkeyPatch,
    artifacts_dir: Path,
    prompt: str,
    **kwargs: Any,
) -> int:
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command(prompt, **kwargs)
    return int(exit_info.value.code or 0)


def _resolve_chat_path(chat_path: str) -> Path:
    path = Path(chat_path).expanduser()
    if path.is_file():
        return path
    home_relative = sase_home() / chat_path
    if home_relative.is_file():
        return home_relative
    raise FileNotFoundError(chat_path)


def _load_ace_rows() -> list[Any]:
    result = load_agents_from_disk_with_state(
        set(),
        full_history=True,
        source="pipe-e2e",
    )
    rows: list[Any] = []
    for row in result.all_agents:
        rows.append(row)
        rows.extend(row.followup_agents)
    return rows


def _run_until_hang(
    harness: FakeyRetryHarness,
    barrier: FakeyBarrier,
    monkeypatch: pytest.MonkeyPatch,
    attempts: list[dict[str, object]],
    **parent_meta: object,
) -> Any:
    _write_parent_meta(harness, **parent_meta)
    harness.use_scenario(monkeypatch, attempts)
    handle = harness.run_in_background("Exercise the pipe hand-off.")
    barrier.wait_until_started()
    return handle


def test_default_pipe_creates_agent_session_member_with_fork_and_shared_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = FakeyRetryHarness(
        tmp_path,
        monkeypatch,
        expose_to_agent_loader=True,
    )
    parent_hang = harness.barrier("parent")
    handle = _run_until_hang(
        harness,
        parent_hang,
        monkeypatch,
        [
            _hanging_success("parent waiting to pipe", parent_hang),
            successful_attempt("successor finished"),
        ],
    )
    try:
        assert _pipe(monkeypatch, harness.artifacts, "continue the work") == 0
        parent_hang.open()
        result = handle.finish(timeout=_SUCCESSOR_RUN_FINISH_TIMEOUT)
    finally:
        parent_hang.open()
        runner_signals.reset_killed()

    assert result.success is True
    successor_dir = _wait_for_named_agent(harness, "fakey-e2e--1")
    parent_meta = _read_meta(harness.artifacts)
    successor_meta = _read_meta(successor_dir)
    chat = _resolve_chat_path(str(parent_meta["chat_path"])).read_text(encoding="utf-8")
    prompt = (successor_dir / "followup_prompt.md").read_text(encoding="utf-8")

    assert "# Pipe hand-off" in chat
    assert "fakey-e2e--1" in chat
    assert successor_meta["name"] == "fakey-e2e--1"
    assert successor_meta["piped_from"] == "fakey-e2e"
    assert successor_meta["pipe_depth"] == 1
    assert successor_meta["agent_session"] == "fakey-e2e"
    assert "agent_family" not in successor_meta
    assert successor_meta["workspace_dir"] == parent_meta["workspace_dir"]
    assert successor_meta["workspace_num"] == parent_meta["workspace_num"] == 1
    assert successor_meta["llm_provider"] == "fakey"
    assert successor_meta["model"] == "fakey-large"
    assert prompt == f"#fork:fakey-e2e\n{wrap_disabled_region('continue the work')}"

    rows = _load_ace_rows()
    names = {row.agent_name or row.cl_name for row in rows}
    assert "fakey-e2e--plan" in names
    assert "fakey-e2e--1" in names
    agent_session_rows = [row for row in rows if row.agent_session == "fakey-e2e"]
    assert len(agent_session_rows) >= 2
    workspaces = {row.workspace_dir for row in agent_session_rows if row.workspace_dir}
    assert workspaces == {str(harness.workspace)}


@pytest.mark.parametrize(
    "prompt",
    [
        "Add an explicit +bob_cli for a bob_cli alias.",
        "Add an explicit +bob_cli for a bob_cli alias.\n\nKeep +bob_cli in the docs.",
    ],
    ids=["one-mention", "two-mentions"],
)
def test_piped_project_mentions_reach_the_model_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prompt: str
) -> None:
    """Regression: a mention became a workspace ref, which ran or failed setup."""
    harness = FakeyRetryHarness(tmp_path, monkeypatch, expose_to_agent_loader=True)
    patch_fanout_catalog(monkeypatch)
    workflows_run: list[object] = []
    run_steps = EmbeddedWorkflowMixin._execute_embedded_workflow_steps

    def _record(self: Any, *args: Any, **kwargs: Any) -> bool:
        workflows_run.append(kwargs.get("embedded_workflow_name"))
        if kwargs.get("embedded_workflow_name") in {"git", "gh"}:
            return False  # Never set up a real workspace.
        return run_steps(self, *args, **kwargs)

    monkeypatch.setattr(
        EmbeddedWorkflowMixin, "_execute_embedded_workflow_steps", _record
    )
    parent_hang = harness.barrier("parent")
    handle = _run_until_hang(
        harness,
        parent_hang,
        monkeypatch,
        [
            _hanging_success("parent waiting to pipe", parent_hang),
            successful_attempt("successor finished"),
        ],
    )
    try:
        assert _pipe(monkeypatch, harness.artifacts, prompt) == 0
        parent_hang.open()
        result = handle.finish(timeout=_SUCCESSOR_RUN_FINISH_TIMEOUT)
    finally:
        parent_hang.open()
        runner_signals.reset_killed()

    assert result.success is True
    assert not {"git", "gh"} & set(workflows_run)
    received = harness.invocation_records()[-1]["prompt"]
    assert prompt in received
    assert "macros_enabled" not in received
    chat = _resolve_chat_path(str(_read_meta(harness.artifacts)["chat_path"]))
    transcript = chat.read_text(encoding="utf-8")
    assert prompt in transcript
    assert "macros_enabled" not in transcript


def test_escalation_reason_with_a_project_mention_starts_its_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.escalation_voluntary import stage_voluntary_handoff

    harness = FakeyRetryHarness(tmp_path, monkeypatch, expose_to_agent_loader=True)
    patch_fanout_catalog(monkeypatch)
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.escalation_decision",
        lambda _request: {
            "verdict": "escalate",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "fakey/fakey-small",
            "provider_switched": False,
            "policy_digest": "v1",
        },
    )
    parent_hang = harness.barrier("parent")
    handle = _run_until_hang(
        harness,
        parent_hang,
        monkeypatch,
        [
            _hanging_success("parent waiting to escalate", parent_hang),
            successful_attempt("successor finished"),
        ],
    )
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(harness.artifacts))
    reason = "The +bob_cli alias and the +bob_cli docs disagree."
    try:
        decision = stage_voluntary_handoff(
            artifacts_dir=str(harness.artifacts), reason=reason
        )
        assert decision.outcome == "escalate" and decision.record is not None
        write_staged_handoff(decision.record, artifacts_dir=str(harness.artifacts))
        parent_hang.open()
        result = handle.finish(timeout=_SUCCESSOR_RUN_FINISH_TIMEOUT)
    finally:
        parent_hang.open()
        runner_signals.reset_killed()

    assert result.success is True
    successor = _read_meta(_wait_for_named_agent(harness, "fakey-e2e--esc"))
    assert successor["model"] == "fakey-small"
    assert reason in harness.invocation_records()[-1]["prompt"]


def test_numbered_clan_member_pipes_to_its_own_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An epic phase agent named ``<epic>.8`` is not a member of ``<epic>``."""
    member = "fakey-e2e.8"
    harness = FakeyRetryHarness(
        tmp_path,
        monkeypatch,
        expose_to_agent_loader=True,
        agent_name=member,
    )
    parent_hang = harness.barrier("parent")
    handle = _run_until_hang(
        harness,
        parent_hang,
        monkeypatch,
        [
            _hanging_success("phase agent waiting to pipe", parent_hang),
            successful_attempt("successor finished"),
        ],
        agent_clan="fakey-e2e",
        agent_clan_generation="20260710110000",
    )
    try:
        assert _pipe(monkeypatch, harness.artifacts, "continue the phase") == 0
        parent_hang.open()
        result = handle.finish(timeout=_SUCCESSOR_RUN_FINISH_TIMEOUT)
    finally:
        parent_hang.open()
        runner_signals.reset_killed()

    assert result.success is True
    successor_meta = _read_meta(_wait_for_named_agent(harness, f"{member}--1"))
    assert successor_meta["piped_from"] == member
    assert successor_meta["agent_session"] == member
    assert _read_meta(harness.artifacts)["agent_session"] == member


def test_launched_session_member_pipes_to_a_session_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coder launched as ``<session>--code`` pipes to ``<session>--plan1``."""
    session = "fakey-e2e"
    member = f"{session}--code"
    root_timestamp = "20260710110000"
    harness = FakeyRetryHarness(
        tmp_path,
        monkeypatch,
        expose_to_agent_loader=True,
        agent_name=member,
    )
    root_dir = harness.artifacts.parent / root_timestamp
    root_dir.mkdir(parents=True)
    (root_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": f"{session}--plan",
                "workflow_name": session,
                "agent_session": session,
                "agent_session_role": "root",
                "role_suffix": "--plan",
                "plan_chain_root": True,
                "model": "fakey-large",
                "llm_provider": "fakey",
                "workspace_dir": str(harness.workspace),
                "workspace_num": 1,
            }
        ),
        encoding="utf-8",
    )
    (root_dir / "done.json").write_text(
        json.dumps({"outcome": "completed"}), encoding="utf-8"
    )
    member_meta: dict[str, object] = {
        "workflow_name": session,
        "agent_session": session,
        "agent_session_role": "code",
        "role_suffix": "--code",
        "parent_timestamp": root_timestamp,
        "plan_chain_parent_timestamp": root_timestamp,
    }
    # A separately launched member's runner context carries its launch
    # metadata, including the session it was attached to.
    launch_context = harness.context
    monkeypatch.setattr(
        harness,
        "context",
        lambda: replace(launch_context(), agent_meta={"name": member, **member_meta}),
    )
    parent_hang = harness.barrier("parent")
    handle = _run_until_hang(
        harness,
        parent_hang,
        monkeypatch,
        [
            _hanging_success("coder waiting to pipe", parent_hang),
            successful_attempt("planner successor finished"),
        ],
        **member_meta,
    )
    try:
        assert (
            _pipe(monkeypatch, harness.artifacts, "plan the next step", name="plan1")
            == 0
        )
        parent_hang.open()
        result = handle.finish(timeout=_SUCCESSOR_RUN_FINISH_TIMEOUT)
    finally:
        parent_hang.open()
        runner_signals.reset_killed()

    assert result.success is True
    successor_meta = _read_meta(_wait_for_named_agent(harness, f"{session}--plan1"))
    assert successor_meta["agent_session"] == session
    assert successor_meta["piped_from"] == member
    parent_meta = _read_meta(harness.artifacts)
    assert parent_meta["name"] == member
    assert parent_meta["agent_session"] == session
    names = {_read_meta(path).get("name") for path in _artifact_dirs(harness)}
    assert f"{member}--plan1" not in names
    assert f"{member}--plan" not in names


def test_fresh_named_model_pipe_skips_fork_and_records_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = FakeyRetryHarness(
        tmp_path,
        monkeypatch,
        expose_to_agent_loader=True,
    )
    parent_hang = harness.barrier("parent")
    handle = _run_until_hang(
        harness,
        parent_hang,
        monkeypatch,
        [
            _hanging_success("parent waiting to pipe", parent_hang),
            successful_attempt("reviewer finished"),
        ],
    )
    try:
        assert (
            _pipe(
                monkeypatch,
                harness.artifacts,
                "review the result",
                fresh=True,
                model="fakey-small",
                name="review",
                reason="different model and clean context",
            )
            == 0
        )
        parent_hang.open()
        result = handle.finish(timeout=_SUCCESSOR_RUN_FINISH_TIMEOUT)
    finally:
        parent_hang.open()
        runner_signals.reset_killed()

    assert result.success is True
    successor_dir = _wait_for_named_agent(harness, "fakey-e2e--review")
    successor_meta = _read_meta(successor_dir)
    prompt = (successor_dir / "followup_prompt.md").read_text(encoding="utf-8")

    assert successor_meta["name"] == "fakey-e2e--review"
    assert successor_meta["agent_session_role"] == "review"
    assert "agent_family_role" not in successor_meta
    assert successor_meta["model"] == "fakey-small"
    assert successor_meta["pipe_reason"] == "different model and clean context"
    assert "#fork:" not in prompt
    assert prompt == f"%model:fakey-small\n{wrap_disabled_region('review the result')}"

    rows = _load_ace_rows()
    review = next(row for row in rows if row.agent_name == "fakey-e2e--review")
    assert review.model == "fakey-small"


def test_consecutive_turns_reusing_a_name_are_numbered_and_keep_the_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two reviewers in a row can both ask for ``--name review``."""
    harness = FakeyRetryHarness(
        tmp_path,
        monkeypatch,
        expose_to_agent_loader=True,
    )
    root_hang = harness.barrier("root")
    review_hang = harness.barrier("review")
    handle = _run_until_hang(
        harness,
        root_hang,
        monkeypatch,
        [
            _hanging_success("root waiting", root_hang),
            _hanging_success("first reviewer waiting", review_hang),
            successful_attempt("second reviewer finished"),
        ],
    )
    try:
        assert _pipe(monkeypatch, harness.artifacts, "review it", name="review") == 0
        root_hang.open()
        first_dir = _wait_for_named_agent(harness, "fakey-e2e--review")
        review_hang.wait_until_started()

        assert _pipe(monkeypatch, first_dir, "review it again", name="review") == 0
        review_hang.open()
        result = handle.finish(timeout=_SUCCESSOR_RUN_FINISH_TIMEOUT)
    finally:
        root_hang.open()
        review_hang.open()
        runner_signals.reset_killed()

    assert result.success is True
    for origin in (harness.artifacts, first_dir):
        receipt = read_adoption_receipt(str(origin))
        assert receipt is not None and receipt["outcome"] == "adopted", receipt
    second_dir = _wait_for_named_agent(harness, "fakey-e2e--review_2")
    first_meta = _read_meta(first_dir)
    second_meta = _read_meta(second_dir)
    assert first_meta["name"] == "fakey-e2e--review"
    assert first_meta["role_suffix"] == "--review"
    assert second_meta["role_suffix"] == "--review_2"
    assert second_meta["piped_from"] == "fakey-e2e--review"
    assert first_meta["agent_session"] == second_meta["agent_session"] == "fakey-e2e"
    assert first_meta["agent_session_role"] == "review"
    assert second_meta["agent_session_role"] == "review"


def test_two_link_chain_then_bound_leaves_the_agent_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = FakeyRetryHarness(
        tmp_path,
        monkeypatch,
        expose_to_agent_loader=True,
    )
    _configure_pipe_chain(harness, 2)
    monkeypatch.setattr("sase.main.pipe_handler.get_max_agent_pipe_chain", lambda: 2)
    first_hang = harness.barrier("first")
    second_hang = harness.barrier("second")
    third_hang = harness.barrier("third")
    handle = _run_until_hang(
        harness,
        first_hang,
        monkeypatch,
        [
            _hanging_success("root waiting", first_hang),
            _hanging_success("first successor waiting", second_hang),
            _hanging_success("second successor waiting", third_hang),
            successful_attempt("would not run after the bound"),
        ],
    )
    try:
        assert (
            _pipe(
                monkeypatch,
                harness.artifacts,
                "first hop",
                fresh=True,
                model="fakey-large",
            )
            == 0
        )
        first_hang.open()
        first_successor = _wait_for_named_agent(harness, "fakey-e2e--1")
        first_meta = _read_meta(first_successor)
        assert first_meta["name"] == "fakey-e2e--1"
        assert first_meta["pipe_depth"] == 1
        second_hang.wait_until_started()

        assert (
            _pipe(
                monkeypatch,
                first_successor,
                "second hop",
                fresh=True,
                model="fakey-large",
            )
            == 0
        )
        second_hang.open()
        second_successor = _wait_for_named_agent(harness, "fakey-e2e--2")
        third_hang.wait_until_started()
        assert _read_meta(second_successor)["pipe_depth"] == 2
        assert _read_meta(second_successor)["piped_from"] == "fakey-e2e--1"

        code = _pipe(monkeypatch, second_successor, "should refuse")
        err = capsys.readouterr().err
        assert code == 1
        assert "max_agent_pipe_chain=2" in err
        assert "chain length reached: 2" in err
        assert not (second_successor / STAGED_HANDOFF_FILENAME).exists()
        assert _read_meta(second_successor)["name"] == "fakey-e2e--2"
        assert third_hang.release.exists() is False
        third_hang.open()
        result = handle.finish()
    finally:
        first_hang.open()
        second_hang.open()
        third_hang.open()
        runner_signals.reset_killed()

    assert result.success is True
    assert _read_meta(second_successor)["pipe_depth"] == 2
    assert _read_meta(second_successor)["name"] == "fakey-e2e--2"


def test_monitor_sleep_one_next_still_attaches_and_transfers_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``sleep 1 --next`` still uses the shared agent-session-spawn primitive."""
    import os

    import sase.monitor.followup as followup_module
    import sase.procs.spawn as spawn_module
    from sase.agent.launch_types import AgentLaunchResult
    from sase.monitor.output import OutputCapture
    from sase.monitor.start import StartMonitorRequest, start_monitor
    from sase.procs.runtime import proc_started_path, write_json_atomic
    from sase.running_field import WorkspaceClaim

    from tests.monitor._fixtures import make_starter_agent, write_project_file

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    project_file = write_project_file(
        "proj",
        running_claims=[WorkspaceClaim(3, "ace-run", "acme", pid=os.getpid())],
    )
    starter_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme",
        model="claude-sonnet-5",
        llm_provider="anthropic",
        workspace_dir=str(tmp_path),
        workspace_num=3,
        pid=os.getpid(),
        cl_name="acme",
    )

    class _FakeSupervisorPid:
        pid = 4242424

        def poll(self) -> int:
            return 0

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    def fake_popen(*args: object, **kwargs: object) -> _FakeSupervisorPid:
        argv = args[0]
        assert isinstance(argv, list)
        proc_id = argv[argv.index("--proc-id") + 1]
        pass_fds = kwargs["pass_fds"]
        assert isinstance(pass_fds, tuple)
        os.write(
            pass_fds[0], json.dumps({"pid": _FakeSupervisorPid.pid}).encode() + b"\n"
        )
        write_json_atomic(proc_started_path(proc_id), {"pid": _FakeSupervisorPid.pid})
        return _FakeSupervisorPid()

    monkeypatch.setattr(spawn_module.subprocess, "Popen", fake_popen)
    record = start_monitor(
        StartMonitorRequest(
            command="sleep 1",
            reason="p8.6 spawn regression",
            timeout_seconds=30.0,
            cwd=str(tmp_path),
            project_name="proj",
            start_status="MONITORING",
            stop_status="MONITORED",
            lane="acme",
            next_action="Report that it finished.",
        )
    )
    (Path(starter_dir) / "done.json").write_text("{}", encoding="utf-8")
    del project_file

    monitor_dir = record.artifacts_dir
    meta = json.loads(
        (Path(monitor_dir) / "agent_meta.json").read_text(encoding="utf-8")
    )
    capture = OutputCapture()
    capture.append_bytes(b"done\n")
    captured: dict[str, Any] = {}

    def fake_spawn(**kwargs: Any) -> AgentLaunchResult:
        captured.update(kwargs)
        return AgentLaunchResult(
            pid=999999,
            workspace_num=3,
            workspace_dir=str(tmp_path),
            output_path="/tmp/whatever.txt",
            agent_name="acme--1",
        )

    monkeypatch.setattr(followup_module, "spawn_agent_subprocess", fake_spawn)
    result = followup_module.launch_followup_agent(
        monitor_dir,
        meta,
        monitor_state="completed",
        exit_code=0,
        elapsed_seconds=1.0,
        capture=capture,
        project_name="proj",
        settle_timeout_seconds=2.0,
    )

    assert result.launched is True
    assert captured["workspace_num"] == 3
    assert captured["retry_transfer_from_pid"] == os.getpid()
    assert captured["prompt"].startswith("#fork:acme--0\n")
    env = captured["extra_env"]
    assert env["SASE_INTERNAL_AGENT_NAME_BYPASS"] == "1"
    plan = json.loads(env["SASE_AGENT_SESSION_ATTACH"])
    assert plan["agent_name"] == "acme--1"
    assert plan["parent_base"] == "acme"
    assert plan["parent_is_running"] is False
