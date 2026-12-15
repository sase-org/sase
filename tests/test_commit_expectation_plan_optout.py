"""An approved plan's ``expect_commit: false`` reaches the launch stamp."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.launch_types import AgentLaunchResult
from sase.axe.commit_expectation_plan import (
    phase_commit_expectation_env,
    phase_plan_id,
    tale_coder_commit_expectation_env,
    tale_commit_expectation_request,
)
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    COMMIT_EXPECTATION_REQUEST_FIELD,
    MODE_OPTIONAL,
    MODE_REQUIRED,
    SASE_COMMIT_EXPECTATION_ENV,
    SOURCE_ROLE_CODE,
    SOURCE_WORK_PHASE_BEAD,
    CommitExpectationRequest,
    _decode_commit_expectation_request,
    _new_commit_expectation,
    apply_launch_commit_expectation,
    consume_commit_expectation_request,
    recorded_commit_expectation_request,
)
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.bead.model import PhaseSize
from sase.bead.work import epic_work_segment_env
from sase.bead.work_plan import EpicWorkPlan, _PhaseAssignment
from sase.core.agent_artifact_paths import canonical_agent_artifact_path
from sase.feature_flags import override_flags
from sase.finalizers.commit_expectation_advisory import (
    build_commit_expectation_advisory,
)
from sase.finalizers.commit_expectation_settlement import _settle_commit_expectation
from sase.gate_turn.followup import _coder_commit_expectation_env
from sase.plan_gate_turn.followup import _record_commit_expectation_request
from tests._axe_run_agent_exec_plan_followup_prompt_helpers import (
    patch_plan_deps,
    run_plan_approval,
)
from tests.plan_validation_helpers import VALID_TALE_PLAN

PLAN_REF = "plan:202612/rollout.md"
TALE_REF = "plan:202612/tale.md"
SHA = "c" * 40


@pytest.fixture
def policy_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("SASE_SDD_BEADS_DIR", raising=False)
    with override_flags(expected_commit_policy=True):
        yield


@pytest.fixture
def policy_off() -> Iterator[None]:
    with override_flags(expected_commit_policy=False):
        yield


def _request(env: dict[str, str] | None) -> CommitExpectationRequest | None:
    return _decode_commit_expectation_request(
        (env or {}).get(SASE_COMMIT_EXPECTATION_ENV)
    )


def _assignment(bead_id: str, *, wave: int, expect_commit: bool) -> _PhaseAssignment:
    return _PhaseAssignment(
        bead_id=bead_id,
        agent_name=bead_id,
        waits_on=(),
        blocker_bead_ids=(),
        wave=wave,
        size=PhaseSize.XSMALL,
        expect_commit=expect_commit,
    )


def _epic_plan(*opt_outs: bool) -> EpicWorkPlan:
    waves = tuple(
        (_assignment(f"e1.{index}", wave=index - 1, expect_commit=expect_commit),)
        for index, expect_commit in enumerate(opt_outs, start=1)
    )
    return EpicWorkPlan(
        epic_id="e1",
        launch_tag_id="e1",
        total_phase_count=len(waves),
        phase_bead_ids=tuple(wave[0].bead_id for wave in waves),
        waves=waves,
        land_agent_name="e1.land",
        land_waits_on=tuple(wave[0].bead_id for wave in waves),
    )


def _tale(tmp_path: Path, *, expect_commit: bool | None) -> Path:
    content = VALID_TALE_PLAN
    if expect_commit is not None:
        content = content.replace(
            "size: small\n",
            f"size: small\nexpect_commit: {str(expect_commit).lower()}\n",
        )
    path = tmp_path / "tale.md"
    path.write_text(content, encoding="utf-8")
    return path


# -- phase IDs ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("smoke: exercise the rollout end to end.", "smoke"),
        ("optout-launch: carry expect_commit to the stamp", "optout-launch"),
        ("Phase `cli` in approved epic plan `plan:202612/x.md`.", "cli"),
        ("Implement the shared core.", None),
        ("", None),
    ],
)
def test_phase_plan_id_reads_the_description_prefix(
    description: str, expected: str | None
) -> None:
    assert phase_plan_id(description) == expected


# -- sase bead work ----------------------------------------------------------


@pytest.mark.usefixtures("policy_on")
def test_opted_out_phase_is_stamped_optional_with_a_plan_source() -> None:
    required, opted_out, land = epic_work_segment_env(
        _epic_plan(True, False),
        plan_ref=PLAN_REF,
        phase_plan_ids={"e1.2": "smoke"},
    )

    assert _request(required) == CommitExpectationRequest(
        source=SOURCE_WORK_PHASE_BEAD, mode=MODE_REQUIRED
    )
    assert _request(opted_out) == CommitExpectationRequest(
        source=f"{PLAN_REF}#smoke", mode=MODE_OPTIONAL
    )
    assert SASE_COMMIT_EXPECTATION_ENV not in land


@pytest.mark.usefixtures("policy_on")
def test_opted_out_phase_source_falls_back_to_the_bead_id() -> None:
    (env,) = epic_work_segment_env(
        _epic_plan(False),
        plan_ref="sdd/plans/rollout.md",
        launch_names=frozenset({"e1.1"}),
    )

    assert _request(env) == CommitExpectationRequest(
        source="plan:sdd/plans/rollout.md#e1.1", mode=MODE_OPTIONAL
    )


@pytest.mark.usefixtures("policy_on")
def test_opted_out_phase_without_a_plan_ref_keeps_the_tag_source() -> None:
    env = phase_commit_expectation_env(expect_commit=False, plan_ref=" ", phase_id="x")

    assert _request(env) == CommitExpectationRequest(
        source=SOURCE_WORK_PHASE_BEAD, mode=MODE_OPTIONAL
    )


@pytest.mark.usefixtures("policy_off")
def test_opted_out_phase_env_is_unchanged_with_the_flag_off() -> None:
    envs = epic_work_segment_env(_epic_plan(False, True), plan_ref=PLAN_REF)

    assert all(SASE_COMMIT_EXPECTATION_ENV not in env for env in envs)


@pytest.mark.usefixtures("policy_on")
def test_two_opted_out_phases_settle_met_or_optional_none() -> None:
    """The phase that commits is met; the one that does not is never asked why."""
    envs = epic_work_segment_env(
        _epic_plan(False, False),
        plan_ref=PLAN_REF,
        phase_plan_ids={"e1.1": "verify", "e1.2": "smoke"},
    )
    stamps: list[dict[str, Any]] = []
    for env in envs[:2]:
        meta: dict[str, Any] = {}
        apply_launch_commit_expectation(
            meta,
            request=consume_commit_expectation_request(dict(env)),
            agent_session_role=None,
        )
        stamps.append(meta[COMMIT_EXPECTATION_FIELD])
    assert [stamp["mode"] for stamp in stamps] == [MODE_OPTIONAL, MODE_OPTIONAL]
    assert [stamp["source"] for stamp in stamps] == [
        f"{PLAN_REF}#verify",
        f"{PLAN_REF}#smoke",
    ]

    committed = _turn("20261215100000", stamps[0], markers=[_marker()])
    clean = _turn("20261215100001", stamps[1])

    met = _settle_commit_expectation(committed, terminal="settled")
    assert met is not None and met.status == "met" and not met.loud
    quiet = _settle_commit_expectation(clean, terminal="settled")
    assert quiet is not None and quiet.status == "optional_none" and not quiet.loud
    assert (
        build_commit_expectation_advisory(
            clean, pending_commit_repo_kinds=(), handoff_staged=False
        )
        is None
    )


def _turn(
    timestamp: str,
    stamp: dict[str, Any],
    *,
    markers: list[dict[str, Any]] | None = None,
) -> Path:
    path = canonical_agent_artifact_path("proj", "ace-run", timestamp)
    path.mkdir(parents=True)
    meta = {"name": f"agent-{timestamp[-4:]}", COMMIT_EXPECTATION_FIELD: stamp}
    (path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if markers is not None:
        (path / "commit_results.json").write_text(json.dumps(markers), encoding="utf-8")
    return path


def _marker() -> dict[str, Any]:
    return {
        "method": "create_commit",
        "run_id": "run",
        "cwd": "/repo",
        "result": SHA,
        "commit_sha": SHA,
        "pushed": True,
    }


# -- approved tales ----------------------------------------------------------


@pytest.mark.usefixtures("policy_on")
def test_opted_out_tale_requests_an_optional_plan_source(tmp_path: Path) -> None:
    plan = _tale(tmp_path, expect_commit=False)

    assert tale_commit_expectation_request(plan, plan_ref=TALE_REF) == {
        "mode": MODE_OPTIONAL,
        "source": TALE_REF,
    }
    assert _request(
        tale_coder_commit_expectation_env(plan, plan_ref=TALE_REF)
    ) == CommitExpectationRequest(source=TALE_REF, mode=MODE_OPTIONAL)


@pytest.mark.usefixtures("policy_on")
def test_opted_out_tale_without_a_ref_labels_its_path(tmp_path: Path) -> None:
    plan = _tale(tmp_path, expect_commit=False)

    request = tale_commit_expectation_request(plan)

    assert request == {"mode": MODE_OPTIONAL, "source": f"plan:{plan}"}


@pytest.mark.parametrize("expect_commit", [None, True])
@pytest.mark.usefixtures("policy_on")
def test_committing_tale_keeps_the_role_code_stamp(
    tmp_path: Path, expect_commit: bool | None
) -> None:
    plan = _tale(tmp_path, expect_commit=expect_commit)

    assert tale_commit_expectation_request(plan, plan_ref=TALE_REF) is None
    assert _request(
        tale_coder_commit_expectation_env(plan, plan_ref=TALE_REF)
    ) == CommitExpectationRequest(source=SOURCE_ROLE_CODE)


@pytest.mark.usefixtures("policy_on")
def test_unreadable_tale_falls_back_to_the_role_code_stamp(tmp_path: Path) -> None:
    broken = tmp_path / "broken.md"
    broken.write_text("not a plan\n", encoding="utf-8")

    assert tale_commit_expectation_request(broken, plan_ref=TALE_REF) is None
    assert _request(tale_coder_commit_expectation_env(broken)) == (
        CommitExpectationRequest(source=SOURCE_ROLE_CODE)
    )


@pytest.mark.usefixtures("policy_off")
def test_tale_opt_out_adds_nothing_with_the_flag_off(tmp_path: Path) -> None:
    plan = _tale(tmp_path, expect_commit=False)

    assert tale_commit_expectation_request(plan, plan_ref=TALE_REF) is None
    assert tale_coder_commit_expectation_env(plan, plan_ref=TALE_REF) == {}


# -- direct-approval coder ladder --------------------------------------------


def _direct_approval_env(plan: Path, *, plan_ref: str | None) -> dict[str, str]:
    from sase.main.plan_direct_approval_launch import launch_coder_once

    seen: list[dict[str, str]] = []

    def _fake_launch(prompt: str, extra_env: Any = None, **_kwargs: Any) -> Any:
        del prompt
        seen.append(dict(extra_env or {}))
        return [
            AgentLaunchResult(
                pid=1,
                workspace_num=1,
                workspace_dir="/tmp/ws",
                output_path="/tmp/out",
                artifacts_dir="/tmp/art",
                agent_name="coder",
            )
        ]

    with patch(
        "sase.agent.launch_cwd.launch_agents_from_cwd", side_effect=_fake_launch
    ):
        launch_coder_once(f"+demo #coder({TALE_REF})", plan, plan_ref=plan_ref)
    (env,) = seen
    return env


@pytest.mark.usefixtures("policy_on")
def test_direct_approval_coder_honors_the_tale_opt_out(tmp_path: Path) -> None:
    opted_out = _direct_approval_env(
        _tale(tmp_path, expect_commit=False), plan_ref=TALE_REF
    )

    assert _request(opted_out) == CommitExpectationRequest(
        source=TALE_REF, mode=MODE_OPTIONAL
    )


@pytest.mark.usefixtures("policy_on")
def test_direct_approval_coder_of_a_committing_tale_is_required(
    tmp_path: Path,
) -> None:
    env = _direct_approval_env(_tale(tmp_path, expect_commit=None), plan_ref=TALE_REF)

    assert _request(env) == CommitExpectationRequest(source=SOURCE_ROLE_CODE)


# -- in-process accepted-plan coder ------------------------------------------


def _followup(
    tmp_path: Path,
    base_meta: dict[str, Any],
    relationships: dict[str, Any],
) -> dict[str, Any]:
    new_dir = tmp_path / "followup"
    new_dir.mkdir(exist_ok=True)
    with patch(
        "sase.axe.run_agent_helpers.create_artifacts_directory",
        return_value=str(new_dir),
    ):
        create_followup_artifacts(
            "proj",
            base_meta,
            ".code",
            "20261215120000",
            agent_name_override="a--code",
            workflow_name="a",
            relationships=relationships,
        )
    return json.loads((new_dir / "agent_meta.json").read_text(encoding="utf-8"))


_OPT_OUT = {"mode": MODE_OPTIONAL, "source": TALE_REF}


@pytest.mark.usefixtures("policy_on")
def test_accepted_plan_coder_stamps_the_recorded_opt_out(tmp_path: Path) -> None:
    meta = _followup(
        tmp_path,
        {"name": "a--plan"},
        {"plan_path": "/p.md", COMMIT_EXPECTATION_REQUEST_FIELD: _OPT_OUT},
    )

    stamp = meta[COMMIT_EXPECTATION_FIELD]
    assert (stamp["mode"], stamp["source"]) == (MODE_OPTIONAL, TALE_REF)
    assert COMMIT_EXPECTATION_REQUEST_FIELD not in meta


@pytest.mark.usefixtures("policy_on")
def test_stamped_predecessor_outranks_a_recorded_opt_out(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD)

    meta = _followup(
        tmp_path,
        {"name": "e1.p1", COMMIT_EXPECTATION_FIELD: stamp},
        {COMMIT_EXPECTATION_REQUEST_FIELD: _OPT_OUT},
    )

    assert meta[COMMIT_EXPECTATION_FIELD]["mode"] == MODE_REQUIRED
    assert meta[COMMIT_EXPECTATION_FIELD]["assignment_id"] == stamp["assignment_id"]


@pytest.mark.usefixtures("policy_off")
def test_recorded_opt_out_stamps_nothing_with_the_flag_off(tmp_path: Path) -> None:
    meta = _followup(
        tmp_path, {"name": "a--plan"}, {COMMIT_EXPECTATION_REQUEST_FIELD: _OPT_OUT}
    )

    assert COMMIT_EXPECTATION_FIELD not in meta
    assert COMMIT_EXPECTATION_REQUEST_FIELD not in meta


@pytest.mark.parametrize(
    "value",
    [None, "optional", {"mode": "optional"}, {"mode": "skip", "source": TALE_REF}],
)
def test_malformed_recorded_requests_are_ignored(value: object) -> None:
    assert recorded_commit_expectation_request(value) is None


def test_recorded_request_never_continues_an_assignment() -> None:
    request = recorded_commit_expectation_request(
        {**_OPT_OUT, "assignment_id": "a" * 32, "inherited_from": "x"}
    )

    assert request == CommitExpectationRequest(source=TALE_REF, mode=MODE_OPTIONAL)


@pytest.mark.usefixtures("policy_on", patch_plan_deps.__name__)
@pytest.mark.parametrize("expect_commit", [False, None])
def test_handle_accepted_plan_records_the_tale_opt_out(
    tmp_path: Path, expect_commit: bool | None
) -> None:
    from sase.llm_provider._plan_utils import PlanApprovalResult

    plan = _tale(tmp_path, expect_commit=expect_commit)
    approval = PlanApprovalResult(action="approve", plan_file=str(plan))
    relationships: list[dict[str, Any]] = []

    def _capture(*_args: Any, **kwargs: Any) -> str:
        relationships.append(dict(kwargs.get("relationships") or {}))
        return "/tmp/followup"

    with patch(
        "sase.axe.run_agent_exec_plan_accept.create_followup_artifacts",
        side_effect=_capture,
    ):
        run_plan_approval(tmp_path, approval=approval)

    # An uncommitted approval hands the coder the plan file itself.
    (coder,) = relationships
    assert coder.get(COMMIT_EXPECTATION_REQUEST_FIELD) == (
        {"mode": MODE_OPTIONAL, "source": f"plan:{plan}"}
        if expect_commit is False
        else None
    )


# -- plan gate turn coder ----------------------------------------------------


def _gate_turn(tmp_path: Path) -> Path:
    gate = tmp_path / "gate"
    gate.mkdir()
    (gate / "agent_meta.json").write_text(json.dumps({"name": "g"}), "utf-8")
    return gate


@pytest.mark.usefixtures("policy_on")
def test_gate_turn_coder_launch_carries_the_recorded_opt_out(tmp_path: Path) -> None:
    gate = _gate_turn(tmp_path)

    _record_commit_expectation_request(
        str(gate), {COMMIT_EXPECTATION_REQUEST_FIELD: _OPT_OUT}
    )

    assert _request(_coder_commit_expectation_env(str(gate), "code")) == (
        CommitExpectationRequest(source=TALE_REF, mode=MODE_OPTIONAL)
    )
    assert _coder_commit_expectation_env(str(gate), "feedback") is None


@pytest.mark.usefixtures("policy_on")
def test_gate_turn_coder_of_a_committing_tale_adds_no_env(tmp_path: Path) -> None:
    gate = _gate_turn(tmp_path)

    _record_commit_expectation_request(
        str(gate), {COMMIT_EXPECTATION_REQUEST_FIELD: None}
    )

    assert COMMIT_EXPECTATION_REQUEST_FIELD not in json.loads(
        (gate / "agent_meta.json").read_text("utf-8")
    )
    assert _coder_commit_expectation_env(str(gate), "code") is None
    assert _coder_commit_expectation_env(str(tmp_path / "missing"), "code") is None


@pytest.mark.usefixtures("policy_off")
def test_gate_turn_coder_env_is_empty_with_the_flag_off(tmp_path: Path) -> None:
    gate = _gate_turn(tmp_path)
    _record_commit_expectation_request(
        str(gate), {COMMIT_EXPECTATION_REQUEST_FIELD: _OPT_OUT}
    )

    assert _coder_commit_expectation_env(str(gate), "code") is None
