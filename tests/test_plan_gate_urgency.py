"""The approval panel's urgency level, from the reviewer's answer to the launch."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase._plan_gate_shared import PLAN_GATE_NO_URGENCY_MESSAGE
from sase.ace.tui.actions.agents._notification_plan_response import (
    build_plan_approval_response,
)
from sase.ace.tui.modals.plan_approval_results import plan_approval_result_for_choice
from sase.llm_provider._plan_utils import PlanApprovalResult
from sase.macro.directives import extract_prompt_directives
from sase.notification_gates.service import create_gate
from sase.plan_approval_actions import (
    PlanApprovalActionContext,
    PlanApprovalActionError,
    execute_plan_approval_response,
)
from sase.plan_gate import (
    build_plan_approval_gate_spec,
    plan_context_from_envelope,
    translate_plan_gate_response,
)
from tests._axe_run_agent_exec_plan_followup_prompt_helpers import (
    run_plan_approval,
    write_plan_file,
)
from tests._axe_run_agent_exec_plan_helpers import patched_plan_deps
from tests._plan_gate_fixtures import (
    plan_host_archive_stub,  # noqa: F401 (registers the archive fixture)
    plan_gate_home,  # noqa: F401 (registers the gate_home fixture)
    write_plan,
)
from tests._queue_role_weight_helpers import planner
from tests._urgency_helpers import UrgentMachine
from tests.plan_validation_helpers import VALID_EPIC_PLAN, VALID_TALE_PLAN

TYPED = {"urgency_level": 2, "urgency_source": "typed"}
LINE = {"worker": {"queue_capacity": 6}}


@pytest.fixture(autouse=True)
def urgent(monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    return UrgentMachine(monkeypatch)


@pytest.mark.parametrize("choice", ["approve", "tale", "epic", "legend"])
def test_the_response_has_the_level(choice: Any) -> None:
    result = plan_approval_result_for_choice(choice, urgency=2)
    assert build_plan_approval_response(result)["urgency"] == 2
    assert "urgency" not in build_plan_approval_response(
        plan_approval_result_for_choice(choice)
    )


def _answer(home: Path, *, content: str, level: int) -> dict[str, Any]:
    """Answer a real plan gate, and return the response that the runner reads."""
    gate = create_gate(
        build_plan_approval_gate_spec(write_plan(home, "p.md", content), "level")
    )
    envelope = json.loads(gate.request_path.read_text(encoding="utf-8"))
    result = execute_plan_approval_response(
        plan_context_from_envelope(gate.bundle_path, envelope),
        "epic" if content == VALID_EPIC_PLAN else "approve",
        urgency=level,
    )
    return translate_plan_gate_response(gate.bundle_path, result.response_json)


def test_an_epics_gate_hands_the_level_to_its_launch(gate_home: Path) -> None:
    with patch(
        "sase.plan_approval_actions.prepare_epic_launch",
        return_value=SimpleNamespace(monitor_id="m"),
    ) as prepare:
        assert _answer(gate_home, content=VALID_EPIC_PLAN, level=2)["urgency"] == 2
    assert prepare.call_args.kwargs["urgency"] == 2


def test_a_tales_gate_hands_the_level_to_its_coder(
    gate_home: Path, stub_host_plan_archive: Path
) -> None:
    del stub_host_plan_archive
    assert _answer(gate_home, content=VALID_TALE_PLAN, level=2)["urgency"] == 2


def test_an_unknown_level_leaves_the_gate_open(gate_home: Path) -> None:
    with pytest.raises(PlanApprovalActionError, match="%u:9 is not") as caught:
        _answer(gate_home, content=VALID_EPIC_PLAN, level=9)
    assert caught.value.target == "urgency"
    assert not list(gate_home.rglob("response.json"))


def test_a_gate_from_before_the_levels_says_so() -> None:
    from sase.notification_gates.adapter_plan import preflight_plan_queue
    from sase.notification_gates.models import GateError

    old: dict[str, Any] = {"properties": {"weight": {}}}
    option = {"id": "approve", "input_schema": old, "result_schema": old}
    with pytest.raises(GateError) as caught:
        preflight_plan_queue(
            "approve", {"urgency": 2}, epic=True, envelope={"options": [option]}
        )
    assert str(caught.value) == PLAN_GATE_NO_URGENCY_MESSAGE
    preflight_plan_queue("approve", {}, epic=True, envelope={"options": [option]})


@pytest.mark.parametrize(("panel", "level"), [(None, 2), (4, 4)])
def test_an_epic_gets_the_panels_level_or_the_planners(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    panel: int | None,
    level: int,
) -> None:
    from sase import _plan_approval_epic

    turn = planner(tmp_path, queue_roles=LINE, **TYPED)
    monkeypatch.setattr(
        _plan_approval_epic,
        "_epic_launch_primary_checkout_or_none",
        lambda _project: None,
    )
    context = PlanApprovalActionContext(
        id="n",
        host_files=("/p/x.md",),
        host_action_data={"artifacts_dir": str(turn), "project_name": "proj"},
    )
    with pytest.raises(PlanApprovalActionError) as caught:
        _plan_approval_epic.prepare_epic_launch(
            context,
            "/p/x.md",
            mode="launch",
            response_dir=tmp_path,
            urgency=panel,
        )
    assert f"--urgency {level}" in str(caught.value)
    assert "role=worker" in str(caught.value)


def _coder_prompt(tmp_path: Path, extra: str, level: int | None) -> Any:
    """Return the directives of the coder that an approved plan starts."""
    approval = PlanApprovalResult(
        action="approve",
        plan_file=write_plan_file(tmp_path),
        coder_prompt=extra,
        urgency=level,
    )
    with patched_plan_deps():
        _, state, _ = run_plan_approval(tmp_path, approval=approval)
    return extract_prompt_directives(state.current_prompt)[1]


@pytest.mark.parametrize(
    ("extra", "panel", "level"),
    [
        ("ship it", None, None),
        ("ship it", 2, 2),
        ("%u:4 ship it", None, 4),
        # The panel is the reviewer's last word.
        ("%u:4 ship it", 2, 2),
    ],
)
def test_the_coder_gets_the_panels_level(
    tmp_path: Path, extra: str, panel: int | None, level: int | None
) -> None:
    line = "%q(6, role=worker)"
    found = _coder_prompt(tmp_path, f"{line} {extra}", panel)
    assert found.urgency_level == level
    assert dict(found.queue_roles) == LINE
