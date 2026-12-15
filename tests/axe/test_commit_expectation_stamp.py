"""Expected-commit launch stamp: helpers, runner metadata, follow-ups, retry."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    MODE_OPTIONAL,
    MODE_REQUIRED,
    NO_COMMIT_REASON_ARCHIVE_FILENAME,
    SASE_COMMIT_EXPECTATION_ENV,
    SOURCE_ROLE_CODE,
    SOURCE_WORK_PHASE_BEAD,
    SOURCE_WORK_TASK_BEAD,
    CommitExpectationRequest,
    _coerce_commit_expectation,
    commit_expectation_launch_env,
    consume_commit_expectation_request,
    _decode_commit_expectation_request,
    _inherit_commit_expectation,
    _new_commit_expectation,
)
from sase.axe.run_agent_directive_metadata import (
    AgentMetadataInputs,
    build_agent_meta,
    preserved_agent_metadata,
)
from sase.axe.run_agent_exec_attempts import snapshot_attempt
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.feature_flags import override_flags
from sase.macro.directives import extract_prompt_directives


@pytest.fixture
def policy_on() -> Iterator[None]:
    with override_flags(expected_commit_policy=True):
        yield


@pytest.fixture
def policy_off() -> Iterator[None]:
    with override_flags(expected_commit_policy=False):
        yield


def _inputs(
    workdir: Path,
    *,
    request: CommitExpectationRequest | None = None,
    preserved: dict[str, Any] | None = None,
) -> AgentMetadataInputs:
    return AgentMetadataInputs(
        workspace_dir=str(workdir),
        workspace_num=0,
        output_path=None,
        bead_id=None,
        wait_names=[],
        wait_identity_deps=[],
        wait_fork_sources=[],
        wait_beads=[],
        wait_hoods=[],
        model=None,
        llm_provider=None,
        reasoning_effort=None,
        model_alias=None,
        model_alias_trail=[],
        model_alias_origin=None,
        model_alias_reservation=None,
        model_alias_overrides={},
        vcs_provider=None,
        auto_dismiss=None,
        preserved=dict(preserved or {}),
        epic_work={},
        cl_name=None,
        commit_expectation_request=request,
    )


def _build(
    workdir: Path,
    *,
    request: CommitExpectationRequest | None = None,
    preserved: dict[str, Any] | None = None,
    attach_plan: AgentSessionAttachLaunchPlan | None = None,
    agent_name: str = "worker",
) -> dict[str, Any]:
    _, directives = extract_prompt_directives("Do the work")
    return build_agent_meta(
        _inputs(workdir, request=request, preserved=preserved),
        directives=directives,
        agent_name=agent_name,
        agent_tribe=None,
        agent_session_attach_plan=attach_plan,
        clan_membership_plan=None,
    )


def _write_meta(artifacts_dir: Path, meta: dict[str, Any]) -> Path:
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    (artifacts_dir / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return artifacts_dir


def _read_meta(artifacts_dir: Path) -> dict[str, Any]:
    return json.loads((artifacts_dir / "agent_meta.json").read_text(encoding="utf-8"))


def _attach_plan(
    parent_dir: Path,
    *,
    role: str,
    host_composed: bool,
    predecessor_dir: Path | None = None,
) -> AgentSessionAttachLaunchPlan:
    return AgentSessionAttachLaunchPlan(
        parent_arg="sess",
        suffix_arg="@",
        parent_name="sess",
        parent_base="sess",
        parent_timestamp="20261215120000",
        parent_artifacts_dir=str(parent_dir),
        role_suffix=f"--{role}",
        agent_name=f"sess--{role}",
        agent_session_role=role,
        parent_agent_session_member_name="sess",
        parent_agent_session_role_suffix="--0",
        parent_needs_rename=False,
        parent_project_name="proj",
        host_composed=host_composed,
        predecessor_artifacts_dir=(
            str(predecessor_dir) if predecessor_dir is not None else None
        ),
    )


# -- helpers -----------------------------------------------------------------


def test_new_stamp_is_a_truthy_object_with_a_fresh_assignment() -> None:
    first = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD)
    second = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD, mode=MODE_OPTIONAL)

    assert first["mode"] == MODE_REQUIRED
    assert first["source"] == SOURCE_WORK_PHASE_BEAD
    assert first["inherited_from"] is None
    assert first["assignment_id"] != second["assignment_id"]
    # A false-looking opt-out is still truthy, so the truthy-only follow-up
    # copy loops carry it.
    assert bool(second)
    assert _coerce_commit_expectation(second) == second


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        "required",
        {},
        {"mode": "sometimes", "source": "role:code", "assignment_id": "a"},
        {"mode": "required", "source": "code", "assignment_id": "a"},
        {"mode": "required", "source": "role:", "assignment_id": "a"},
        {"mode": "required", "source": "role:code", "assignment_id": " "},
    ],
)
def test_coerce_rejects_malformed_stamps(value: object) -> None:
    assert _coerce_commit_expectation(value) is None


def test_inherit_keeps_assignment_and_records_predecessor() -> None:
    stamp = _new_commit_expectation(SOURCE_ROLE_CODE)

    inherited = _inherit_commit_expectation(stamp, predecessor="sess--code")

    assert inherited is not None
    assert inherited["assignment_id"] == stamp["assignment_id"]
    assert inherited["inherited_from"] == "sess--code"
    assert _inherit_commit_expectation({"mode": "required"}, predecessor="x") is None


@pytest.mark.usefixtures("policy_off")
def test_launch_env_is_empty_with_the_flag_off() -> None:
    assert commit_expectation_launch_env(SOURCE_WORK_TASK_BEAD) == {}


@pytest.mark.usefixtures("policy_on")
def test_launch_env_round_trips_with_the_flag_on() -> None:
    env = commit_expectation_launch_env(SOURCE_WORK_TASK_BEAD, mode=MODE_OPTIONAL)

    request = _decode_commit_expectation_request(env[SASE_COMMIT_EXPECTATION_ENV])
    assert request == CommitExpectationRequest(
        source=SOURCE_WORK_TASK_BEAD, mode=MODE_OPTIONAL
    )


@pytest.mark.usefixtures("policy_on")
def test_consume_pops_the_request_so_nested_launches_never_inherit_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        SASE_COMMIT_EXPECTATION_ENV,
        commit_expectation_launch_env(SOURCE_WORK_PHASE_BEAD)[
            SASE_COMMIT_EXPECTATION_ENV
        ],
    )

    request = consume_commit_expectation_request()

    assert request is not None and request.source == SOURCE_WORK_PHASE_BEAD
    assert SASE_COMMIT_EXPECTATION_ENV not in os.environ


def test_malformed_request_is_dropped() -> None:
    env = {SASE_COMMIT_EXPECTATION_ENV: '{"source": "nope"}'}

    assert consume_commit_expectation_request(env) is None
    assert env == {}


# -- runner launch metadata --------------------------------------------------


@pytest.mark.usefixtures("policy_on")
def test_launch_request_stamps_a_new_assignment(tmp_path: Path) -> None:
    meta = _build(
        tmp_path, request=CommitExpectationRequest(source=SOURCE_WORK_PHASE_BEAD)
    )

    stamp = meta[COMMIT_EXPECTATION_FIELD]
    assert stamp["mode"] == MODE_REQUIRED
    assert stamp["source"] == SOURCE_WORK_PHASE_BEAD
    assert stamp["inherited_from"] is None
    assert stamp["assignment_id"]


@pytest.mark.usefixtures("policy_off")
def test_flag_off_never_stamps(tmp_path: Path) -> None:
    meta = _build(
        tmp_path, request=CommitExpectationRequest(source=SOURCE_WORK_PHASE_BEAD)
    )
    coder = _build(
        tmp_path,
        attach_plan=_attach_plan(tmp_path / "parent", role="code", host_composed=False),
    )

    assert COMMIT_EXPECTATION_FIELD not in meta
    assert COMMIT_EXPECTATION_FIELD not in coder


@pytest.mark.usefixtures("policy_on")
def test_unrequested_launches_stay_unstamped(tmp_path: Path) -> None:
    """Planners, landers, researchers, and ad-hoc prompts are never stamped."""
    assert COMMIT_EXPECTATION_FIELD not in _build(tmp_path)


@pytest.mark.usefixtures("policy_on")
def test_runner_reexec_keeps_the_preserved_assignment(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_TASK_BEAD)
    artifacts = _write_meta(tmp_path / "run", {COMMIT_EXPECTATION_FIELD: stamp})

    preserved = preserved_agent_metadata(str(artifacts))
    meta = _build(
        tmp_path,
        preserved=preserved,
        request=CommitExpectationRequest(source=SOURCE_ROLE_CODE),
    )

    assert meta[COMMIT_EXPECTATION_FIELD] == stamp


@pytest.mark.usefixtures("policy_off")
def test_preserved_metadata_skips_the_stamp_with_the_flag_off(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_TASK_BEAD)
    artifacts = _write_meta(tmp_path / "run", {COMMIT_EXPECTATION_FIELD: stamp})

    assert COMMIT_EXPECTATION_FIELD not in preserved_agent_metadata(str(artifacts))


@pytest.mark.usefixtures("policy_on")
def test_role_code_attach_stamps_a_coder(tmp_path: Path) -> None:
    parent = _write_meta(tmp_path / "planner", {"name": "sess--plan"})

    meta = _build(
        tmp_path,
        attach_plan=_attach_plan(parent, role="code", host_composed=True),
        agent_name="sess--code",
    )

    assert meta[COMMIT_EXPECTATION_FIELD]["source"] == SOURCE_ROLE_CODE
    assert meta[COMMIT_EXPECTATION_FIELD]["inherited_from"] is None


@pytest.mark.usefixtures("policy_on")
def test_host_composed_attach_inherits_from_the_stamped_predecessor(
    tmp_path: Path,
) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD)
    parent = _write_meta(tmp_path / "parent", {"name": "sess"})
    predecessor = _write_meta(
        tmp_path / "monitor",
        {"name": "sess--mon", COMMIT_EXPECTATION_FIELD: stamp},
    )

    meta = _build(
        tmp_path,
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=predecessor
        ),
        agent_name="sess--code",
    )

    inherited = meta[COMMIT_EXPECTATION_FIELD]
    assert inherited["assignment_id"] == stamp["assignment_id"]
    assert inherited["source"] == SOURCE_WORK_PHASE_BEAD
    assert inherited["inherited_from"] == "sess--mon"


@pytest.mark.usefixtures("policy_on")
def test_new_assignment_in_an_old_session_starts_fresh(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD)
    parent = _write_meta(
        tmp_path / "parent", {"name": "sess", COMMIT_EXPECTATION_FIELD: stamp}
    )
    plan = _attach_plan(parent, role="reviewer", host_composed=False)

    human_attach = _build(tmp_path, attach_plan=plan, agent_name="sess--reviewer")
    host_attach = _build(
        tmp_path,
        attach_plan=replace(plan, host_composed=True),
        agent_name="sess--reviewer",
    )

    assert COMMIT_EXPECTATION_FIELD not in human_attach
    assert (
        host_attach[COMMIT_EXPECTATION_FIELD]["assignment_id"]
        == (stamp["assignment_id"])
    )


# -- in-process follow-ups ---------------------------------------------------


def _followup(
    tmp_path: Path,
    base_meta: dict[str, Any],
    suffix: str,
    **kwargs: Any,
) -> dict[str, Any]:
    new_dir = tmp_path / "followup"
    new_dir.mkdir(exist_ok=True)
    with patch(
        "sase.axe.run_agent_helpers.create_artifacts_directory",
        return_value=str(new_dir),
    ):
        create_followup_artifacts("proj", base_meta, suffix, "20261215120000", **kwargs)
    return _read_meta(new_dir)


@pytest.mark.parametrize("mode", [MODE_REQUIRED, MODE_OPTIONAL])
@pytest.mark.usefixtures("policy_on")
def test_followup_members_inherit_through_the_truthy_copy_loop(
    tmp_path: Path, mode: str
) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD, mode=mode)

    meta = _followup(
        tmp_path,
        {"name": "sase-1yu.2", COMMIT_EXPECTATION_FIELD: stamp},
        "--mon",
        agent_name_override="sase-1yu.2--mon",
        workflow_name="sase-1yu.2",
        agent_session_role="monitor",
        stamp_creating_process=False,
    )

    inherited = meta[COMMIT_EXPECTATION_FIELD]
    assert inherited["mode"] == mode
    assert inherited["assignment_id"] == stamp["assignment_id"]
    assert inherited["inherited_from"] == "sase-1yu.2"


@pytest.mark.usefixtures("policy_on")
def test_accepted_plan_coder_followup_is_stamped(tmp_path: Path) -> None:
    meta = _followup(
        tmp_path,
        {"name": "a--plan"},
        ".code",
        agent_name_override="a--code",
        workflow_name="a",
    )

    assert meta["agent_session_role"] == "code"
    assert meta[COMMIT_EXPECTATION_FIELD]["source"] == SOURCE_ROLE_CODE


@pytest.mark.usefixtures("policy_on")
def test_stamped_planner_hands_its_assignment_to_the_coder(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD)

    meta = _followup(
        tmp_path,
        {"name": "e1.p1", COMMIT_EXPECTATION_FIELD: stamp},
        ".code",
        agent_name_override="e1.p1--code",
        workflow_name="e1.p1",
    )

    assert meta[COMMIT_EXPECTATION_FIELD]["source"] == SOURCE_WORK_PHASE_BEAD
    assert meta[COMMIT_EXPECTATION_FIELD]["assignment_id"] == stamp["assignment_id"]


@pytest.mark.usefixtures("policy_on")
def test_unstamped_non_coder_followup_stays_unstamped(tmp_path: Path) -> None:
    meta = _followup(tmp_path, {"name": "a"}, "--2", agent_session_role="reviewer")

    assert COMMIT_EXPECTATION_FIELD not in meta


@pytest.mark.usefixtures("policy_off")
def test_followups_do_not_inherit_with_the_flag_off(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD)

    gate = _followup(
        tmp_path,
        {"name": "a", COMMIT_EXPECTATION_FIELD: stamp},
        "--gate",
        agent_session_role="gate",
    )
    coder = _followup(tmp_path, {"name": "a--plan"}, ".code")

    assert COMMIT_EXPECTATION_FIELD not in gate
    assert COMMIT_EXPECTATION_FIELD not in coder


# -- in-process retry --------------------------------------------------------


def _snapshot(artifacts: Path, *, status: str) -> Path:
    snapshot_attempt(
        str(artifacts),
        1,
        status=status,  # type: ignore[arg-type]
        start_epoch=1.0,
        end_epoch=2.0,
        error_full="boom",
        error_snippet="boom",
        model="opus",
        used_fallback=False,
    )
    return artifacts / "attempts" / "01"


def _retry_meta(*, stamped: bool) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "name": "worker",
        "output_variables": {
            "NO_COMMIT_REASON": "already_done: the fix landed in sase-1ab",
            "OTHER": "kept",
        },
    }
    if stamped:
        meta[COMMIT_EXPECTATION_FIELD] = _new_commit_expectation(SOURCE_ROLE_CODE)
    return meta


@pytest.mark.usefixtures("policy_on")
def test_retry_archives_and_clears_a_stale_reason(tmp_path: Path) -> None:
    artifacts = _write_meta(tmp_path / "run", _retry_meta(stamped=True))

    attempt_dir = _snapshot(artifacts, status="failed")

    archived = json.loads(
        (attempt_dir / NO_COMMIT_REASON_ARCHIVE_FILENAME).read_text(encoding="utf-8")
    )
    assert archived == {"NO_COMMIT_REASON": "already_done: the fix landed in sase-1ab"}
    assert _read_meta(artifacts)["output_variables"] == {"OTHER": "kept"}


@pytest.mark.parametrize(
    ("stamped", "status", "flag"),
    [
        (True, "raised", True),
        (False, "failed", True),
        (True, "failed", False),
    ],
)
def test_retry_keeps_the_reason_when_out_of_scope(
    tmp_path: Path, stamped: bool, status: str, flag: bool
) -> None:
    artifacts = _write_meta(tmp_path / "run", _retry_meta(stamped=stamped))

    with override_flags(expected_commit_policy=flag):
        attempt_dir = _snapshot(artifacts, status=status)

    assert not (attempt_dir / NO_COMMIT_REASON_ARCHIVE_FILENAME).exists()
    assert "NO_COMMIT_REASON" in _read_meta(artifacts)["output_variables"]
