"""Accept ``capacity`` on plan-gate approval options."""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.bead.epic_launch import build_epic_launch_argv
from sase.llm_provider._plan_utils import plan_approval_result_from_gate_response
from sase.macro.queue_directive import QueueCapacity, QueueCapacityMultiplier
from sase.main.gate_handler import handle_gate_command
from sase.main.parser_gate import register_gate_parser
from sase.notification_gates.decision import read_current_receipt
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.models import GateError
from sase.notification_gates.service import create_gate
from sase.plan_approval_actions import (
    PlanApprovalActionContext,
    PlanApprovalActionError,
    execute_plan_approval_response,
    plan_response_json,
)
from sase.plan_gate import (
    build_plan_approval_gate_spec,
    execute_plan_gate_command,
    translate_plan_gate_response,
)
from tests._axe_run_agent_exec_plan_followup_prompt_helpers import run_plan_approval
from tests._axe_run_agent_exec_plan_helpers import patched_plan_deps
from tests._plan_gate_fixtures import (
    plan_gate_home,  # noqa: F401 (registers the gate_home fixture)
    plan_host_archive_stub,  # noqa: F401 (registers stub_host_plan_archive)
    write_plan,
)
from tests.plan_validation_helpers import (
    VALID_EPIC_PLAN,
    VALID_LEGEND_PLAN,
    VALID_TALE_PLAN,
)


def _run_gate(*argv: str) -> int:
    parser = argparse.ArgumentParser(prog="sase")
    register_gate_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["gate", *argv])
    with pytest.raises(SystemExit) as excinfo:
        handle_gate_command(args)
    return int(excinfo.value.code or 0)


def _command_result(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bundle_path: Path,
    option_id: str,
    payload: dict[str, object],
) -> tuple[int, str, str]:
    monkeypatch.chdir(bundle_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = execute_plan_gate_command(option_id)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_execute_plan_gate_command_accepts_explicit_run_alone_capacity(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "cmd-capacity.md", VALID_EPIC_PLAN),
            "cmd-capacity",
        )
    )

    code, stdout, stderr = _command_result(
        monkeypatch,
        capsys,
        gate.bundle_path,
        "approve",
        {"capacity": 1, "epic_launch_mode": "launch"},
    )

    assert code == 0
    assert stderr == ""
    result = json.loads(stdout)
    assert result["capacity"] == 1
    assert result["action"] == "epic"


def test_execute_plan_gate_command_omits_capacity_when_absent(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "cmd-capacity-omit.md", VALID_EPIC_PLAN),
            "cmd-capacity-omit",
        )
    )

    code, stdout, stderr = _command_result(
        monkeypatch,
        capsys,
        gate.bundle_path,
        "approve",
        {"epic_launch_mode": "launch"},
    )

    assert code == 0
    assert stderr == ""
    result = json.loads(stdout)
    assert "capacity" not in result


def test_execute_plan_gate_command_exits_2_on_an_invalid_capacity(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "cmd-capacity-bad.md", VALID_EPIC_PLAN),
            "cmd-capacity-bad",
        )
    )

    code, stdout, stderr = _command_result(
        monkeypatch,
        capsys,
        gate.bundle_path,
        "approve",
        {"capacity": -1, "epic_launch_mode": "launch"},
    )

    assert code == 2
    assert stdout == ""
    assert "non-negative" in stderr or "capacity" in stderr


def test_execute_plan_gate_command_rejects_boolean_capacity(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "cmd-capacity-bool.md", VALID_EPIC_PLAN),
            "cmd-capacity-bool",
        )
    )

    code, stdout, stderr = _command_result(
        monkeypatch,
        capsys,
        gate.bundle_path,
        "approve",
        {"capacity": True, "epic_launch_mode": "launch"},
    )

    assert code == 2
    assert stdout == ""
    assert "boolean" in stderr.lower() or "non-negative" in stderr


@pytest.mark.parametrize("content", [VALID_EPIC_PLAN, VALID_LEGEND_PLAN])
def test_epic_gate_selection_translates_queue_fields_into_runner_protocol(
    gate_home: Path,
    content: str,
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "epic-capacity.md", content),
            "epic-capacity",
        )
    )

    with patch(
        "sase.plan_approval_actions.prepare_epic_launch",
        return_value=SimpleNamespace(monitor_id="mon-capacity"),
    ):
        execution = execute_gate_selection(
            gate.bundle_path,
            ["approve"],
            {"capacity": 3, "weight": 0.5, "epic_launch_mode": "launch"},
        )
    translated = translate_plan_gate_response(gate.bundle_path, execution.response)

    assert translated["capacity"] == 3
    primary = execution.response["option_results"][0]["result"]
    assert primary["capacity"] == 3
    assert primary["weight"] == translated["weight"] == 0.5


@pytest.mark.parametrize("selected", [["approve"], ["approve", "commit"], ["commit"]])
def test_tale_capacity_follows_coder_selection(
    gate_home: Path, stub_host_plan_archive: Path, selected: list[str]
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "tale-capacity.md", VALID_TALE_PLAN),
            "tale-capacity",
        )
    )

    execution = execute_gate_selection(
        gate.bundle_path, selected, {"capacity": 3, "weight": 0}
    )
    response = execution.response
    translated = translate_plan_gate_response(gate.bundle_path, response)
    if "approve" in selected:
        assert translated["capacity"] == 3
        assert translated["weight"] == 0
        assert response["option_results"][0]["result"]["capacity"] == 3
    else:
        assert "capacity" not in translated
        assert "weight" not in translated
        assert "capacity" not in response["option_results"][0]["result"]


@pytest.mark.parametrize("capacity", [3, QueueCapacityMultiplier(0.6)])
def test_tale_gate_answer_stamps_capacity_on_coder_prompt(
    gate_home: Path, capsys: pytest.CaptureFixture[str], capacity: QueueCapacity
) -> None:
    plan = write_plan(gate_home, "coder-capacity.md", VALID_TALE_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "coder-capacity"))
    code = _run_gate(
        "answer",
        "-i",
        "coder-capacity",
        "-k",
        "plan",
        "-o",
        "approve",
        "-s",
        f"capacity={capacity}",
    )
    assert code == 0, capsys.readouterr().err
    response = json.loads(gate.response_path.read_text(encoding="utf-8"))
    approval = plan_approval_result_from_gate_response(gate.bundle_path, response)
    assert approval is not None and approval.capacity == capacity
    with patched_plan_deps():
        _, state, _ = run_plan_approval(gate_home, approval=approval)
    assert state.current_prompt.startswith(f"%queue(capacity={capacity})\n")
    assert state.current_prompt.count("%q") == 1


@pytest.mark.parametrize(
    ("shared", "per_option", "target"),
    [
        ({"capacity": 0}, None, "capacity"),
        ({"weight": 0, "coder_prompt": "%q(p=1) %q(p=2)"}, None, "coder_prompt"),
        ({"capacity": 1.0}, None, "capacity"),
        (None, {"approve": {"capacity": 1}, "commit": {"capacity": 1.0}}, "capacity"),
        ({"capacity": 1, "coder_prompt": "%q(p=1, p=2)"}, None, "coder_prompt"),
        (
            None,
            {"approve": {"capacity": 1, "coder_prompt": "%q(p=1) %q(p=2)"}},
            "coder_prompt",
        ),
    ],
)
def test_invalid_tale_capacity_edit_leaves_gate_pending(
    gate_home: Path,
    shared: dict[str, object] | None,
    per_option: dict[str, object] | None,
    target: str,
) -> None:
    plan = write_plan(gate_home, "bad-tale-capacity.md", VALID_TALE_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "bad-tale-capacity"))
    with (
        patch("sase.plan_approval_actions._archive_plan_for_approval") as archive,
        pytest.raises(GateError) as exc_info,
    ):
        execute_gate_selection(
            gate.bundle_path, ["approve", "commit"], shared, option_inputs=per_option
        )
    assert exc_info.value.target == target
    archive.assert_not_called()
    assert read_current_receipt(gate.bundle_path) is None
    assert not gate.response_path.exists()


def test_invalid_capacity_fails_before_the_gate_is_consumed(
    gate_home: Path,
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "bad-capacity.md", VALID_EPIC_PLAN),
            "bad-capacity",
        )
    )

    with pytest.raises(GateError) as exc_info:
        execute_gate_selection(
            gate.bundle_path,
            ["approve"],
            {"capacity": -1, "epic_launch_mode": "launch"},
        )

    assert exc_info.value.code == "invalid_request"
    assert read_current_receipt(gate.bundle_path) is None
    assert not gate.response_path.exists()


@pytest.mark.parametrize(
    "content",
    [VALID_TALE_PLAN, VALID_EPIC_PLAN, VALID_LEGEND_PLAN],
    ids=["tale", "epic", "legend"],
)
@pytest.mark.parametrize("raw", ["0.6x", "0.60x"])
def test_multiplier_round_trip(gate_home: Path, content: str, raw: str) -> None:
    plan = write_plan(gate_home, "multiplier.md", content)
    gate = create_gate(build_plan_approval_gate_spec(plan, "multiplier"))
    with patch(
        "sase.plan_approval_actions.prepare_epic_launch",
        return_value=SimpleNamespace(monitor_id="mon-multiplier"),
    ) as launch:
        execute_gate_selection(gate.bundle_path, ["approve"], {"capacity": raw})
    response = json.loads(gate.response_path.read_text(encoding="utf-8"))
    assert response["input"]["capacity"] == raw
    assert response["option_results"][0]["result"]["capacity"] == "0.6x"
    translated = translate_plan_gate_response(gate.bundle_path, response)
    assert translated["capacity"] == "0.6x"
    if content != VALID_TALE_PLAN:
        capacity = launch.call_args.kwargs["capacity"]
        assert capacity == QueueCapacityMultiplier(0.6)
        argv = build_epic_launch_argv(str(plan), capacity=capacity)
        assert argv[argv.index("--capacity") + 1] == "0.6x"


@pytest.mark.parametrize(
    "content", [VALID_TALE_PLAN, VALID_EPIC_PLAN], ids=["tale", "epic"]
)
@pytest.mark.parametrize(
    "capacity", ["0x", "1.125x", "1.5", "1.5X", "150%", "3", True, 1.0, "0.6x\n"]
)
def test_invalid_budget_leaves_no_receipt(
    gate_home: Path, content: str, capacity: object
) -> None:
    plan = write_plan(gate_home, "invalid.md", content)
    gate = create_gate(build_plan_approval_gate_spec(plan, "invalid-budget"))
    with pytest.raises(GateError):
        execute_gate_selection(gate.bundle_path, ["approve"], {"capacity": capacity})
    assert read_current_receipt(gate.bundle_path) is None
    assert not gate.response_path.exists()


@pytest.mark.parametrize(
    ("content", "kind"),
    [(VALID_TALE_PLAN, "plan"), (VALID_EPIC_PLAN, "epic_plan")],
    ids=["tale", "epic"],
)
def test_integer_only_gate_explains_multiplier_and_accepts_units(
    gate_home: Path, content: str, kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = write_plan(gate_home, "integer.md", content)
    spec = build_plan_approval_gate_spec(plan, "integer")
    for option in spec["options"]:
        for schema in ("input_schema", "result_schema"):
            capacity = option[schema]["properties"].get("capacity")
            if capacity:
                capacity["type"] = "integer"
                del capacity["pattern"]
    gate = create_gate(spec)
    with pytest.raises(GateError, match="Use a whole number or create the gate again"):
        execute_gate_selection(gate.bundle_path, ["approve"], {"capacity": "0.6x"})
    args = ("answer", "-i", "integer", "-k", kind, "-o", "approve", "-s")
    assert _run_gate(*args, "capacity=0.6x") == 1
    assert "created before <N>x" in capsys.readouterr().err
    assert read_current_receipt(gate.bundle_path) is None
    assert not gate.response_path.exists()
    with patch("sase.plan_approval_actions.prepare_epic_launch", return_value=None):
        assert _run_gate(*args, "capacity=3") == 0
    response = json.loads(gate.response_path.read_text(encoding="utf-8"))
    assert response["option_results"][0]["result"]["capacity"] == 3


def test_epic_adapter_forwards_capacity_onto_the_launch_argv(gate_home: Path) -> None:
    from sase.notification_gates.registry import adapter_for_kind

    plan = write_plan(gate_home, "epic-capacity-adapter.md", VALID_EPIC_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "epic-capacity-adapter"))
    response = {
        "selected_option_ids": ["approve"],
        "input": {"epic_launch_mode": "launch", "capacity": 1},
        "option_results": [
            {
                "id": "approve",
                "result": {
                    "action": "epic",
                    "commit_plan": True,
                    "run_coder": True,
                    "epic_launch_owner": "host",
                    "capacity": 1,
                },
            }
        ],
        "source": "tui",
    }

    with (
        patch("sase.plan_approval_actions.run_plan_side_effects"),
        patch(
            "sase.plan_approval_actions.prepare_epic_launch",
            return_value=SimpleNamespace(monitor_id="mon-capacity"),
        ) as prepare,
    ):
        adapter_for_kind("epic_plan").apply_side_effects(
            bundle_path=gate.bundle_path,
            response=response,
        )

    assert prepare.call_count == 1
    assert prepare.call_args.kwargs["capacity"] == 1
    argv = build_epic_launch_argv(str(plan), capacity=1)
    assert argv[argv.index("--capacity") + 1] == "1"
    assert response["epic_launch_monitor_id"] == "mon-capacity"


def test_epic_gate_command_path_hands_capacity_to_prepare_epic_launch(
    gate_home: Path,
) -> None:
    plan = write_plan(gate_home, "epic-cmd-capacity.md", VALID_EPIC_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "epic-cmd-capacity"))

    with patch(
        "sase.plan_approval_actions.prepare_epic_launch",
        return_value=SimpleNamespace(monitor_id="mon-cmd-capacity"),
    ) as prepare:
        execute_gate_selection(
            gate.bundle_path,
            ["approve"],
            {"capacity": 3, "epic_launch_mode": "launch"},
        )

    assert prepare.call_count == 1
    assert prepare.call_args.kwargs["capacity"] == 3
    argv = build_epic_launch_argv(
        str(plan), capacity=prepare.call_args.kwargs["capacity"]
    )
    assert "--capacity" in argv
    assert argv[argv.index("--capacity") + 1] == "3"


def test_skip_mode_does_not_launch_even_with_capacity(gate_home: Path) -> None:
    plan = write_plan(gate_home, "epic-skip-capacity.md", VALID_EPIC_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "epic-skip-capacity"))

    with patch("sase.plan_approval_actions.prepare_epic_launch") as prepare:
        execution = execute_gate_selection(
            gate.bundle_path,
            ["approve"],
            {"capacity": 3, "epic_launch_mode": "skip"},
        )

    prepare.assert_not_called()
    assert execution.response["option_results"][0]["result"]["capacity"] == 3


def test_reject_does_not_launch_or_record_capacity(gate_home: Path) -> None:
    plan = write_plan(gate_home, "epic-reject-capacity.md", VALID_EPIC_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "epic-reject-capacity"))

    with patch("sase.plan_approval_actions.prepare_epic_launch") as prepare:
        execution = execute_gate_selection(gate.bundle_path, ["reject"], {})

    prepare.assert_not_called()
    result = execution.response["option_results"][0]["result"]
    assert result["action"] == "reject"
    assert "capacity" not in result


@pytest.mark.parametrize(
    ("capacity", "wire"), [(1, 1), (QueueCapacityMultiplier(0.6), "0.6x")]
)
def test_neutral_approval_puts_capacity_in_shared_input(
    gate_home: Path, capacity: QueueCapacity, wire: int | str
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "neutral-capacity.md", VALID_EPIC_PLAN),
            "neutral-capacity",
        )
    )
    envelope = json.loads(gate.request_path.read_text(encoding="utf-8"))
    from sase.plan_gate import plan_context_from_envelope

    with patch(
        "sase.plan_approval_actions.prepare_epic_launch",
        return_value=SimpleNamespace(monitor_id="mon-neutral-capacity"),
    ):
        result = execute_plan_approval_response(
            plan_context_from_envelope(gate.bundle_path, envelope),
            "epic",
            capacity=capacity,
        )

    assert result.response_json["input"]["capacity"] == wire
    translated = translate_plan_gate_response(gate.bundle_path, result.response_json)
    assert translated["capacity"] == wire


def test_invalid_capacity_is_rejected_before_the_gate_is_consumed(
    gate_home: Path,
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "reject-capacity.md", VALID_EPIC_PLAN),
            "reject-capacity",
        )
    )
    envelope = json.loads(gate.request_path.read_text(encoding="utf-8"))
    from sase.plan_gate import plan_context_from_envelope

    with pytest.raises(PlanApprovalActionError) as exc_info:
        execute_plan_approval_response(
            plan_context_from_envelope(gate.bundle_path, envelope),
            "epic",
            capacity=-1,
        )

    assert exc_info.value.code == "invalid_request"
    assert exc_info.value.target == "capacity"
    assert not gate.response_path.exists()


def test_legacy_approval_emits_capacity_field(gate_home: Path) -> None:
    plan = write_plan(gate_home, "legacy-capacity.md", VALID_EPIC_PLAN)
    response_dir = gate_home / "legacy-capacity-approval"
    response_dir.mkdir()
    (response_dir / "plan_request.json").write_text("{}\n", encoding="utf-8")

    with (
        patch(
            "sase.plan_approval_actions.can_claim_epic_launch",
            return_value=True,
        ),
        patch(
            "sase.plan_approval_actions.prepare_epic_launch",
            return_value=SimpleNamespace(monitor_id="mon-legacy-capacity"),
        ),
    ):
        result = execute_plan_approval_response(
            PlanApprovalActionContext(
                id="legacy-capacity",
                host_files=(str(plan),),
                host_action_data={"response_dir": str(response_dir)},
            ),
            "epic",
            capacity=3,
            weight=0,
        )

    assert result.response_json["weight"] == 0
    assert result.response_json["capacity"] == 3
    assert result.response_json["action"] == "epic"


def test_plan_response_json_drops_capacity_on_commit_only() -> None:
    result, _message = plan_response_json(
        "commit",
        feedback=None,
        commit_plan=None,
        run_coder=None,
        coder_prompt=None,
        coder_model=None,
        capacity=3,
        weight=0.25,
    )

    assert "capacity" not in result
    assert "weight" not in result


@pytest.mark.parametrize("weight", [0, 0.25])
@pytest.mark.parametrize("capacity", [3, "0.6x"])
def test_gate_answer_set_coerces_queue_numbers(
    weight: float,
    capacity: int | str,
    gate_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "set-capacity.md", VALID_EPIC_PLAN),
            "set-capacity",
        )
    )

    with patch(
        "sase.plan_approval_actions.prepare_epic_launch",
        return_value=SimpleNamespace(monitor_id="mon-set-capacity"),
    ):
        code = _run_gate(
            "answer",
            "-i",
            "set-capacity",
            "-k",
            "epic_plan",
            "-o",
            "approve",
            "-s",
            f"capacity={capacity}",
            "-s",
            f"weight={weight}",
            "-s",
            "epic_launch_mode=launch",
        )

    capsys.readouterr()
    assert code == 0
    response = json.loads(gate.response_path.read_text(encoding="utf-8"))
    assert response["option_inputs"]["approve"]["capacity"] == capacity
    assert response["option_inputs"]["approve"]["weight"] == weight
    assert response["option_results"][0]["result"]["weight"] == weight
    assert response["option_results"][0]["result"]["capacity"] == capacity


@pytest.mark.parametrize(
    ("content", "kind"), [(VALID_EPIC_PLAN, "epic_plan"), (VALID_TALE_PLAN, "plan")]
)
@pytest.mark.parametrize("field", ["capacity", "weight"])
def test_pre_upgrade_plan_gate_rejects_unknown_set_with_ordinary_error(
    field: str,
    gate_home: Path,
    capsys: pytest.CaptureFixture[str],
    content: str,
    kind: str,
) -> None:
    spec = build_plan_approval_gate_spec(
        write_plan(gate_home, "pre-upgrade.md", content),
        "pre-upgrade-capacity",
    )
    for option in spec["options"]:
        for schema in ("input_schema", "result_schema"):
            option[schema]["properties"].pop(field, None)
    gate = create_gate(spec)

    code = _run_gate(
        "answer",
        "-i",
        "pre-upgrade-capacity",
        "-k",
        kind,
        "-o",
        "approve",
        "-s",
        f"{field}=3",
    )

    err = capsys.readouterr().err
    assert code == 1
    assert "no selected option accepts that input" in err
    assert read_current_receipt(gate.bundle_path) is None
    assert not gate.response_path.exists()


@pytest.mark.parametrize("content", [VALID_EPIC_PLAN, VALID_TALE_PLAN])
@pytest.mark.parametrize(
    "weight", [False, True, -0.1, float("nan"), float("inf"), -float("inf")]
)
def test_bad_weight_is_rejected_before_gate_acceptance(
    gate_home: Path, content: str, weight: object
) -> None:
    plan = write_plan(gate_home, "invalid-weight.md", content)
    gate = create_gate(build_plan_approval_gate_spec(plan, "invalid-weight"))
    with pytest.raises(GateError):
        execute_gate_selection(gate.bundle_path, ["approve"], {"weight": weight})
    assert read_current_receipt(gate.bundle_path) is None
    assert not gate.response_path.exists()


@pytest.mark.parametrize("budget", ["1.5x", "3"])
def test_tale_weight_replaces_only_the_authored_load(
    gate_home: Path, budget: str
) -> None:
    plan = write_plan(gate_home, "weight.md", VALID_TALE_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "weight"))
    execution = execute_gate_selection(
        gate.bundle_path,
        ["approve"],
        {"weight": 0, "coder_prompt": f"%q({budget}, p=8, w=4)"},
    )
    approval = plan_approval_result_from_gate_response(
        gate.bundle_path, execution.response
    )
    assert approval is not None and approval.weight == 0
    with patched_plan_deps():
        _, state, _ = run_plan_approval(gate_home, approval=approval)
    assert state.current_prompt.startswith(
        f"%queue(capacity={budget}, priority=8, weight=0)\n"
    )


@pytest.mark.parametrize("raw", ["1e-500", "nan", "inf", "true"])
def test_gate_answer_rejects_unrepresentable_weight(gate_home: Path, raw: str) -> None:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(gate_home, "bad-number.md", VALID_TALE_PLAN), "bad-number"
        )
    )
    assert (
        _run_gate(
            "answer",
            "-i",
            "bad-number",
            "-k",
            "plan",
            "-o",
            "approve",
            "-s",
            f"weight={raw}",
        )
        != 0
    )
    assert read_current_receipt(gate.bundle_path) is None
    assert not gate.response_path.exists()
