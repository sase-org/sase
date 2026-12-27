"""What a launch and a runner write into a start file, and when it counts."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.ace.tui.actions.agents._directive_persistence_prompts import (
    persist_prompt_artifacts,
)
from sase.agent import _runner_start_values as values_module
from sase.agent import runner_start
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.names import reserve_registered_name
from sase.agent.partial_launch import rollback_partial_launch_results
from sase.agent.runner_relaunch import prepare_runner_relaunch
from sase.agent.runner_start import (
    RUNNER_START_ID_ENV,
    complete_runner_start,
    update_runner_start_prompt,
)
from sase.agent.runner_start_read import RunnerStartRead, read_runner_start
from sase.core.paths import managed_tmpdir_root
from sase.running_field import ClaimResult, WorkspaceClaimError
from tests._runner_start_helpers import start_file, start_record
from tests._runner_start_turns import TurnRig

SECRET = "sk-sentinel-31337"


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TurnRig:
    return TurnRig(tmp_path, monkeypatch)


def _read(rig: TurnRig) -> RunnerStartRead:
    return read_runner_start(rig.artifacts)


# --- What is saved ----------------------------------------------------------


def test_only_values_on_the_list_are_saved(rig: TurnRig) -> None:
    rig.monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    rig.monkeypatch.setenv("SASE_JOB_NAME", f"ambient-{SECRET}")
    rig.monkeypatch.setenv("SASE_PROC_ID", f"ambient-{SECRET}")
    rig.launch(
        extra_env={
            "SASE_BEAD_ID": "proj-7.1",
            "SASE_AGENT_PLANNED_NAME": "worker",
            "PROVIDER_TOKEN": SECRET,
        }
    )
    text = start_file(rig.artifacts).read_text(encoding="utf-8")
    record = start_record(rig.artifacts)

    assert SECRET not in text
    assert "ambient-" not in text
    assert record["values"]["SASE_BEAD_ID"] == "proj-7.1"
    assert "SASE_AGENT_PLANNED_NAME" not in record["values"]
    # No interpreter, script, scope wrapper, temporary prompt or PID.
    assert sorted(record["arguments"]) == [
        "cl_name",
        "history_sort_key",
        "is_home_mode",
        "output_path",
        "project_file",
        "project_name",
        "timestamp",
        "update_target",
        "workflow_name",
        "workspace_dir",
        "workspace_num",
    ]


def test_an_input_that_is_not_kept_makes_the_file_unusable(rig: TurnRig) -> None:
    rig.launch(extra_env={"PROVIDER_TOKEN": SECRET})
    rig.boot()

    read = _read(rig)
    assert read.status == "invalid"
    assert "does not keep" in read.reason
    assert start_record(rig.artifacts)["unsaved"] == ["PROVIDER_TOKEN"]


def test_a_value_of_the_wrong_kind_is_not_saved(rig: TurnRig) -> None:
    rig.launch(extra_env={"SASE_REPEAT_TOTAL": "many"})
    rig.boot()

    assert _read(rig).status == "invalid"
    assert start_record(rig.artifacts)["unsaved"] == ["SASE_REPEAT_TOTAL"]


def test_the_job_that_proposed_a_launch_is_saved(rig: TurnRig) -> None:
    from sase.axe.chop_agents import build_chop_launch_env

    linkage = build_chop_launch_env(
        lumberjack_name="waits", chop_name="nightly", prompt="p", run_id="run-1"
    )
    rig.monkeypatch.setenv("SASE_JOB_NAME", "someone-else")
    rig.launch(extra_env=linkage)

    saved = start_record(rig.artifacts)["values"]
    assert {name: saved.get(name) for name in linkage} == linkage


def test_a_file_in_temporary_storage_is_copied(rig: TurnRig) -> None:
    folder = managed_tmpdir_root() / "handoff"
    folder.mkdir(parents=True, exist_ok=True)
    plan = folder / f"{rig.root.name}.md"
    plan.write_text("the plan", encoding="utf-8")
    durable = rig.home / "prompts.md"
    durable.write_text("the swarm", encoding="utf-8")
    rig.launch(
        extra_env={
            "SASE_PLAN": str(plan),
            "SASE_MULTI_AGENT_PROMPT_FILE": str(durable),
        }
    )
    rig.boot()
    plan.unlink()

    assert list(start_record(rig.artifacts)["files"]) == ["SASE_PLAN"]
    start = _read(rig).start
    assert start is not None
    reserve_registered_name("worker", str(rig.artifacts))
    env = prepare_runner_relaunch(start).env
    assert env["SASE_PLAN"] != str(plan)
    assert Path(env["SASE_PLAN"]).read_text(encoding="utf-8") == "the plan"
    assert env["SASE_MULTI_AGENT_PROMPT_FILE"] == str(durable)


def test_a_temporary_file_that_is_gone_already(rig: TurnRig) -> None:
    rig.launch(extra_env={"SASE_PLAN": str(managed_tmpdir_root() / "gone.md")})
    rig.boot()

    assert _read(rig).status == "invalid"


def test_every_known_launch_value_is_sorted() -> None:
    """A new launch value has to be put into one of the two groups."""
    from sase.agent import (
        batch_predecessor,
        clan_membership,
        escalation_lineage,
        force_reuse_bead,
        launch_bead,
        launch_executor_workspace,
        launch_hold,
        launch_provenance,
        launch_unit,
        launch_validation,
        multi_prompt_macros,
        output_variable_context,
        repeat_launcher,
    )
    from sase.agent.auto_restart import provenance
    from sase.agent.hijack import _recovery_successor_common, recover_common
    from sase.axe import chop_agents, commit_expectation_stamp, run_agent_retry_spawn
    from sase.axe import run_agent_successor_types
    from sase.bead import work_types
    from sase.history import multi_agent_prompt
    from sase.llm_provider import launch_alias_overrides
    from sase.macro import used_macros
    from sase.monitor.continuation_delivery import continuation_delivery_env

    modules = (
        batch_predecessor, clan_membership, escalation_lineage, force_reuse_bead,
        launch_bead, launch_hold, launch_provenance, launch_validation,
        multi_prompt_macros, output_variable_context, repeat_launcher, provenance,
        _recovery_successor_common, recover_common, chop_agents,
        commit_expectation_stamp, run_agent_retry_spawn, run_agent_successor_types,
        work_types, multi_agent_prompt, launch_alias_overrides,
    )  # fmt: skip
    names = {
        value
        for module in modules
        for name, value in vars(module).items()
        if (name.endswith("_ENV") or name.startswith("ENV_"))
        and isinstance(value, str)
        and value.startswith("SASE_")
    }
    names |= {
        launch_executor_workspace.SASE_AGENT_PINNED_WORKSPACE_FALLBACK,
        *launch_unit.launch_unit_env("r", "u", "f"),
        *used_macros.launch_swarm_env_entries(["swarm"]),
        *continuation_delivery_env("/a", {"k": "v"}, "i"),
    }

    assert len(names) > 50
    assert names <= values_module.LAUNCH_VALUE_NAMES
    assert not values_module.SETTLED_LAUNCH_VALUES & set(
        values_module.SAVED_LAUNCH_VALUES
    )


# --- When it counts ---------------------------------------------------------


def test_it_counts_once_launch_and_boot_are_done(rig: TurnRig) -> None:
    rig.launch(on_child=lambda: rig.states.append(_read(rig).status))
    assert rig.states == ["unfinished"]
    rig.write_records()
    assert _read(rig).status == "unfinished"
    rig.complete()
    assert _read(rig).status == "ready"


def test_a_runner_that_boots_before_its_launch_is_confirmed(rig: TurnRig) -> None:
    def child() -> None:
        rig.boot()
        rig.states.append(_read(rig).status)

    rig.launch(on_child=child)

    assert rig.states == ["unfinished"]
    assert _read(rig).status == "ready"


def test_a_launch_that_loses_its_claim(rig: TurnRig) -> None:
    lost = ClaimResult(success=False, error="taken")
    rig.monkeypatch.setattr("sase.running_field.claim_workspace", lambda *a, **k: lost)
    with pytest.raises(WorkspaceClaimError):
        rig.launch(on_child=rig.boot)
    assert _read(rig).status == "undone"
    # The child may still get to the end of its boot before it is stopped.
    rig.complete()
    assert _read(rig).status == "undone"

    # The same launch is tried again in the same directory.
    won = ClaimResult(success=True)
    rig.monkeypatch.setattr("sase.running_field.claim_workspace", lambda *a, **k: won)
    earlier = start_record(rig.artifacts)["start_id"]
    rig.launch()
    complete_runner_start(
        str(rig.artifacts), start_id=earlier, arguments={}, prompt="p", local_macros={}
    )
    assert start_record(rig.artifacts)["boot"] is None
    rig.boot()
    assert _read(rig).status == "ready"


def test_a_process_that_cannot_be_created(rig: TurnRig) -> None:
    def fail(*_args: object, **_kwargs: object) -> int:
        raise OSError(errno.ENOMEM, "Cannot allocate memory")

    rig.monkeypatch.setattr(
        "sase.core.agent_launch_facade.spawn_prepared_agent_process", fail
    )
    with pytest.raises(OSError, match="Cannot allocate"):
        rig.launch(spawn=False)
    assert start_record(rig.artifacts)["undone"] is True


def test_a_launch_that_is_rolled_back_later(rig: TurnRig) -> None:
    result = rig.launch()
    rig.boot()
    assert _read(rig).status == "ready"
    rig.monkeypatch.setattr("sase.agent.partial_launch.os.killpg", lambda *_a: None)

    rollback_partial_launch_results([result])

    assert _read(rig).status == "undone"
    # Either record of the rollback is enough.
    record = {**start_record(rig.artifacts), "undone": False}
    rig.write_start(record)
    assert _read(rig).status == "undone"


def test_a_full_disk_does_not_stop_the_launch(rig: TurnRig) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with rig.monkeypatch.context() as patch:
        patch.setattr(runner_start, "write_json_marker_atomic", fail)
        result = rig.launch()
    assert isinstance(result, AgentLaunchResult)
    rig.boot()

    # It must not pass for a launch by an older SASE.
    assert _read(rig).status == "missing"


def test_an_interrupted_write_leaves_the_file_before_it(rig: TurnRig) -> None:
    rig.launch()
    rig.write_records()

    def interrupt(*_args: object) -> None:
        raise KeyboardInterrupt

    with rig.monkeypatch.context() as patch:
        patch.setattr("sase.core.atomic_json.os.replace", interrupt)
        with pytest.raises(KeyboardInterrupt):
            rig.complete()

    assert _read(rig).status == "unfinished"
    rig.complete()
    assert _read(rig).status == "ready"


def test_a_file_with_other_arguments_stays_unusable(rig: TurnRig) -> None:
    rig.launch()
    rig.write_records()
    rig.complete(workspace_num=13)

    assert _read(rig).status == "unfinished"


def test_a_launch_by_an_older_sase(rig: TurnRig) -> None:
    rig.launch()
    rig.boot()
    start_file(rig.artifacts).unlink()
    assert _read(rig).status == "missing"

    rig.write_records(runner_start_id=None)
    assert _read(rig).status == "legacy"


# --- Later changes ----------------------------------------------------------


def test_it_follows_a_change_of_the_waiting_prompt(rig: TurnRig) -> None:
    rig.launch(prompt="Do the work.")
    rig.boot()
    (rig.artifacts / "raw_prompt.md").write_text("Do the work.", encoding="utf-8")

    changed = persist_prompt_artifacts(rig.artifacts, lambda text: f"%auto\n{text}")

    assert changed.submitted_prompt_updated
    start = _read(rig).start
    assert start is not None and start.prompt == "%auto\nDo the work."


def test_it_follows_a_boot_that_changes_the_prompt(rig: TurnRig) -> None:
    from sase.axe import run_agent_runner_bootstrap as bootstrap

    rig.launch(prompt="Do the work.")
    rig.boot()
    rig.monkeypatch.setenv(bootstrap.RUNNER_CODE_REFRESHED_ENV, "1")
    rig.monkeypatch.setattr(
        bootstrap,
        "reconcile_prompt_with_live_auto_state",
        lambda text, _dir: f"%auto\n{text}",
    )
    state = SimpleNamespace(
        artifacts_dir=str(rig.artifacts), prompt_file=str(rig.root / "gone.md")
    )
    bootstrap._load_submitted_prompt(state)  # type: ignore[arg-type]

    start = _read(rig).start
    assert start is not None and start.prompt == "%auto\nDo the work."


def test_a_prompt_change_leaves_an_unfinished_file_alone(rig: TurnRig) -> None:
    update_runner_start_prompt(rig.artifacts, "p")
    assert not rig.artifacts.exists()
    rig.launch()
    before = start_record(rig.artifacts)

    update_runner_start_prompt(rig.artifacts, "p")

    assert start_record(rig.artifacts) == before


def test_warnings_do_not_quote_the_file(
    rig: TurnRig, caplog: pytest.LogCaptureFixture
) -> None:
    rig.launch()
    start_file(rig.artifacts).write_text(f'{{"{SECRET}": ', encoding="utf-8")

    update_runner_start_prompt(rig.artifacts, "p")

    assert "Could not update the start file" in caplog.text
    assert SECRET not in caplog.text


def test_the_runner_takes_its_id_out_of_the_environment(rig: TurnRig) -> None:
    rig.monkeypatch.setenv(RUNNER_START_ID_ENV, "abc")
    assert runner_start.consume_runner_start_env() == {"runner_start_id": "abc"}
    assert RUNNER_START_ID_ENV not in os.environ
    assert runner_start.consume_runner_start_env() == {}
