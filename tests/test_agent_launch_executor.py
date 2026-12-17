"""Tests for the shared agent launch executor."""

from __future__ import annotations

import dataclasses
import os
from unittest.mock import patch

import pytest

from sase.agent.launch_executor import (
    LaunchExecutionContext,
    LaunchNameReservationEvidence,
    LaunchSpawnRequest,
    execute_launch_plan,
)
from sase.agent.launcher import AgentLaunchResult
from sase.core.agent_launch_facade import plan_fake_fanout


def _result_for(request: LaunchSpawnRequest) -> AgentLaunchResult:
    return AgentLaunchResult(
        pid=123,
        workspace_num=request.workspace_num,
        workspace_dir=request.workspace_dir,
        output_path="/tmp/out",
        project_file=request.project_file,
        project_name=request.project_name,
        workflow_name=request.workflow_name,
        cl_name=request.cl_name,
        timestamp=request.timestamp,
    )


def test_execute_single_launch_plan_uses_preallocated_context_and_timestamp() -> None:
    requests: list[LaunchSpawnRequest] = []

    execution = execute_launch_plan(
        plan_fake_fanout("single", ["do work"]),
        LaunchExecutionContext(
            cl_name="change",
            project_file="/project.sase",
            project_name="project",
            update_target="p4head",
            history_sort_key="change",
            workspace_num=7,
            workspace_dir="/workspace/7",
            use_preallocated_workspace=True,
        ),
        spawn=lambda request: requests.append(request) or _result_for(request),
        base_timestamp="ts",
    )

    assert execution.launched_count == 1
    assert execution.results[0].timestamp == "ts"
    assert requests[0].as_spawn_kwargs() == {
        "cl_name": "change",
        "project_file": "/project.sase",
        "workspace_dir": "/workspace/7",
        "workspace_num": 7,
        "workflow_name": "ace(run)-ts",
        "prompt": "do work",
        "timestamp": "ts",
        "update_target": "p4head",
        "project_name": "project",
        "history_sort_key": "change",
        "is_home_mode": False,
        "vcs_ref": None,
        "deferred_workspace": False,
        "local_macros_file": None,
        "extra_env": None,
        "retry_transfer_from_pid": None,
    }


def test_execute_fanout_plan_allocates_workspace_per_slot_and_merges_env() -> None:
    plan = plan_fake_fanout("model", ["%model:a p", "%model:b p"])
    plan = dataclasses.replace(
        plan,
        slots=[
            dataclasses.replace(plan.slots[0], timestamp="260501_120000"),
            dataclasses.replace(plan.slots[1], timestamp="260501_120001"),
        ],
    )
    requests: list[LaunchSpawnRequest] = []
    executed: list[str] = []

    with (
        patch(
            "sase.running_field.claim_next_axe_workspace",
            side_effect=[10, 11],
        ),
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            side_effect=[("/workspace/10", None), ("/workspace/11", None)],
        ),
    ):
        execution = execute_launch_plan(
            plan,
            LaunchExecutionContext(
                cl_name="change",
                project_file="/project.sase",
                project_name="project",
                vcs_ref=("git", "change"),
            ),
            spawn=lambda request: requests.append(request) or _result_for(request),
            extra_env={"BASE": "1"},
            slot_extra_env=lambda slot: {"SLOT": str(slot.slot_index)},
            on_slot_executed=lambda record: executed.append(record.request.timestamp),
        )

    assert execution.launched_count == 2
    assert [request.workspace_num for request in requests] == [10, 11]
    assert [request.workspace_dir for request in requests] == [
        "/workspace/10",
        "/workspace/11",
    ]
    assert [request.extra_env for request in requests] == [
        {"BASE": "1", "SLOT": "0"},
        {"BASE": "1", "SLOT": "1"},
    ]


def test_stop_before_first_slot_pauses_without_spawning() -> None:
    spawned: list[LaunchSpawnRequest] = []
    before: list[LaunchSpawnRequest] = []
    execution = execute_launch_plan(
        plan_fake_fanout("single", ["do work"]),
        LaunchExecutionContext(
            cl_name="change",
            project_file="/project.sase",
            project_name="project",
        ),
        spawn=lambda request: spawned.append(request) or _result_for(request),
        before_spawn=lambda _slot, request: before.append(request),
        stop_requested=lambda: True,
    )

    assert execution.paused is True
    assert execution.records == []
    assert spawned == []
    assert before == []


def test_stop_between_slots_finishes_current_spawn_and_reports_progress() -> None:
    plan = plan_fake_fanout("model", ["first", "second"])
    spawned: list[LaunchSpawnRequest] = []
    order: list[tuple[str, int]] = []
    stop_checks = iter([False, False, True])

    with (
        patch("sase.running_field.claim_next_axe_workspace", return_value=10),
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/workspace/10", None),
        ),
    ):
        execution = execute_launch_plan(
            plan,
            LaunchExecutionContext(
                cl_name="change",
                project_file="/project.sase",
                project_name="project",
            ),
            spawn=lambda request: (
                spawned.append(request),
                _result_for(request),
            )[1],
            before_spawn=lambda slot, _request: order.append(
                ("before", int(slot.slot_index))
            ),
            on_slot_executed=lambda record: order.append(
                ("recorded", int(record.slot.slot_index))
            ),
            stop_requested=lambda: next(stop_checks),
        )

    assert execution.paused is True
    assert [record.slot.slot_index for record in execution.records] == [0]
    assert [request.prompt for request in spawned] == ["first"]
    assert order == [("before", 0), ("recorded", 0)]


def test_stop_after_last_slot_does_not_mark_batch_paused() -> None:
    plan = plan_fake_fanout("model", ["first", "second"])
    requests: list[LaunchSpawnRequest] = []
    executed: list[int] = []
    with (
        patch(
            "sase.running_field.claim_next_axe_workspace",
            side_effect=[10, 11],
        ),
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            side_effect=[("/workspace/10", None), ("/workspace/11", None)],
        ),
    ):
        execution = execute_launch_plan(
            plan,
            LaunchExecutionContext(
                cl_name="change",
                project_file="/project.sase",
                project_name="project",
            ),
            spawn=lambda request: requests.append(request) or _result_for(request),
            on_slot_executed=lambda record: executed.append(record.slot.slot_index),
            stop_requested=lambda: False,
        )

    assert execution.paused is False
    assert execution.launched_count == 2
    # Pre-claimed slot is transferred to the spawned child via the
    # transfer_from_pid mechanism; ensure both slots carry it.
    parent_pid = os.getpid()
    assert [request.transfer_from_pid for request in requests] == [
        parent_pid,
        parent_pid,
    ]
    assert executed == [0, 1]


def test_execute_launch_plan_uses_matching_reservation_evidence_for_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = plan_fake_fanout("single", ["%id:worker\nDo work"])
    evidence = LaunchNameReservationEvidence(
        agent_name="worker",
        artifacts_dir="/artifacts/run0",
        request_id="reservation-1",
    )
    requests: list[LaunchSpawnRequest] = []
    preflighted: list[list[str]] = []

    monkeypatch.setattr(
        "sase.agent.launch_validation.validate_launch_name_requests",
        lambda *_args, **_kwargs: pytest.fail(
            "matching reservation evidence should skip full validation"
        ),
    )
    monkeypatch.setattr(
        "sase.agent.launch_validation.preflight_launch_name_requests",
        lambda prompts, **_kwargs: preflighted.append(list(prompts)),
    )

    execution = execute_launch_plan(
        plan,
        LaunchExecutionContext(
            cl_name="change",
            project_file="/project.sase",
            project_name="project",
            workspace_num=7,
            workspace_dir="/workspace/7",
            use_preallocated_workspace=True,
        ),
        spawn=lambda request: requests.append(request) or _result_for(request),
        base_timestamp="ts",
        slot_name_reservation=lambda _slot: evidence,
    )

    assert execution.launched_count == 1
    assert preflighted == [["%id:worker\nDo work"]]
    assert requests[0].name_reservation == evidence


def test_workspace_claim_failure_retries_with_new_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.running_field import WorkspaceClaimError

    plan = plan_fake_fanout("single", ["do work"])
    requests: list[LaunchSpawnRequest] = []
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_ALLOCATION_MAX_RETRIES", "2")

    def _spawn(request: LaunchSpawnRequest) -> AgentLaunchResult:
        requests.append(request)
        if len(requests) == 1:
            raise WorkspaceClaimError(
                "Failed to claim workspace #100: workspace #100 is already claimed",
                workspace_num=100,
            )
        return _result_for(request)

    released: list[tuple[int, str | None]] = []
    with (
        patch(
            "sase.running_field.claim_next_axe_workspace",
            side_effect=[100, 101],
        ) as first_ws,
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            side_effect=[("/workspace/100", None), ("/workspace/101", None)],
        ) as ws_dir,
        patch(
            "sase.running_field.release_workspace",
            side_effect=lambda pf, n, wf, cl: released.append((n, cl)),
        ) as release,
    ):
        execution = execute_launch_plan(
            plan,
            LaunchExecutionContext(
                cl_name="change",
                project_file="/project.sase",
                project_name="project",
                vcs_ref=("gh", "change"),
            ),
            spawn=_spawn,
            base_timestamp="ts",
        )

    assert execution.results[0].workspace_num == 101
    assert [request.workspace_num for request in requests] == [100, 101]
    assert [request.transfer_from_pid for request in requests] == [
        os.getpid(),
        os.getpid(),
    ]
    assert first_ws.call_count == 2
    assert ws_dir.call_count == 2
    # Workspace #100 must be released after the failed spawn attempt so the
    # slot doesn't leak across the retry boundary.
    assert release.call_count == 1
    assert released == [(100, "change")]


def test_workspace_claim_retry_exhaustion_raises_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.running_field import WorkspaceClaimError

    monkeypatch.setenv("SASE_AGENT_WORKSPACE_ALLOCATION_MAX_RETRIES", "1")

    with (
        patch(
            "sase.running_field.claim_next_axe_workspace",
            side_effect=[100, 101],
        ),
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            side_effect=[("/workspace/100", None), ("/workspace/101", None)],
        ),
        patch("sase.running_field.release_workspace"),
    ):
        with pytest.raises(
            WorkspaceClaimError,
            match=(
                r"Failed to claim an available workspace for project/change "
                r"after 2 attempts"
            ),
        ):
            execute_launch_plan(
                plan_fake_fanout("single", ["do work"]),
                LaunchExecutionContext(
                    cl_name="change",
                    project_file="/project.sase",
                    project_name="project",
                ),
                spawn=lambda _request: (_ for _ in ()).throw(
                    WorkspaceClaimError(
                        "Failed to claim workspace #100: race lost",
                        workspace_num=100,
                    )
                ),
                base_timestamp="ts",
            )


@pytest.mark.parametrize(
    ("context", "expected_workspace_num", "expected_workspace_dir"),
    [
        (
            LaunchExecutionContext(
                cl_name="change",
                project_file="/project.sase",
                project_name="project",
                workspace_num=7,
                workspace_dir="/workspace/7",
                use_preallocated_workspace=True,
            ),
            7,
            "/workspace/7",
        ),
        (
            LaunchExecutionContext(
                cl_name="home",
                project_file="/home.sase",
                project_name="home",
                is_home_mode=True,
                workspace_num=0,
                workspace_dir="/home/user",
            ),
            0,
            "/home/user",
        ),
        (
            LaunchExecutionContext(
                cl_name="change",
                project_file="/project.sase",
                project_name="project",
                deferred_workspace=True,
            ),
            0,
            "/workspace/main",
        ),
    ],
)
def test_fixed_workspace_modes_do_not_retry_claim_failures(
    context: LaunchExecutionContext,
    expected_workspace_num: int,
    expected_workspace_dir: str,
) -> None:
    requests: list[LaunchSpawnRequest] = []

    def _spawn(request: LaunchSpawnRequest) -> AgentLaunchResult:
        requests.append(request)
        raise RuntimeError(f"Failed to claim workspace #{request.workspace_num}")

    with (
        patch("sase.running_field.get_first_available_axe_workspace") as first_ws,
        patch(
            "sase.running_field.get_workspace_directory",
            return_value="/workspace/main",
        ),
    ):
        with pytest.raises(RuntimeError, match="Failed to claim workspace #"):
            execute_launch_plan(
                plan_fake_fanout("single", ["do work"]),
                context,
                spawn=_spawn,
                base_timestamp="ts",
            )

    assert len(requests) == 1
    assert requests[0].workspace_num == expected_workspace_num
    assert requests[0].workspace_dir == expected_workspace_dir
    first_ws.assert_not_called()


def test_pinned_with_opt_in_relocates_to_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.running_field import WorkspaceClaimError

    plan = plan_fake_fanout("single", ["do work"])
    requests: list[LaunchSpawnRequest] = []
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_ALLOCATION_MAX_RETRIES", "5")

    def _spawn(request: LaunchSpawnRequest) -> AgentLaunchResult:
        requests.append(request)
        if len(requests) == 1:
            raise WorkspaceClaimError("claimed", workspace_num=11)
        return _result_for(request)

    with (
        patch(
            "sase.running_field.claim_next_axe_workspace", return_value=13
        ) as claim_next,
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/workspace/13", None),
        ),
        patch(
            "sase.running_field.describe_workspace_occupant",
            return_value="other (pid 1, live, workflow w)",
        ),
        patch("sase.agent.launch_executor_workspace.time.sleep") as sleep,
    ):
        execution = execute_launch_plan(
            plan,
            LaunchExecutionContext(
                cl_name="change",
                project_file="/project.sase",
                project_name="project",
                workspace_num=11,
                workspace_dir="/workspace/11",
                use_preallocated_workspace=True,
            ),
            spawn=_spawn,
            extra_env={"SASE_AGENT_PINNED_WORKSPACE_FALLBACK": "pool"},
            base_timestamp="ts",
        )
    assert claim_next.call_count == 1
    assert [r.workspace_num for r in requests] == [11, 13]
    sleep.assert_not_called()
    result = execution.results[0]
    assert result.workspace_num == 13
    assert result.workspace_relocation is not None
    assert "pinned workspace #11" in result.workspace_relocation
    assert "#13" in result.workspace_relocation


def test_pinned_without_opt_in_names_occupant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.running_field import WorkspaceClaimError

    monkeypatch.setenv("SASE_AGENT_WORKSPACE_ALLOCATION_MAX_RETRIES", "1")
    with (
        patch(
            "sase.running_field.describe_workspace_occupant",
            return_value="other (pid 1, live, workflow w)",
        ),
        patch("sase.agent.launch_executor_workspace.time.sleep"),
    ):
        with pytest.raises(WorkspaceClaimError, match="already claimed by"):
            execute_launch_plan(
                plan_fake_fanout("single", ["do work"]),
                LaunchExecutionContext(
                    cl_name="change",
                    project_file="/project.sase",
                    project_name="project",
                    workspace_num=11,
                    workspace_dir="/workspace/11",
                    use_preallocated_workspace=True,
                ),
                spawn=lambda request: (_ for _ in ()).throw(
                    WorkspaceClaimError("claimed", workspace_num=11)
                ),
                base_timestamp="ts",
            )


def test_pinned_quarantine_relocates_when_pool_fallback_is_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.running_field import WorkspaceClaimError

    requests: list[LaunchSpawnRequest] = []
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_ALLOCATION_MAX_RETRIES", "1")
    with (
        patch(
            "sase.workspace_provider.slot_refusal.raise_if_workspace_quarantined",
            side_effect=WorkspaceClaimError("quarantined", workspace_num=11),
        ),
        patch("sase.running_field.claim_next_axe_workspace", return_value=13),
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/workspace/13", None),
        ),
    ):
        execution = execute_launch_plan(
            plan_fake_fanout("single", ["do work"]),
            LaunchExecutionContext(
                cl_name="change",
                project_file="/project.sase",
                project_name="project",
                workspace_num=11,
                workspace_dir="/workspace/11",
                use_preallocated_workspace=True,
            ),
            spawn=lambda request: requests.append(request) or _result_for(request),
            extra_env={"SASE_AGENT_PINNED_WORKSPACE_FALLBACK": "pool"},
            base_timestamp="ts",
        )

    assert [request.workspace_num for request in requests] == [13]
    assert execution.results[0].workspace_relocation is not None
    assert "quarantine" in execution.results[0].workspace_relocation


def test_pinned_quarantine_still_raises_without_pool_fallback() -> None:
    from sase.running_field import WorkspaceClaimError

    with patch(
        "sase.workspace_provider.slot_refusal.raise_if_workspace_quarantined",
        side_effect=WorkspaceClaimError("quarantined", workspace_num=11),
    ):
        with pytest.raises(WorkspaceClaimError, match="quarantined"):
            execute_launch_plan(
                plan_fake_fanout("single", ["do work"]),
                LaunchExecutionContext(
                    cl_name="change",
                    project_file="/project.sase",
                    project_name="project",
                    workspace_num=11,
                    workspace_dir="/workspace/11",
                    use_preallocated_workspace=True,
                ),
                spawn=lambda request: _result_for(request),
                base_timestamp="ts",
            )


def test_deferred_pinned_launch_forwards_pool_fallback_flag() -> None:
    requests: list[LaunchSpawnRequest] = []
    execution = execute_launch_plan(
        plan_fake_fanout("single", ["do work"]),
        LaunchExecutionContext(
            cl_name="change",
            project_file="/project.sase",
            project_name="project",
            workspace_num=11,
            workspace_dir="/workspace/11",
            use_preallocated_workspace=True,
            deferred_workspace=True,
        ),
        spawn=lambda request: requests.append(request) or _result_for(request),
        extra_env={"SASE_AGENT_PINNED_WORKSPACE_FALLBACK": "pool"},
        base_timestamp="ts",
    )

    assert execution.launched_count == 1
    assert requests[0].extra_env == {"SASE_AGENT_PINNED_WORKSPACE_FALLBACK": "pool"}


def test_pinned_fallback_env_explicit_override_and_os_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.launch_executor_workspace import (
        is_pinned_workspace_fallback_requested,
    )

    monkeypatch.setenv("SASE_AGENT_PINNED_WORKSPACE_FALLBACK", "pool")
    assert is_pinned_workspace_fallback_requested({}) is True
    assert (
        is_pinned_workspace_fallback_requested(
            {"SASE_AGENT_PINNED_WORKSPACE_FALLBACK": ""}
        )
        is False
    )
