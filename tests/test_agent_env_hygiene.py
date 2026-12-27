"""Tests for shared process-boundary environment hygiene."""

from sase.agent.env_hygiene import (
    mark_gate_run_env,
    scrub_agent_identity_env,
    scrub_chop_context_env,
    scrub_executor_ownership_env,
    scrub_proc_operation_env,
    scrub_proc_operation_sidecar_env,
)
from sase.agent._launch_spawn_env import _remove_inherited_agent_identity_env
from sase.agent._launch_spawn_env import _remove_inherited_executor_ownership_env
from sase.agent._launch_spawn_env import _remove_inherited_sase_plan_env
from sase.agent._launch_spawn_env import _remove_inherited_launch_submission_env
from sase.env_contracts import (
    SASE_GATE_RUN_ID_ENV,
    SASE_HOST_PATH_SNAPSHOT_ENV,
    SASE_LAUNCH_SCRATCH_KEY_ENV,
)


def test_scrub_agent_identity_env_removes_complete_identity_family() -> None:
    env = {
        "SASE_AGENT": "1",
        "SASE_AGENT_NAME": "worker",
        "SASE_AGENT_PLANNED_NAME": "worker",
        "SASE_AGENT_AUTO_APPROVE": "1",
        "SASE_AGENTISH": "keep",
        "SASE_CHOP_NAME": "keep",
        "OTHER": "keep",
    }

    scrub_agent_identity_env(env)

    assert env == {
        "SASE_AGENTISH": "keep",
        "SASE_CHOP_NAME": "keep",
        "OTHER": "keep",
    }


def test_scrub_agent_identity_env_drops_the_provider_sync_ceiling() -> None:
    env = {
        "SASE_AGENT": "1",
        "SASE_PROVIDER_SYNC_CEILING_SECONDS": "600",
        # An exact-key pop: the teardown grace variable must survive.
        "SASE_PROVIDER_TEARDOWN_GRACE_SECONDS": "120",
        "OTHER": "keep",
    }

    scrub_agent_identity_env(env)

    assert env == {
        "SASE_PROVIDER_TEARDOWN_GRACE_SECONDS": "120",
        "OTHER": "keep",
    }


def test_scrub_agent_identity_env_drops_the_provider_soft_ceiling() -> None:
    env = {
        "SASE_AGENT": "1",
        "SASE_PROVIDER_SYNC_SOFT_CEILING_SECONDS": "1200",
        # An exact-key pop: the teardown grace variable must survive.
        "SASE_PROVIDER_TEARDOWN_GRACE_SECONDS": "120",
        "OTHER": "keep",
    }

    scrub_agent_identity_env(env)

    assert env == {
        "SASE_PROVIDER_TEARDOWN_GRACE_SECONDS": "120",
        "OTHER": "keep",
    }


def test_scrub_chop_context_env_removes_only_chop_family() -> None:
    env = {
        "SASE_CHOP_NAME": "workflow_checks",
        "SASE_CHOP_RUN_ID": "run-1",
        "SASE_JOB_NAME": "workflow_checks",
        "SASE_JOB_RUN_ID": "run-1",
        "SASE_CHOPPER": "keep",
        "SASE_AGENT_NAME": "keep",
    }

    scrub_chop_context_env(env)

    assert env == {
        "SASE_CHOPPER": "keep",
        "SASE_AGENT_NAME": "keep",
    }


def test_followup_spawn_keeps_bead_association_env() -> None:
    """Plan agent-session follow-ups retain the phase/epic attribution variables."""
    env = {
        "SASE_AGENT": "1",
        "SASE_AGENT_NAME": "sase-7z.5--plan",
        "SASE_PHASE_BEAD_ID": "sase-7z.5",
        "SASE_EPIC_BEAD_ID": "sase-7z",
    }

    _remove_inherited_agent_identity_env(env)

    assert env == {
        "SASE_PHASE_BEAD_ID": "sase-7z.5",
        "SASE_EPIC_BEAD_ID": "sase-7z",
    }


def test_scrub_executor_ownership_env_removes_tool_monitor_proc() -> None:
    env = {
        "SASE_TOOL_RUN_ID": "run-1",
        "SASE_TOOL_RUN_AGENT_CHILD": '["run-1","parent-agent"]',
        "SASE_TOOL_NAME": "check",
        "SASE_TOOL_PROJECT_ROOT": "/repo",
        "SASE_TOOL_RUN_AGENT": "starter",
        "SASE_MONITOR_ID": "mon-1",
        "SASE_MONITOR_ARTIFACTS_DIR": "/artifacts",
        "SASE_PROC_ID": "proc-1",
        "SASE_PROC_LOG_PATH": "/tmp/proc.log",
        "SASE_RECOVERY_CLOSE_TOKEN": "demo-1.4:evt-9",
        "SASE_RECOVERY_REARM_BOOT_ID": "boot-1",
        "SASE_RECOVERY_PROJECT": "demo",
        "SASE_AGENT": "keep",
        "SASE_AGENT_NAME": "keep",
        "OTHER": "keep",
    }

    scrub_executor_ownership_env(env)

    assert env == {
        "SASE_AGENT": "keep",
        "SASE_AGENT_NAME": "keep",
        "OTHER": "keep",
    }


def test_agent_launch_env_never_carries_the_gate_run_marker() -> None:
    """A follow-up or ``sase run`` launch is never itself gate-owned."""
    env = {SASE_GATE_RUN_ID_ENV: "gate-1", "OTHER": "keep"}

    _remove_inherited_executor_ownership_env(env)

    assert env == {"OTHER": "keep"}


def test_mark_gate_run_env_sets_marker_and_drops_launch_scratch_key() -> None:
    env = {SASE_LAUNCH_SCRATCH_KEY_ENV: "creator-key", "OTHER": "keep"}

    mark_gate_run_env(env, "gate-1")

    assert env == {SASE_GATE_RUN_ID_ENV: "gate-1", "OTHER": "keep"}


def test_scrub_proc_operation_sidecar_env_removes_only_the_trio() -> None:
    env = {
        "SASE_PROC_REQUEST_PATH": "/tmp/request.json",
        "SASE_PROC_RESULT_PATH": "/tmp/result.json",
        "SASE_PROC_OPERATION": "gate.answer",
        "SASE_PROC_ID": "proc-1",
        "SASE_PROC_LOG_PATH": "/tmp/proc.log",
        "SASE_PROC_SESSION_ID": "session-1",
        "SASE_PROC_OTHER": "keep",
        "OTHER": "keep",
    }

    scrub_proc_operation_sidecar_env(env)

    assert env == {
        "SASE_PROC_ID": "proc-1",
        "SASE_PROC_LOG_PATH": "/tmp/proc.log",
        "SASE_PROC_SESSION_ID": "session-1",
        "SASE_PROC_OTHER": "keep",
        "OTHER": "keep",
    }


def test_path_snapshot_survives_agent_shell_environment_scrubbers() -> None:
    scrubbers = (
        scrub_agent_identity_env,
        scrub_chop_context_env,
        scrub_proc_operation_env,
        scrub_executor_ownership_env,
    )

    for scrub in scrubbers:
        env = {
            SASE_HOST_PATH_SNAPSHOT_ENV: "/host/bin:/usr/bin",
            "SASE_AGENT_NAME": "worker",
            "SASE_CHOP_NAME": "workflow",
            "SASE_PROC_ID": "proc-1",
            "SASE_TOOL_RUN_ID": "run-1",
            "SASE_MONITOR_ID": "monitor-1",
        }

        scrub(env)

        assert env[SASE_HOST_PATH_SNAPSHOT_ENV] == "/host/bin:/usr/bin"


def test_launch_spawn_drops_inherited_executor_ownership_env() -> None:
    """A spawned agent is a new ownership root (fake agent launch)."""
    env = {
        "SASE_TOOL_RUN_ID": "run-1",
        "SASE_TOOL_RUN_AGENT_CHILD": '["run-1","parent-agent"]',
        "SASE_TOOL_NAME": "check",
        "SASE_MONITOR_ID": "mon-1",
        "SASE_MONITOR_ARTIFACTS_DIR": "/artifacts",
        "SASE_PROC_ID": "proc-1",
        "SASE_AGENT_NAME": "parent-agent",
        "OTHER": "keep",
    }

    _remove_inherited_executor_ownership_env(env)

    assert env == {"SASE_AGENT_NAME": "parent-agent", "OTHER": "keep"}


def test_launch_spawn_drops_ambient_sase_plan_env() -> None:
    env = {
        "SASE_PLAN": "sdd/plans/202607/done.md",
        "SASE_PLANNER": "keep",
        "OTHER": "keep",
    }

    _remove_inherited_sase_plan_env(env)

    assert env == {
        "SASE_PLANNER": "keep",
        "OTHER": "keep",
    }


def test_launch_spawn_drops_ambient_submission_stamp() -> None:
    env = {
        "SASE_LAUNCH_SUBMITTED_AT": "2026-01-01T12:00:00Z",
        "OTHER": "keep",
    }

    _remove_inherited_launch_submission_env(env)

    assert env == {"OTHER": "keep"}
