"""Launch-hold and pre-wait bead-claim tests for runner bootstrap."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.agent.launch_hold import LAUNCH_HOLD_KEY_ENV
from sase.axe import _run_agent_runner_bootstrap_bead, run_agent_runner_bootstrap
from sase.axe.run_agent_runner_refresh import RUNNER_CODE_REFRESHED_ENV
from sase.bead.claims import read_bead_claim_marker
from sase.core.agent_hold_facade import list_agent_holds_without_liveness
from sase.core.agent_hold_types import PendingCapture
from sase.feature_flags import override_flags
from sase.macro.hold_directive import HoldFields


def test_bootstrap_pops_launch_hold_key_before_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(LAUNCH_HOLD_KEY_ENV, "launch:req/u1")
    state = run_agent_runner_bootstrap.RunnerRunState(
        cl_name="bootstrap-key",
        project_file="/tmp/projects/sase/sase.sase",
        prompt_file=str(tmp_path / "prompt.md"),
        output_path=str(tmp_path / "output.log"),
        workflow_name="ace(run)-260701_010202",
        timestamp="260701_010202",
        update_target="",
        is_home_mode=False,
        workspace_dir=str(tmp_path / "workspace"),
        workspace_num=7,
        project_name="sase",
        artifacts_timestamp="20260701_010202",
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    with (
        patch.object(
            run_agent_runner_bootstrap,
            "install_workspace_release_sigterm_handler",
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "setup_artifacts_directory",
            side_effect=RuntimeError("stop after pop"),
        ),
    ):
        with pytest.raises(RuntimeError, match="stop after pop"):
            run_agent_runner_bootstrap.bootstrap_agent_run(state)

    assert LAUNCH_HOLD_KEY_ENV not in os.environ


def test_bootstrap_arms_launch_hold_before_dependency_wait_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(LAUNCH_HOLD_KEY_ENV, "launch:req/u1")
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    state = run_agent_runner_bootstrap.RunnerRunState(
        cl_name="bootstrap-hold",
        project_file="/tmp/projects/sase/sase.sase",
        prompt_file=str(tmp_path / "prompt.md"),
        output_path=str(tmp_path / "output.log"),
        workflow_name="ace(run)-260701_010202",
        timestamp="260701_010202",
        update_target="",
        is_home_mode=False,
        workspace_dir=str(tmp_path / "workspace"),
        workspace_num=7,
        project_name="sase",
        artifacts_timestamp="20260701_010202",
        artifacts_dir=str(artifacts_dir),
    )
    info = SimpleNamespace(
        name="bootstrap.agent",
        bead_id="sase-1",
        wait_names=["dependency"],
        wait_identity_deps=[],
        wait_fork_sources=[],
        wait_beads=[],
        wait_hoods=[],
        wait_duration=None,
        wait_until=None,
        wait_runners=None,
        wait_priority=None,
        queue_weight_explicit=False,
        local_macros={},
        model=None,
        llm_provider=None,
        vcs_provider=None,
        hidden=False,
        hold=object(),
        meta={"agent_name": "bootstrap.agent"},
    )
    events: list[str] = []

    def load_prompt(current: object) -> None:
        current.prompt = "Do work"
        current.submitted_prompt = "Do work"

    with (
        patch.object(
            run_agent_runner_bootstrap,
            "install_workspace_release_sigterm_handler",
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "setup_artifacts_directory",
            return_value=("sase", "20260701010202", str(artifacts_dir)),
        ),
        patch.object(run_agent_runner_bootstrap, "write_bootstrap_agent_meta"),
        patch.object(run_agent_runner_bootstrap, "_load_submitted_prompt", load_prompt),
        patch.object(run_agent_runner_bootstrap, "init_telemetry"),
        patch.object(run_agent_runner_bootstrap, "register_flush_on_exit"),
        patch.object(run_agent_runner_bootstrap, "print_agent_start_banner"),
        patch.object(
            run_agent_runner_bootstrap,
            "preprocess_prompt_macros",
            return_value=("Do work", None, "Do work"),
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "load_retry_handoff_from_env",
            return_value=None,
        ),
        patch.object(run_agent_runner_bootstrap, "enter_agent_workspace"),
        patch.object(run_agent_runner_bootstrap, "capture_commit_finalizer_baseline"),
        patch.object(
            run_agent_runner_bootstrap,
            "extract_directives_and_write_meta",
            return_value=info,
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "arm_bootstrap_hold",
            side_effect=lambda *args: events.append("arm"),
        ) as arm,
        patch.object(
            run_agent_runner_bootstrap,
            "force_reuse_bead_association_for_run",
            return_value=None,
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "apply_retry_chain_to_meta",
            return_value=dict(info.meta),
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "claim_bead_before_wait",
            side_effect=lambda *args, **kwargs: events.append("claim"),
        ),
    ):
        bootstrap = run_agent_runner_bootstrap.bootstrap_agent_run(state)

    assert bootstrap.has_wait is True
    assert events == ["arm", "claim"]
    arm.assert_called_once_with(state, info, None, "launch:req/u1")
    assert LAUNCH_HOLD_KEY_ENV not in os.environ


def test_bootstrap_real_hold_exists_before_dependency_wait_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.delenv(LAUNCH_HOLD_KEY_ENV, raising=False)
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    state = run_agent_runner_bootstrap.RunnerRunState(
        cl_name="bootstrap-hold",
        project_file="/tmp/projects/sase/sase.sase",
        prompt_file=str(tmp_path / "prompt.md"),
        output_path=str(tmp_path / "output.log"),
        workflow_name="ace(run)-260701_010202",
        timestamp="260701_010202",
        update_target="",
        is_home_mode=False,
        workspace_dir=str(tmp_path / "workspace"),
        workspace_num=7,
        project_name="sase",
        artifacts_timestamp="20260701_010202",
        artifacts_dir=str(artifacts_dir),
    )
    info = SimpleNamespace(
        name="bootstrap.agent",
        bead_id="sase-1",
        wait_names=["dependency"],
        wait_identity_deps=[],
        wait_fork_sources=[],
        wait_beads=[],
        wait_hoods=[],
        wait_duration=None,
        wait_until=None,
        wait_runners=None,
        wait_priority=None,
        queue_weight_explicit=False,
        local_macros={},
        model=None,
        llm_provider=None,
        vcs_provider=None,
        hidden=False,
        hold=HoldFields(pending=True),
        meta={"agent_name": "bootstrap.agent"},
    )
    pending_dir = str(tmp_path / "waiting-agent")

    def load_prompt(current: object) -> None:
        current.prompt = "%wait:dependency %hold(pending)\nDo work"
        current.submitted_prompt = current.prompt

    def extract_directives(*args: object, **kwargs: object) -> object:
        del args, kwargs
        meta_path = artifacts_dir / "agent_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.update(
            {
                "name": "bootstrap.agent",
                "agent_session": "bootstrap",
                "output_path": state.output_path,
            }
        )
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        return info

    with (
        override_flags(),
        patch.object(
            run_agent_runner_bootstrap,
            "install_workspace_release_sigterm_handler",
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "setup_artifacts_directory",
            return_value=("sase", "20260701010202", str(artifacts_dir)),
        ),
        patch.object(run_agent_runner_bootstrap, "_load_submitted_prompt", load_prompt),
        patch.object(run_agent_runner_bootstrap, "init_telemetry"),
        patch.object(run_agent_runner_bootstrap, "register_flush_on_exit"),
        patch.object(run_agent_runner_bootstrap, "print_agent_start_banner"),
        patch.object(
            run_agent_runner_bootstrap,
            "preprocess_prompt_macros",
            return_value=("%wait:dependency %hold(pending)\nDo work", None, "Do work"),
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "load_retry_handoff_from_env",
            return_value=None,
        ),
        patch.object(run_agent_runner_bootstrap, "enter_agent_workspace"),
        patch.object(run_agent_runner_bootstrap, "capture_commit_finalizer_baseline"),
        patch.object(
            run_agent_runner_bootstrap,
            "extract_directives_and_write_meta",
            side_effect=extract_directives,
        ),
        patch(
            "sase.core.agent_hold_facade._capture_pending_targets",
            return_value=PendingCapture(
                artifact_dirs=(pending_dir,),
                waiting_count=1,
                queued_count=0,
                skipped_running_count=0,
            ),
        ),
        patch("sase.core.agent_hold_facade._project_for_cwd", return_value="sase"),
        patch.object(
            run_agent_runner_bootstrap,
            "force_reuse_bead_association_for_run",
            return_value=None,
        ),
        patch.object(
            run_agent_runner_bootstrap,
            "apply_retry_chain_to_meta",
            return_value=dict(info.meta),
        ),
        patch.object(
            _run_agent_runner_bootstrap_bead,
            "claim_bead_for_waiting_agent",
            return_value=True,
        ) as claim_bead,
    ):
        bootstrap = run_agent_runner_bootstrap.bootstrap_agent_run(state)
        first_meta = json.loads(
            (artifacts_dir / "agent_meta.json").read_text(encoding="utf-8")
        )
        first_claim = read_bead_claim_marker(artifacts_dir)
        first_holds = list_agent_holds_without_liveness()
        assert [hold["armer"]["key"] for hold in first_holds] == [
            "agent:bootstrap.agent"
        ]
        assert first_holds[0]["selectors"]["artifact_dirs"] == [pending_dir]
        first_anchor = first_holds[0]["armer"]

        monkeypatch.setenv(RUNNER_CODE_REFRESHED_ENV, "1")
        resumed = run_agent_runner_bootstrap.bootstrap_agent_run(state)
        resumed_meta = json.loads(
            (artifacts_dir / "agent_meta.json").read_text(encoding="utf-8")
        )
        resumed_holds = list_agent_holds_without_liveness()

    assert bootstrap.has_dependency_wait is True
    assert resumed.has_dependency_wait is True
    assert first_meta["pid"] == resumed_meta["pid"] == os.getpid()
    assert first_meta["process_identity"] == resumed_meta["process_identity"]
    assert first_claim is not None
    assert (first_claim.bead_id, first_claim.agent_name, first_claim.project_name) == (
        "sase-1",
        "bootstrap.agent",
        "sase",
    )
    assert read_bead_claim_marker(artifacts_dir) == first_claim
    assert len(resumed_holds) == 1
    assert resumed_holds[0]["armer"] == first_anchor
    claim_bead.assert_any_call(
        project_name="sase", bead_id="sase-1", agent_name="bootstrap.agent"
    )
    assert LAUNCH_HOLD_KEY_ENV not in os.environ


def test_pre_wait_claim_retains_existing_session_claim_without_marker(
    tmp_path: Path,
) -> None:
    from sase.axe._run_agent_runner_bootstrap_bead import claim_bead_before_wait

    state = SimpleNamespace(
        agent_name="session-root--esc_1234abcd",
        project_name="demo",
        artifacts_dir=str(tmp_path),
        held_bead_claim=None,
    )
    info = SimpleNamespace(
        bead_id="sase-demo.1", meta={"agent_session": "session-root"}
    )
    with (
        patch(
            "sase.axe._run_agent_runner_bootstrap_bead.retain_in_progress_bead_for_session",
            return_value=True,
        ) as retain,
        patch(
            "sase.axe._run_agent_runner_bootstrap_bead.claim_bead_for_waiting_agent"
        ) as claim,
        patch(
            "sase.axe._run_agent_runner_bootstrap_bead.write_bead_claim_marker"
        ) as marker,
    ):
        claim_bead_before_wait(state, info, force_reuse_bead_association=None)

    retain.assert_called_once_with(
        project_name="demo",
        bead_id="sase-demo.1",
        agent_name="session-root--esc_1234abcd",
        session_owner="session-root",
    )
    claim.assert_not_called()
    marker.assert_not_called()
    assert state.held_bead_claim is None


def test_pre_wait_open_claim_is_keyed_to_session_root(tmp_path: Path) -> None:
    from sase.axe._run_agent_runner_bootstrap_bead import claim_bead_before_wait

    state = SimpleNamespace(
        agent_name="session-root--plan",
        project_name="demo",
        artifacts_dir=str(tmp_path),
        held_bead_claim=None,
    )
    info = SimpleNamespace(
        bead_id="sase-demo.1", meta={"agent_session": "session-root"}
    )
    with (
        patch(
            "sase.axe._run_agent_runner_bootstrap_bead.retain_in_progress_bead_for_session",
            return_value=False,
        ),
        patch(
            "sase.axe._run_agent_runner_bootstrap_bead.claim_bead_for_waiting_agent",
            return_value=True,
        ) as claim,
        patch(
            "sase.axe._run_agent_runner_bootstrap_bead.write_bead_claim_marker"
        ) as marker,
    ):
        claim_bead_before_wait(state, info, force_reuse_bead_association=None)

    claim.assert_called_once_with(
        project_name="demo", bead_id="sase-demo.1", agent_name="session-root"
    )
    assert state.held_bead_claim.agent_name == "session-root"
    marker.assert_called_once_with(
        str(tmp_path),
        project_name="demo",
        bead_id="sase-demo.1",
        agent_name="session-root",
    )
