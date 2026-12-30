"""Monitor-start and fallback-proc coverage for approved-epic launch."""

from __future__ import annotations

import dataclasses
import json
import shlex
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.bead.epic_launch import (
    _created_status_for_plan,
    build_epic_launch_argv,
    start_epic_launch_monitor,
)
from sase.dev_update.code_swap_lock import (
    guarded_exec_argv,
    logical_argv_from_guarded_exec,
)
from sase.macro.directive_edit import PromptWaitDirective

from .epic_launch_test_helpers import fake_lease, start_epic_launch_monitor_request
from tests.plan_validation_helpers import VALID_LEGEND_PLAN


def test_legend_launch_uses_legend_created_stop_status(tmp_path: Path) -> None:
    plan = tmp_path / "legend.md"
    plan.write_text(VALID_LEGEND_PLAN, encoding="utf-8")

    assert _created_status_for_plan(plan) == "LEGEND CREATED"


def test_start_epic_launch_monitor_uses_legend_statuses_for_legend_plan(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "platform_program.md"
    plan.write_text(VALID_LEGEND_PLAN, encoding="utf-8")
    monitor = SimpleNamespace(monitor_id="m7k2leg")
    lease = fake_lease(tmp_path)
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch(
            "sase.workspace_provider.lease.acquire_operational_lease",
            return_value=lease,
        ),
        patch("sase.workspace_provider.lease.release_operational_lease"),
        patch(
            "sase.monitor.start.start_monitor",
            return_value=monitor,
        ) as start_monitor,
    ):
        submitted = start_epic_launch_monitor(
            plan,
            project="sase",
            host_action_data={"agent_name": "planner"},
            artifacts_dir=tmp_path / "artifacts",
            cl_name="demo",
            origin="ace",
        )

    assert submitted is monitor
    request = start_monitor.call_args.args[0]
    assert request.label == "Legend launch · platform_program"
    assert request.reason == "Launch the approved legend from platform_program.md"
    assert request.start_status == "LEGEND APPROVED"
    assert request.stop_status == "LEGEND CREATED"


def test_start_epic_launch_monitor_starts_literal_monitor_command(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "auth rewrite.md"
    monitor = SimpleNamespace(monitor_id="m7k2xyz")
    lease = fake_lease(tmp_path)
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch(
            "sase.workspace_provider.lease.acquire_operational_lease",
            return_value=lease,
        ) as acquire,
        patch("sase.workspace_provider.lease.release_operational_lease") as release,
        patch(
            "sase.monitor.start.start_monitor",
            return_value=monitor,
        ) as start_monitor,
    ):
        submitted = start_epic_launch_monitor(
            plan,
            project="sase",
            host_action_data={"agent_name": "planner"},
            artifacts_dir=tmp_path / "artifacts",
            cl_name="demo",
            origin="telegram",
        )

    assert submitted is monitor
    acquire.assert_called_once_with(
        "sase",
        workflow="epic-launch",
        holder="planner",
        cl_name="demo",
    )
    release.assert_not_called()
    request = start_monitor.call_args.args[0]
    logical = build_epic_launch_argv(
        plan,
        artifacts_dir=tmp_path / "artifacts",
        cl_name="demo",
    )
    assert request.command == shlex.join(logical)
    assert list(request.execution_argv) == guarded_exec_argv(logical)
    assert logical_argv_from_guarded_exec(list(request.execution_argv)) == logical
    assert request.cwd == str(lease.checkout_dir)
    assert request.project_name == "sase"
    assert request.lane == "planner"
    assert request.label == "Epic launch · auth rewrite"
    assert request.reason == "Launch the approved epic from auth rewrite.md"
    assert request.next_action is None
    assert request.start_status == "EPIC APPROVED"
    assert request.stop_status == "EPIC CREATED"
    assert request.timeout_seconds == 4 * 60 * 60
    assert request.inherit_lane_workspace_claim is False
    assert request.transfer_claim_from_pid == lease.claim_pid
    assert request.queue_weight_override == 0.0


def test_start_epic_launch_monitor_forwards_wait_spec_into_argv(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "auth rewrite.md"
    monitor = SimpleNamespace(monitor_id="m7k2xyz")
    lease = fake_lease(tmp_path)
    wait_spec = PromptWaitDirective(agents=("sase-s7.2",), beads=("sase-64.3",))
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch(
            "sase.workspace_provider.lease.acquire_operational_lease",
            return_value=lease,
        ),
        patch("sase.workspace_provider.lease.release_operational_lease"),
        patch(
            "sase.monitor.start.start_monitor",
            return_value=monitor,
        ) as start_monitor,
    ):
        start_epic_launch_monitor(
            plan,
            project="sase",
            host_action_data={"agent_name": "planner"},
            artifacts_dir=tmp_path / "artifacts",
            cl_name="demo",
            wait_spec=wait_spec,
        )

    request = start_monitor.call_args.args[0]
    logical = build_epic_launch_argv(
        plan,
        artifacts_dir=tmp_path / "artifacts",
        cl_name="demo",
        wait_spec=wait_spec,
    )
    assert logical[-2:] == ["--wait", "sase-s7.2,bead=sase-64.3"]
    assert request.command == shlex.join(logical)
    assert list(request.execution_argv) == guarded_exec_argv(logical)
    assert logical_argv_from_guarded_exec(list(request.execution_argv)) == logical


def test_start_epic_launch_monitor_forwards_capacity_and_records_resume_argv(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "auth rewrite.md"
    artifacts = tmp_path / "artifacts"
    monitor = SimpleNamespace(monitor_id="m7k2xyz")
    lease = fake_lease(tmp_path)
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch(
            "sase.workspace_provider.lease.acquire_operational_lease",
            return_value=lease,
        ),
        patch("sase.workspace_provider.lease.release_operational_lease"),
        patch(
            "sase.monitor.start.start_monitor",
            return_value=monitor,
        ) as start_monitor,
    ):
        start_epic_launch_monitor(
            plan,
            project="sase",
            host_action_data={"agent_name": "planner"},
            artifacts_dir=artifacts,
            capacity=1,
            weight=0.25,
            cl_name="demo",
        )

    request = start_monitor.call_args.args[0]
    logical = build_epic_launch_argv(
        plan,
        artifacts_dir=artifacts,
        capacity=1,
        weight=0.25,
        cl_name="demo",
    )
    assert request.command == shlex.join(logical)
    assert list(request.execution_argv) == guarded_exec_argv(logical)
    recorded = json.loads((artifacts / "epic_launch_argv.json").read_text())
    assert recorded["argv"] == logical
    assert logical[logical.index("--weight") + 1] == "0.25"
    assert request.queue_weight_override == 0


def test_start_epic_launch_monitor_uses_clan_member_name_as_lane(
    tmp_path: Path,
) -> None:
    request = start_epic_launch_monitor_request(
        tmp_path,
        agent_meta={"name": "sase-m6.6", "agent_clan": "sase-m6"},
    )

    assert request.lane == "sase-m6.6"


def test_start_epic_launch_monitor_treats_legacy_parallel_family_as_clan(
    tmp_path: Path,
) -> None:
    request = start_epic_launch_monitor_request(
        tmp_path,
        agent_meta={
            "name": "sase-m6.6",
            # legacy agent-family spelling: pre-rename parallel marker.
            "agent_family": "sase-m6",
            "agent_family_parallel": True,
        },
    )

    assert request.lane == "sase-m6.6"


def test_start_epic_launch_monitor_uses_explicit_agent_session_lane(
    tmp_path: Path,
) -> None:
    request = start_epic_launch_monitor_request(
        tmp_path,
        agent_meta={"name": "auth--plan", "agent_session": "auth"},
    )

    assert request.lane == "auth"


@pytest.mark.parametrize("name", ["sase-m6.6", "sase-m6.6--plan"])
def test_start_epic_launch_monitor_parses_name_when_group_metadata_is_absent(
    tmp_path: Path,
    name: str,
) -> None:
    request = start_epic_launch_monitor_request(
        tmp_path,
        agent_meta={"name": name},
    )

    assert request.lane == "sase-m6.6"


def test_start_epic_launch_monitor_falls_back_to_leased_proc_when_lane_missing(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "auth rewrite.md"
    task = SimpleNamespace(
        task_id="k7m2xyz",
        kind="command",
        session_id=None,
    )
    lease = fake_lease(tmp_path)
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch(
            "sase.workspace_provider.lease.acquire_operational_lease",
            return_value=lease,
        ) as acquire,
        patch("sase.workspace_provider.lease.release_operational_lease") as release,
        patch(
            "sase.workspace_provider.lease.submit_via_lease",
            return_value=task,
        ) as submit_via_lease,
    ):
        submitted = start_epic_launch_monitor(
            plan,
            project="sase",
            artifacts_dir=tmp_path / "artifacts",
            cl_name="demo",
            origin="telegram",
        )

    assert submitted is task
    release.assert_not_called()
    acquire.assert_called_once_with(
        "sase",
        workflow="epic-launch",
        holder="epic-launch",
        cl_name="demo",
    )
    request = submit_via_lease.call_args.args[0]
    logical = build_epic_launch_argv(
        plan,
        artifacts_dir=tmp_path / "artifacts",
        cl_name="demo",
    )
    assert list(request.command) == logical
    assert list(request.argv) == guarded_exec_argv(logical)
    assert logical_argv_from_guarded_exec(list(request.argv)) == logical
    assert request.label == "Epic launch · auth rewrite"
    assert request.cwd == str(lease.checkout_dir)
    assert request.origin == "telegram"
    assert request.project == "sase"
    assert request.cl_name == "demo"
    assert request.session_id is None
    assert sorted(request.tags) == ["epic", "launch"]
    assert submit_via_lease.call_args.args[1] is lease
    # The leased-workspace proc fallback carries no queue-weight metadata at
    # all: ordinary procs are outside the agent capacity budget, so
    # ``ProcSubmitRequest`` has no ``queue_weight*`` field to populate.
    assert not any(
        f.name.startswith("queue_weight") for f in dataclasses.fields(request)
    )


def test_start_epic_launch_monitor_fallback_deduplicates_active_resolved_plan(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "plans" / "epic.md"
    existing = SimpleNamespace(
        task_id="existing",
        command=["sase", "bead", "work", "plans/epic.md", "--yes-to-all"],
        cwd=str(tmp_path),
        tags=["epic", "launch"],
    )
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[existing]) as read_tasks,
        patch("sase.workspace_provider.lease.acquire_operational_lease") as acquire,
    ):
        submitted = start_epic_launch_monitor(plan, project="sase")

    assert submitted is existing
    read_tasks.assert_called_once()
    assert read_tasks.call_args.kwargs["status"] == frozenset(
        {"pending", "running", "settling"}
    )
    assert read_tasks.call_args.kwargs["kind"] == {"command", "detached"}
    acquire.assert_not_called()


def test_start_epic_launch_monitor_fallback_deduplicates_wait_carrying_argv(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "plans" / "epic.md"
    existing = SimpleNamespace(
        task_id="existing",
        command=[
            "sase",
            "bead",
            "work",
            "plans/epic.md",
            "--yes-to-all",
            "--wait",
            "sase-s7.2",
        ],
        cwd=str(tmp_path),
        tags=["epic", "launch"],
    )
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[existing]),
        patch("sase.workspace_provider.lease.acquire_operational_lease") as acquire,
    ):
        submitted = start_epic_launch_monitor(plan, project="sase")

    assert submitted is existing
    acquire.assert_not_called()


def test_start_epic_launch_monitor_fallback_deduplicates_guarded_argv(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "plans" / "epic.md"
    existing = SimpleNamespace(
        task_id="existing",
        command=guarded_exec_argv(
            ["sase", "bead", "work", "plans/epic.md", "--yes-to-all"]
        ),
        cwd=str(tmp_path),
        tags=["epic", "launch"],
    )
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[existing]),
        patch("sase.workspace_provider.lease.acquire_operational_lease") as acquire,
    ):
        submitted = start_epic_launch_monitor(plan, project="sase")

    assert submitted is existing
    acquire.assert_not_called()
