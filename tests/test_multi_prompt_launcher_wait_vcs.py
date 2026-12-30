"""Tests for multi-prompt wait rewriting and VCS metadata."""

import json
import os
import re
from unittest.mock import MagicMock, patch

from sase.agent.batch_predecessor import SASE_AGENT_PREDECESSOR_CONTEXT_ENV
from sase.agent.multi_prompt_launcher import launch_multi_prompt_agents
from sase.macro.models import Macro


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101])
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None)],
)
def test_launch_multi_prompt_rewrites_bare_wait_to_explicit_previous_name(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Known explicit predecessor names avoid parent-side naming polling."""
    mock_spawn.return_value = MagicMock(pid=1)

    launch_multi_prompt_agents(
        segments=["%id:builder\nBuild", "%wait\nReview"],
        local_macros={},
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
    )

    assert mock_wait.call_count == 0
    assert mock_create_artifacts.call_count == 0
    assert mock_spawn.call_args_list[1].kwargs["prompt"] == "%wait:builder\nReview"


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch("sase.agent.names.get_reserved_agent_names", return_value=set())
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101])
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None)],
)
def test_launch_multi_prompt_plans_auto_name_for_bare_wait_predecessor(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_reserved_names: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Auto-named predecessors are declared by env and used in bare waits."""
    mock_spawn.return_value = MagicMock(pid=1)

    launch_multi_prompt_agents(
        segments=["Build", "%wait\nReview"],
        local_macros={},
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
    )

    assert mock_wait.call_count == 0
    assert mock_create_artifacts.call_count == 0
    assert (
        mock_spawn.call_args_list[0].kwargs["extra_env"]["SASE_AGENT_PLANNED_NAME"]
        == "0"
    )
    assert mock_spawn.call_args_list[1].kwargs["prompt"] == "%wait:0\nReview"


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101])
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None)],
)
def test_launch_multi_prompt_passes_predecessor_context_for_macro_wait(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Macro-introduced waits bind in the runner via predecessor context."""
    mock_spawn.return_value = MagicMock(pid=1)

    launch_multi_prompt_agents(
        segments=["%id:builder\nBuild", "#_review"],
        local_macros={
            "_review": Macro(name="_review", content="%wait( )\nReview"),
        },
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
    )

    second_call = mock_spawn.call_args_list[1]
    context = json.loads(
        second_call.kwargs["extra_env"][SASE_AGENT_PREDECESSOR_CONTEXT_ENV]
    )
    assert second_call.kwargs["prompt"] == "#_review"
    assert context["schema_version"] == 1
    assert context["project_name"] == "test"
    assert context["timestamp"] == "260501_120000"
    assert context["artifact_dir"].endswith("20260501120000")
    assert context["name"] == "builder"
    assert mock_wait.call_count == 0
    assert mock_create_artifacts.call_count == 0


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming", return_value=None)
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101])
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None)],
)
def test_launch_multi_prompt_preserves_timeout_predecessor_identity(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Name polling timeout still leaves the next segment an artifact wait."""
    mock_spawn.return_value = MagicMock(pid=1)

    launch_multi_prompt_agents(
        segments=["#_build", "%wait\nReview"],
        local_macros={
            "_build": Macro(name="_build", content="Build"),
        },
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
    )

    second_call = mock_spawn.call_args_list[1]
    context = json.loads(
        second_call.kwargs["extra_env"][SASE_AGENT_PREDECESSOR_CONTEXT_ENV]
    )
    assert second_call.kwargs["prompt"] == "%wait\nReview"
    assert context["project_name"] == "test"
    assert context["timestamp"] == "260501_120000"
    assert context["artifact_dir"].endswith("20260501120000")
    assert "name" not in context or context["name"] is None
    assert mock_wait.call_count == 1


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101])
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/work/sase_100", None), ("/work/sase_101", None)],
)
def test_launch_multi_prompt_derives_vcs_metadata_per_segment(
    mock_ws_dir: MagicMock,
    mock_claim_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Mixed VCS refs get per-segment CL, workspace, and history metadata."""
    from sase.workspace_provider import ResolvedRef

    def _resolve_ref(ref: str, workflow_type: str) -> ResolvedRef:
        assert workflow_type == "git"
        return ResolvedRef(
            project_file="/projects/sase/sase.sase",
            project_name="sase",
            primary_workspace_dir="/work/sase",
            checkout_target=ref,
        )

    mock_spawn.return_value = MagicMock(pid=1)
    mock_wait.return_value = "alpha"

    with (
        patch(
            "sase.workspace_provider.get_ref_patterns",
            return_value={
                "git": re.compile(r"#git(?::([^\s]+)|\(([^)]*)\))"),
            },
        ),
        patch("sase.workspace_provider.resolve_ref", side_effect=_resolve_ref),
        patch("sase.workspace_provider.get_workspace_directory") as provider_ws_dir,
    ):
        launch_multi_prompt_agents(
            segments=[
                "#git:sase #pr:sase_feature\nstart the Patch",
                "#git:sase_feature\ncontinue the work",
                "%wait\n#git:sase_feature\nland the epic",
            ],
            local_macros={},
            cl_name="sase",
            project_file="/projects/sase/sase.sase",
            project_name="sase",
            is_home_mode=False,
            vcs_ref=("git", "sase"),
        )

    calls = mock_spawn.call_args_list
    assert [c.kwargs["cl_name"] for c in calls] == [
        "sase",
        "sase_feature",
        "sase_feature",
    ]
    assert [c.kwargs["history_sort_key"] for c in calls] == [
        "sase",
        "sase_feature",
        "sase_feature",
    ]
    assert [c.kwargs["vcs_ref"] for c in calls] == [
        ("git", "sase"),
        ("git", "sase_feature"),
        ("git", "sase_feature"),
    ]
    assert [c.kwargs["workspace_num"] for c in calls] == [100, 101, 0]
    assert [c.kwargs["workspace_dir"] for c in calls] == [
        "/work/sase_100",
        "/work/sase_101",
        "/work/sase",
    ]
    assert [c.kwargs["deferred_workspace"] for c in calls] == [False, False, True]
    assert [c.kwargs["retry_transfer_from_pid"] for c in calls] == [
        os.getpid(),
        os.getpid(),
        None,
    ]

    assert mock_claim_ws.call_args_list[0].args[0] == "/projects/sase/sase.sase"
    assert mock_claim_ws.call_args_list[1].args[0] == "/projects/sase/sase.sase"
    assert [c.args for c in mock_ws_dir.call_args_list] == [
        (100, "sase"),
        (101, "sase"),
    ]
    provider_ws_dir.assert_not_called()


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch(
    "sase.artifacts.create_artifacts_directory",
    side_effect=["/artifacts/alpha", "/artifacts/beta"],
)
@patch("sase.running_field.claim_next_axe_workspace", return_value=10)
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    return_value=("/work/alpha_10", None),
)
def test_launch_multi_prompt_naming_wait_uses_previous_segment_project(
    mock_ws_dir: MagicMock,
    mock_claim_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Inter-segment naming waits follow each spawned segment's project."""
    from sase.workspace_provider import ResolvedRef

    def _resolve_ref(ref: str, workflow_type: str) -> ResolvedRef:
        assert workflow_type == "git"
        return ResolvedRef(
            project_file=f"/projects/{ref}/{ref}.sase",
            project_name=ref,
            primary_workspace_dir=f"/work/{ref}",
            checkout_target=ref,
        )

    mock_spawn.return_value = MagicMock(pid=1)
    mock_wait.side_effect = ["alpha-agent", "beta-agent"]

    with (
        patch(
            "sase.workspace_provider.get_ref_patterns",
            return_value={
                "git": re.compile(r"#git(?::([^\s]+)|\(([^)]*)\))"),
            },
        ),
        patch("sase.workspace_provider.resolve_ref", side_effect=_resolve_ref),
        patch("sase.workspace_provider.get_workspace_directory") as provider_ws_dir,
    ):
        launch_multi_prompt_agents(
            segments=[
                "#git:alpha first",
                "%wait\n#git:beta second",
                "%wait\n#git:gamma third",
            ],
            local_macros={},
            cl_name="base",
            project_file="/projects/base/base.sase",
            project_name="base",
            is_home_mode=False,
            vcs_ref=None,
        )

    assert [c.kwargs["project_name"] for c in mock_spawn.call_args_list] == [
        "alpha",
        "beta",
        "gamma",
    ]
    assert [c.kwargs["workspace_dir"] for c in mock_spawn.call_args_list] == [
        "/work/alpha_10",
        "/work/beta",
        "/work/gamma",
    ]
    assert [c.kwargs["workspace_num"] for c in mock_spawn.call_args_list] == [
        10,
        0,
        0,
    ]
    assert [c.kwargs["retry_transfer_from_pid"] for c in mock_spawn.call_args_list] == [
        os.getpid(),
        None,
        None,
    ]
    assert [c.kwargs for c in mock_create_artifacts.call_args_list] == [
        {"project_name": "alpha", "timestamp": "260501_120000"},
        {"project_name": "beta", "timestamp": "260501_120001"},
    ]
    assert [c.args for c in mock_create_artifacts.call_args_list] == [
        ("ace-run",),
        ("ace-run",),
    ]
    assert [c.args for c in mock_wait.call_args_list] == [
        ("/artifacts/alpha",),
        ("/artifacts/beta",),
    ]
    assert mock_spawn.call_args_list[1].kwargs["prompt"].startswith("%wait:alpha-agent")
    assert mock_spawn.call_args_list[2].kwargs["prompt"].startswith("%wait:beta-agent")
    mock_claim_ws.assert_called_once()
    assert mock_claim_ws.call_args.args[0] == "/projects/alpha/alpha.sase"
    mock_ws_dir.assert_called_once_with(10, "alpha")
    provider_ws_dir.assert_not_called()


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101])
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None)],
)
def test_launch_multi_prompt_bare_wait_covers_fork_while_fork_keeps_last(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Bare %wait covers every branch; bare #fork resumes only the last one."""
    mock_spawn.return_value = MagicMock(pid=1)

    launch_multi_prompt_agents(
        segments=[
            "%i:ag\n%alt(sec=Build security,perf=Build perf)",
            "%wait\n#fork\nReview",
        ],
        local_macros={},
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
    )

    assert mock_wait.call_count == 0
    third_call = mock_spawn.call_args_list[2]
    assert (
        third_call.kwargs["prompt"] == "%wait(ag.sec, ag.perf)\n#fork:ag.perf\nReview"
    )
    contexts = json.loads(
        third_call.kwargs["extra_env"][SASE_AGENT_PREDECESSOR_CONTEXT_ENV]
    )
    assert [ctx["name"] for ctx in contexts] == ["ag.sec", "ag.perf"]


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101, 102])
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None), ("/ws3", None)],
)
def test_launch_multi_prompt_passes_all_fork_predecessors_for_macro_wait(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Macro-introduced bare waits receive every predecessor from a fork."""
    mock_spawn.return_value = MagicMock(pid=1)

    launch_multi_prompt_agents(
        segments=[
            "%i:ag\n%alt(sec=Build security,perf=Build perf)",
            "#_review",
        ],
        local_macros={"_review": Macro(name="_review", content="%wait\nReview")},
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
    )

    third_call = mock_spawn.call_args_list[2]
    assert third_call.kwargs["prompt"] == "#_review"
    contexts = json.loads(
        third_call.kwargs["extra_env"][SASE_AGENT_PREDECESSOR_CONTEXT_ENV]
    )
    assert [ctx["name"] for ctx in contexts] == ["ag.sec", "ag.perf"]
    assert [ctx["timestamp"] for ctx in contexts] == ["260501_120000", "260501_120001"]


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch(
    "sase.agent.multi_prompt_launcher._wait_for_agent_naming",
    side_effect=["named-first", None],
)
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch(
    "sase.artifacts.create_artifacts_directory",
    side_effect=["/artifacts/first", "/artifacts/second"],
)
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101])
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None)],
)
def test_launch_multi_prompt_falls_back_to_all_recorded_identities_on_timeout(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """When any fork variant's name is unknown, bare %wait binds every identity."""
    from sase.core.agent_launch_facade import plan_fake_fanout

    mock_spawn.return_value = MagicMock(pid=1)
    preplanned = plan_fake_fanout("alternatives", ["#_a", "#_b"])

    launch_multi_prompt_agents(
        segments=["%{#_a | #_b}", "%wait\nReview"],
        local_macros={
            "_a": Macro(name="_a", content="Build A"),
            "_b": Macro(name="_b", content="Build B"),
        },
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
        preplanned_fanout_plans=[preplanned, None],
    )

    third_call = mock_spawn.call_args_list[2]
    assert third_call.kwargs["prompt"] == "%wait\nReview"
    assert third_call.kwargs["deferred_workspace"] is True
    contexts = json.loads(
        third_call.kwargs["extra_env"][SASE_AGENT_PREDECESSOR_CONTEXT_ENV]
    )
    assert len(contexts) == 2
    assert contexts[0]["name"] == "named-first"
    assert contexts[0]["artifact_dir"].endswith("20260501120000")
    assert "name" not in contexts[1] or contexts[1]["name"] is None
    assert contexts[1]["artifact_dir"].endswith("20260501120001")
    assert mock_wait.call_count == 2


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch(
    "sase.running_field.claim_next_axe_workspace",
    side_effect=[100, 101, 102, 103],
)
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None), ("/ws3", None), ("/ws4", None)],
)
def test_launch_multi_prompt_bare_wait_after_project_split_swarm(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """A bare %wait after a project-split macro swarm covers every project."""
    mock_spawn.return_value = MagicMock(pid=1)

    launch_multi_prompt_agents(
        segments=[
            "%id:a.bob\nStep 1",
            "%wait\n%id:b.bob\nStep 2",
            "%id:a.sase\nStep 1",
            "%wait\n%id:b.sase\nStep 2",
            "%wait\nSummarize",
        ],
        local_macros={},
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
        segment_project_splits=[
            (("project_split:0", 0),),
            (("project_split:0", 0),),
            (("project_split:0", 1),),
            (("project_split:0", 1),),
            (),
        ],
    )

    prompts = [c.kwargs["prompt"] for c in mock_spawn.call_args_list]
    assert prompts[1] == "%wait:a.bob\n%id:b.bob\nStep 2"
    assert prompts[3] == "%wait:a.sase\n%id:b.sase\nStep 2"
    assert prompts[4] == "%wait(a.bob, b.bob, a.sase, b.sase)\nSummarize"
    assert mock_wait.call_count == 0


@patch("sase.agent.launcher.spawn_agent_subprocess")
@patch("sase.agent.multi_prompt_launcher._wait_for_agent_naming")
@patch("sase.core.time.generate_timestamp", return_value="260501_120000")
@patch("sase.artifacts.create_artifacts_directory", return_value="/a")
@patch("sase.running_field.claim_next_axe_workspace", side_effect=[100, 101])
@patch("sase.running_field.get_workspace_directory", return_value="/ws/main")
@patch(
    "sase.running_field.get_workspace_directory_for_num",
    side_effect=[("/ws1", None), ("/ws2", None)],
)
def test_launch_multi_prompt_leaves_explicit_wait_alone_after_fork(
    mock_ws_dir: MagicMock,
    mock_wait_ws_dir: MagicMock,
    mock_first_ws: MagicMock,
    mock_create_artifacts: MagicMock,
    mock_timestamp: MagicMock,
    mock_wait: MagicMock,
    mock_spawn: MagicMock,
) -> None:
    """Explicit waits after a fork are not widened or rewritten."""
    mock_spawn.return_value = MagicMock(pid=1)

    launch_multi_prompt_agents(
        segments=[
            "%i:ag\n%alt(sec=Build security,perf=Build perf)",
            "%wait:ag.sec\nReview security only",
        ],
        local_macros={},
        cl_name="test",
        project_file="/test.sase",
        project_name="test",
        is_home_mode=False,
        vcs_ref=None,
    )

    assert mock_spawn.call_args_list[2].kwargs["prompt"] == (
        "%wait:ag.sec\nReview security only"
    )
