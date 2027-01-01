"""Plan gate capacity through launch, prompt expansion, and admission."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.axe import run_agent_wait_markers, run_agent_wait_slots
from sase.bead.epic_launch import build_epic_launch_argv
from sase.bead.work import (
    EpicWorkPlan,
    render_multi_prompt,
)
from sase.bead.work_plan import _PhaseAssignment as PhaseAssignment
from sase.llm_provider._plan_utils import plan_approval_result_from_gate_response
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.service import create_gate
from sase.plan_gate import build_plan_approval_gate_spec, translate_plan_gate_response
from sase.macro.directives import extract_prompt_directives
from sase.macro.processor import process_macro_references
from sase.macro.queue_directive import QueueCapacity, QueueCapacityMultiplier
from sase.macro.workflow_models import Workflow
from tests._axe_run_agent_exec_plan_followup_prompt_helpers import run_plan_approval
from tests._axe_run_agent_exec_plan_helpers import patched_plan_deps
from tests._plan_gate_fixtures import (
    plan_gate_home,  # noqa: F401 (registers the gate_home fixture)
    write_plan,
)
from tests._runner_slot_fixtures import artifact, record
from tests.plan_validation_helpers import VALID_EPIC_PLAN, VALID_TALE_PLAN


def _capacity_from_argv(argv: list[str]) -> int | None:
    if "--capacity" not in argv:
        return None
    return int(argv[argv.index("--capacity") + 1])


def _epic_work_plan() -> EpicWorkPlan:
    return EpicWorkPlan(
        epic_id="sase-zp",
        launch_tag_id="sase-zp",
        total_phase_count=1,
        phase_bead_ids=("sase-zp.1",),
        waves=(
            (
                PhaseAssignment(
                    bead_id="sase-zp.1",
                    agent_name="sase-zp.1",
                    waits_on=(),
                    blocker_bead_ids=(),
                    wave=0,
                ),
            ),
        ),
        land_agent_name="sase-zp.land",
        land_waits_on=("sase-zp.1",),
    )


def _expanded_directives(segment: str) -> Any:
    expanded = process_macro_references(segment, raise_on_error=True)
    _cleaned, directives = extract_prompt_directives(expanded)
    return directives


def _try_admit(
    tmp_path: Path,
    occupied: list[Path],
    *,
    name: str,
    capacity: int | None,
    capacity_multiplier: float | None = None,
    queue_weight: float,
    queue_weight_explicit: bool,
    global_limit: int,
) -> tuple[str | None, bool]:
    waiter = artifact(tmp_path, name, 900 + len(name))
    started = {str(path) for path in occupied}

    def scan() -> list[Any]:
        records = [record(path, started=True) for path in occupied]
        records.append(record(waiter, started=str(waiter) in started))
        return records

    with (
        patch.object(
            run_agent_wait_slots, "_scan_runner_slot_records", side_effect=scan
        ),
        patch.object(run_agent_wait_slots, "is_process_alive", return_value=True),
        patch.object(
            run_agent_wait_slots, "get_max_running_agents", return_value=global_limit
        ),
        patch.object(
            run_agent_wait_markers,
            "update_agent_artifact_index_for_marker_mutation",
        ),
        patch.dict("os.environ", {"SASE_HOME": str(tmp_path / ".sase")}),
    ):
        return run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(waiter),
            cl_name="cl",
            timestamp=waiter.name,
            directive_threshold=capacity,
            directive_queue_capacity_multiplier=capacity_multiplier,
            directive_queue_weight=queue_weight,
            directive_queue_weight_explicit=queue_weight_explicit,
            claim=lambda: started.add(str(waiter)) or "started",
        )


def _gate_capacity(
    gate_home: Path, payload: dict[str, object], stem: str
) -> tuple[int | str | None, list[str], QueueCapacity | None]:
    plan = write_plan(gate_home, f"{stem}.md", VALID_EPIC_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, stem))
    with patch(
        "sase.plan_approval_actions.prepare_epic_launch",
        return_value=SimpleNamespace(monitor_id=f"mon-{stem}"),
    ) as prepare:
        execution = execute_gate_selection(gate.bundle_path, ["approve"], payload)
    translated = translate_plan_gate_response(gate.bundle_path, execution.response)
    argv = build_epic_launch_argv(
        str(plan),
        capacity=prepare.call_args.kwargs.get("capacity"),
        weight=prepare.call_args.kwargs.get("weight"),
    )
    assert prepare.call_count == 1
    assert translated.get("weight") == payload.get("weight")
    capacity = translated["capacity"] if "capacity" in translated else None
    return capacity, argv, prepare.call_args.kwargs.get("capacity")


def test_tale_gate_capacity_reaches_weighted_admission(gate_home: Path) -> None:
    plan = write_plan(gate_home, "tale.md", VALID_TALE_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "tale-capacity-path"))
    execution = execute_gate_selection(
        gate.bundle_path, ["approve"], {"capacity": 1, "coder_prompt": "%q(9, w=1.25)"}
    )
    approval = plan_approval_result_from_gate_response(
        gate.bundle_path, execution.response
    )
    assert approval is not None
    with patched_plan_deps():
        _, state, _ = run_plan_approval(gate_home, approval=approval)
    coder = _expanded_directives(state.current_prompt)
    # Rounding up to 2 would admit the coder beside a load of 0.75.
    assert coder.wait_runners == 1
    assert coder.queue_weight == 1.25
    assert coder.queue_weight_explicit

    for load, expected in [(0.0, ("started", False)), (0.25, (None, True))]:
        occupied = artifact(
            gate_home,
            f"occupied-{load}",
            100,
            queue_weight=load,
            queue_weight_explicit=True,
        )
        assert (
            _try_admit(
                gate_home,
                [occupied],
                name=f"coder-{load}",
                capacity=coder.wait_runners,
                queue_weight=coder.queue_weight,
                queue_weight_explicit=coder.queue_weight_explicit,
                global_limit=10,
            )
            == expected
        )


def test_epic_gate_capacity_reaches_weighted_admission(
    gate_home: Path, tmp_path: Path
) -> None:
    translated_capacity, argv, launch_capacity = _gate_capacity(
        gate_home, {"capacity": 3, "epic_launch_mode": "launch"}, "epic-capacity-path"
    )
    assert translated_capacity == 3
    assert launch_capacity == 3
    assert "--capacity" in argv
    assert argv[argv.index("--capacity") + 1] == "3"
    capacity = _capacity_from_argv(argv)
    assert capacity == 3

    rendered = render_multi_prompt(
        _epic_work_plan(),
        work_phase_macro=Workflow(name="bd/work_phase_bead"),
        land_epic_macro=Workflow(name="bd/land_epic"),
        capacity=capacity,
    )
    segments = rendered.split("\n---\n")
    assert len(segments) == 2
    phase, land = (_expanded_directives(segment) for segment in segments)

    assert phase.wait_runners == 3
    assert land.wait_runners == 3
    assert land.queue_weight is None
    assert land.queue_weight_explicit is False
    assert phase.queue_weight is None
    assert phase.queue_weight_explicit is False

    light_occupied = [
        artifact(
            tmp_path,
            f"light{index}",
            100 + index,
            queue_weight=0.25,
            queue_weight_explicit=True,
        )
        for index in range(4)
    ]
    phase_ok, phase_parked = _try_admit(
        tmp_path,
        light_occupied,
        name="phase-light",
        capacity=phase.wait_runners,
        queue_weight=phase.queue_weight or 1.0,
        queue_weight_explicit=phase.queue_weight_explicit,
        global_limit=10,
    )
    land_ok, land_parked = _try_admit(
        tmp_path,
        light_occupied,
        name="land-light",
        capacity=land.wait_runners,
        queue_weight=land.queue_weight or 1.0,
        queue_weight_explicit=land.queue_weight_explicit,
        global_limit=10,
    )
    assert phase_ok == "started"
    assert not phase_parked
    assert land_ok == "started"
    assert not land_parked

    heavy = artifact(
        tmp_path, "heavy", 200, queue_weight=4.0, queue_weight_explicit=True
    )
    blocked, parked = _try_admit(
        tmp_path,
        [heavy],
        name="land-heavy",
        capacity=land.wait_runners,
        queue_weight=land.queue_weight or 1.0,
        queue_weight_explicit=land.queue_weight_explicit,
        global_limit=10,
    )
    assert blocked is None
    assert parked


def test_omitted_capacity_uses_default_weight_and_global_budget(
    gate_home: Path, tmp_path: Path
) -> None:
    translated_capacity, argv, launch_capacity = _gate_capacity(
        gate_home, {"epic_launch_mode": "launch"}, "epic-capacity-omit"
    )
    assert translated_capacity is None
    assert launch_capacity is None
    assert "--capacity" not in argv
    assert _capacity_from_argv(argv) is None

    rendered = render_multi_prompt(
        _epic_work_plan(),
        work_phase_macro=Workflow(name="bd/work_phase_bead"),
        land_epic_macro=Workflow(name="bd/land_epic"),
        capacity=_capacity_from_argv(argv),
    )
    segments = rendered.split("\n---\n")
    assert all("%queue(capacity=" not in segment for segment in segments)
    phase, land = (_expanded_directives(segment) for segment in segments)

    assert phase.wait_runners is None
    assert land.wait_runners is None
    assert land.queue_weight is None
    assert land.queue_weight_explicit is False
    assert phase.queue_weight is None
    assert phase.queue_weight_explicit is False

    occupied = [
        artifact(
            tmp_path,
            "quarter",
            100,
            queue_weight=0.25,
            queue_weight_explicit=True,
        )
    ]
    land_ok, land_parked = _try_admit(
        tmp_path,
        occupied,
        name="land-omit",
        capacity=land.wait_runners,
        queue_weight=land.queue_weight or 1.0,
        queue_weight_explicit=land.queue_weight_explicit,
        global_limit=2,
    )
    assert land_ok == "started"
    assert not land_parked

    phase_ok, phase_parked = _try_admit(
        tmp_path,
        occupied,
        name="phase-omit",
        capacity=phase.wait_runners,
        queue_weight=phase.queue_weight or 1.0,
        queue_weight_explicit=phase.queue_weight_explicit,
        global_limit=2,
    )
    assert phase_ok == "started"
    assert not phase_parked

    full = [
        artifact(
            tmp_path,
            f"full{index}",
            110 + index,
            queue_weight=0.5,
            queue_weight_explicit=True,
        )
        for index in range(3)
    ]
    land_full_ok, land_full_parked = _try_admit(
        tmp_path,
        full,
        name="land-full",
        capacity=land.wait_runners,
        queue_weight=land.queue_weight or 1.0,
        queue_weight_explicit=land.queue_weight_explicit,
        global_limit=2,
    )
    assert land_full_ok is None
    assert land_full_parked


def _approved_coder_prompt(home: Path, payload: dict[str, object]) -> str:
    gate = create_gate(
        build_plan_approval_gate_spec(
            write_plan(home, "weight.md", VALID_TALE_PLAN), "weight-coder"
        )
    )
    execution = execute_gate_selection(gate.bundle_path, ["approve"], payload)
    approval = plan_approval_result_from_gate_response(
        gate.bundle_path, execution.response
    )
    assert approval is not None and approval.weight == payload.get("weight")
    with patched_plan_deps():
        _, state, _ = run_plan_approval(home, approval=approval)
    return state.current_prompt


def test_override_survives_the_coder_and_its_next_claim(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests._queue_role_weight_helpers import (
        attach_plan,
        boot_turn,
        machine,
        occupied,
        planner,
        role_weights,
        try_admit,
    )

    home = gate_home / ".sase"
    monkeypatch.setenv("SASE_HOME", str(home))
    root = planner(home)
    with role_weights({"worker": 4}):
        prompt = _approved_coder_prompt(
            gate_home, {"weight": 2, "coder_prompt": "%q(w=8)"}
        )
        coder = boot_turn(
            home, "20261229120100", plan=attach_plan(root, role="code"), prompt=prompt
        )
        with machine(3):
            assert try_admit(coder)
            assert occupied() == {root.name: 1.0, coder.name: 2.0}
            later = boot_turn(
                home, "20261229120200", plan=attach_plan(root, coder, role="1")
            )
            assert try_admit(later)
            assert occupied() == {root.name: 1.0, coder.name: 2.0}


@pytest.mark.parametrize("epic", [False, True])
@pytest.mark.parametrize(("weight", "budget"), [(0, None), (0.25, None), (4, 1)])
def test_weight_override_reaches_admission(
    gate_home: Path, epic: bool, weight: float, budget: int | None
) -> None:
    from sase.bead.work_queue_capacity import resolve_epic_queue_capacities
    from sase.main.parser import create_parser

    payload: dict[str, object] = {"weight": weight}
    if budget is not None:
        payload["capacity"] = budget
    if epic:
        _, argv, _ = _gate_capacity(gate_home, payload, "weight-epic")
        args = create_parser().parse_args(argv[1:])
        plan = _epic_work_plan()
        phase = Workflow(name="bd/work_phase_bead")
        land = Workflow(name="bd/land_epic")
        budgets = resolve_epic_queue_capacities(
            plan, phase, land, args.capacity, weight=args.weight
        )
        segments = render_multi_prompt(
            plan,
            work_phase_macro=phase,
            land_epic_macro=land,
            segment_capacity=budgets.segment_capacity,
            weight=args.weight,
        ).split("\n---\n")
        assert len(segments) == 2
    else:
        payload["coder_prompt"] = "%q(p=12,w=8)"
        segments = [_approved_coder_prompt(gate_home, payload)]

    for index, segment in enumerate(segments):
        directives = _expanded_directives(segment)
        assert directives.queue_weight_explicit and directives.queue_weight == weight
        assert directives.wait_runners == (4 if budget else None)
        for load in (0.0, 0.25):
            occupied = artifact(
                gate_home,
                f"load-{index}-{load}",
                100,
                queue_weight=load,
                queue_weight_explicit=True,
            )
            result = _try_admit(
                gate_home,
                [occupied],
                name=f"candidate-{index}-{load}",
                capacity=directives.wait_runners,
                queue_weight=directives.queue_weight,
                queue_weight_explicit=directives.queue_weight_explicit,
                global_limit=4,
            )
            assert result == ((None, True) if weight + load > 4 else ("started", False))


@pytest.mark.parametrize("epic", [False, True], ids=["tale", "epic"])
def test_gate_multiplier_admits_against_the_live_limit(
    gate_home: Path, epic: bool
) -> None:
    from sase.main.parser import create_parser

    payload: dict[str, object] = {"capacity": "0.6x"}
    if epic:
        wire, argv, capacity = _gate_capacity(gate_home, payload, "multiplier")
        assert wire == "0.6x"
        args = create_parser().parse_args(argv[1:])
        assert args.capacity == capacity == QueueCapacityMultiplier(0.6)
        segments = render_multi_prompt(
            _epic_work_plan(),
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            capacity=args.capacity,
        ).split("\n---\n")
        assert len(segments) == 2
    else:
        segments = [_approved_coder_prompt(gate_home, payload)]

    for index, segment in enumerate(segments):
        directives = _expanded_directives(segment)
        assert directives.wait_runners is None
        assert directives.queue_capacity_multiplier == 0.6
        for limit, budget in [(32, 20.0), (20, 12.0), (10, 6.0)]:
            _check_multiplier_boundary(gate_home, index, directives, limit, budget)


def _check_multiplier_boundary(
    tmp_path: Path, index: int, directives: Any, limit: int, budget: float
) -> None:
    # A weight of 1 fits exactly at the budget, and not a quarter above it.
    for load, expected in [
        (budget - 1.0, ("started", False)),
        (budget - 0.75, (None, True)),
    ]:
        occupied = artifact(
            tmp_path,
            f"load-{index}-{load}",
            100,
            queue_weight=load,
            queue_weight_explicit=True,
        )
        result = _try_admit(
            tmp_path,
            [occupied],
            name=f"candidate-{index}-{load}",
            capacity=directives.wait_runners,
            capacity_multiplier=directives.queue_capacity_multiplier,
            queue_weight=1.0,
            queue_weight_explicit=False,
            global_limit=limit,
        )
        assert result == expected
