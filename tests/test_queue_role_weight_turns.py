"""Role weights through turn metadata, claims, and the real admission engine."""

from __future__ import annotations

import json
import multiprocessing
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.axe.queue_weight_stamp import (
    SASE_QUEUE_WEIGHT_ROLE_ENV,
    consume_queue_weight_role_env,
    relaunch_queue_weight_role_env,
)
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.axe.run_agent_successor_admission import (
    admit_inprocess_successor,
    prompt_queue_weight,
)
from tests._queue_role_weight_helpers import (
    LANDER,
    PHASE,
    RELAUNCHED_ROLES,
    ROLE_WEIGHTS,
    STARTED,
    attach_plan,
    boot_turn,
    direct_phase_request,
    finish,
    machine,
    occupied,
    own_process_fields,
    planner,
    read_turn,
    role_weights,
    try_admit,
    turn_dir,
    write_turn,
)

ROOT = "20261229120000"
CODER = "20261229120100"
LATER = "20261229120200"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    return path


def _stamp(path: Path | str) -> tuple[Any, ...]:
    meta = read_turn(path)
    return (
        meta.get("queue_weight"),
        meta.get("queue_weight_explicit"),
        meta.get("agent_role"),
        meta.get("runner_claim_owner_key"),
    )


def _coder(home: Path, root: Path, **kwargs: Any) -> Path:
    return boot_turn(home, CODER, plan=attach_plan(root, role="code"), **kwargs)


def _phase(home: Path, timestamp: str, *, expect_commit: bool = True) -> Path:
    """Boot a phase that implements directly."""
    return boot_turn(
        home,
        timestamp,
        epic_work=PHASE,
        commit_request=direct_phase_request(expect_commit=expect_commit),
    )


# -- turns in their own process ----------------------------------------------


def test_an_unconfigured_worker_takes_the_default_weight(
    home: Path,
) -> None:
    root = planner(home, queue_weight=2.0)
    with role_weights({}):
        assert _stamp(boot_turn(home, LATER)) == (1.0, False, "default", None)
        assert _stamp(_phase(home, "20261229120300")) == (
            1.0,
            True,
            "worker",
            None,
        )
        assert _stamp(_coder(home, root)) == (1.0, True, "worker", CODER)


@pytest.mark.parametrize("expect_commit", [True, False])
def test_a_direct_phase_starts_its_role(home: Path, expect_commit: bool) -> None:
    with role_weights({"worker": 4}):
        path = _phase(home, CODER, expect_commit=expect_commit)
    assert _stamp(path) == (4.0, True, "worker", None)


def test_a_lander_starts_its_role(home: Path) -> None:
    with role_weights({"worker": 4}):
        path = boot_turn(home, CODER, epic_work=LANDER)
    assert _stamp(path) == (4.0, True, "worker", None)


def test_a_phase_that_plans_first_weighs_what_a_planner_does(home: Path) -> None:
    with role_weights(ROLE_WEIGHTS):
        # The second boot is a re-exec, which has used up the launch values.
        for epic_work in (PHASE, None):
            path = boot_turn(home, ROOT, epic_work=epic_work)
            assert _stamp(path) == (1.0, False, "default", None)
            assert read_turn(path)["phase_bead_id"] == "sase-9.1"
        with machine(5):
            assert try_admit(path)
            coder = _coder(home, path)
            assert _stamp(coder) == (4.0, True, "worker", CODER)
            assert try_admit(coder)
    assert occupied() == {ROOT: 1.0, CODER: 4.0}


def test_copied_bead_ids_do_not_start_a_role(home: Path) -> None:
    root = planner(home, **PHASE)
    with role_weights(ROLE_WEIGHTS):
        path = boot_turn(home, LATER, plan=attach_plan(root, role="1"))
    assert read_turn(path)["phase_bead_id"] == "sase-9.1"
    assert _stamp(path) == (1.0, False, "default", ROOT)


def test_a_coder_starts_beside_a_gate_that_still_holds_the_planner(
    home: Path,
) -> None:
    root = planner(home)
    with role_weights(ROLE_WEIGHTS):
        coder = _coder(home, root)
    assert _stamp(coder) == (4.0, True, "worker", CODER)

    with machine(4):
        assert not try_admit(coder)
        finish(root)
        assert try_admit(coder)
    assert occupied() == {CODER: 4.0}


def test_five_units_fit_the_coder_and_the_open_gate(home: Path) -> None:
    root = planner(home)
    with role_weights(ROLE_WEIGHTS):
        coder = _coder(home, root)
    with machine(5):
        assert try_admit(coder)
    assert occupied() == {ROOT: 1.0, CODER: 4.0}


@pytest.mark.parametrize("prefix", ["", "%queue(weight=4)\n"])
def test_the_coders_later_turns_keep_its_weight_and_claim(
    home: Path, prefix: str
) -> None:
    root = planner(home)
    with role_weights(ROLE_WEIGHTS):
        coder = _coder(home, root)
        with machine(5):
            assert try_admit(coder)
        # Questions, custom gates, pipes, and monitors all attach to the
        # session's first turn and name the turn before them.
        later = boot_turn(
            home,
            LATER,
            plan=attach_plan(root, coder, role="code"),
            prompt=f"{prefix}Continue",
        )
    assert _stamp(later) == (4.0, True, "worker", CODER)
    with machine(5):
        assert try_admit(later)
        assert occupied() == {ROOT: 1.0, CODER: 4.0}


def test_a_prompt_weight_beats_the_role_and_its_followups_keep_it(home: Path) -> None:
    root = planner(home)
    with role_weights(ROLE_WEIGHTS):
        coder = _coder(home, root, prompt="%q(w=2)\nImplement")
        later = boot_turn(home, LATER, plan=attach_plan(root, coder, role="1"))
        heavier = boot_turn(
            home,
            "20261229120300",
            plan=attach_plan(root, later, role="2"),
            prompt="%q(w=3)\nContinue",
        )
    assert _stamp(coder) == (2.0, True, "worker", CODER)
    assert _stamp(later) == (2.0, True, "worker", CODER)
    assert _stamp(heavier) == (3.0, True, "worker", "20261229120300")


def test_an_unreadable_predecessor_falls_back_to_the_attach_parent(
    home: Path,
) -> None:
    root = planner(home, queue_weight=2.0)
    gone = turn_dir(home, "20261229115900")
    with role_weights({}):
        path = boot_turn(home, LATER, plan=attach_plan(root, gone, role="1"))
    assert _stamp(path) == (2.0, False, "default", ROOT)


def test_a_re_exec_keeps_the_settled_weight_and_claim(home: Path) -> None:
    root = planner(home)
    with role_weights(ROLE_WEIGHTS):
        before = _stamp(_coder(home, root))
        phase = _phase(home, LATER)
    # The setting changed and the launch values are used up by the second boot.
    with role_weights({"worker": 7}):
        assert _stamp(_coder(home, root)) == before
        assert _stamp(boot_turn(home, LATER)) == _stamp(phase)
    assert _stamp(phase) == (4.0, True, "worker", None)


def test_a_person_joining_a_session_keeps_its_claim(home: Path) -> None:
    root = planner(home)
    plan = attach_plan(root, role="1", host_composed=False)
    with role_weights(ROLE_WEIGHTS):
        path = boot_turn(home, LATER, plan=plan, prompt="%q(w=3)\nHelp")
    assert _stamp(path) == (3.0, True, "default", ROOT)


@pytest.mark.parametrize("expect_commit", [True, False])
def test_a_standalone_coder_is_still_a_coder(
    home: Path, tmp_path: Path, expect_commit: bool
) -> None:
    from tests.test_commit_expectation_plan_optout import (
        TALE_REF,
        _direct_approval_env,
        _tale,
    )

    env = _direct_approval_env(
        _tale(tmp_path, expect_commit=expect_commit), plan_ref=TALE_REF
    )
    role = consume_queue_weight_role_env(env)
    assert role == "worker"
    assert SASE_QUEUE_WEIGHT_ROLE_ENV not in env

    planner(home)
    with role_weights(ROLE_WEIGHTS):
        coder = boot_turn(home, CODER, role=role)
    assert _stamp(coder) == (4.0, True, "worker", None)
    with machine(5):
        assert try_admit(coder)
    assert occupied() == {ROOT: 1.0, CODER: 4.0}


def test_a_budget_of_one_runs_a_heavy_coder_alone(home: Path) -> None:
    small = planner(home, queue_weight=0.25)
    with role_weights(ROLE_WEIGHTS):
        coder = boot_turn(home, CODER, prompt="%q:1\nImplement", role="worker")
    with machine(2):
        assert not try_admit(coder, capacity=1)
        finish(small)
        assert try_admit(coder, capacity=1)


@pytest.mark.parametrize("case", RELAUNCHED_ROLES)
def test_a_new_attempt_is_told_its_role(home: Path, case: str) -> None:
    meta, role = RELAUNCHED_ROLES[case]
    env = relaunch_queue_weight_role_env(meta)
    assert env == ({SASE_QUEUE_WEIGHT_ROLE_ENV: role} if role else {})
    with role_weights(ROLE_WEIGHTS):
        # Nothing but the role says what the new attempt is.
        told = consume_queue_weight_role_env(env)
        assert _stamp(boot_turn(home, CODER, role=told))[0] == (
            4.0 if role == "worker" else 1.0
        )
        light = boot_turn(home, LATER, role=told, prompt="%q(w=0.5)\nGo")
    assert _stamp(light)[0] == 0.5


# -- successors in the same process ------------------------------------------


def _successor(root: Path, *, prompt: str = "Implement", suffix: str = "--code") -> str:
    return create_followup_artifacts(
        "proj",
        # The loop's launch metadata says nothing about later turns.
        {"name": "s--plan", "agent_session": "s", "queue_weight": 1.0},
        suffix,
        root.name,
        agent_name_override=f"s{suffix}",
        workflow_name="s",
        prev_artifacts_dir=str(root),
        prompt_queue_weight=prompt_queue_weight(prompt),
    )


def _loop(root: Path, successor: str, prompt: str = "Implement") -> tuple[Any, Any]:
    ctx = SimpleNamespace(
        artifacts_dir=str(root), cl_name="cl", agent_meta={}, project_name="proj"
    )
    return ctx, SimpleNamespace(current_artifacts_dir=successor, current_prompt=prompt)


def test_a_planner_phases_coder_takes_a_claim_in_the_same_process(home: Path) -> None:
    phase = planner(home, **PHASE, **own_process_fields())
    with role_weights(ROLE_WEIGHTS):
        coder = _successor(phase)
    own_key = Path(coder).name
    assert _stamp(coder) == (4.0, True, "worker", own_key)
    ctx, state = _loop(phase, coder)
    with machine(4):
        admit_inprocess_successor(ctx, state)
    assert occupied() == {own_key: 4.0}
    assert _stamp(phase) == (1.0, False, None, own_key)


def test_a_phases_coder_keeps_the_claim_in_the_same_process(home: Path) -> None:
    phase = planner(
        home,
        queue_weight=4.0,
        queue_weight_explicit=True,
        queue_weight_role="worker",
        **own_process_fields(),
    )
    with role_weights(ROLE_WEIGHTS):
        coder = _successor(phase)
    assert _stamp(coder) == (4.0, True, "worker", ROOT)
    assert read_turn(coder)["run_started_at"]
    assert occupied() == {ROOT: 4.0}


@pytest.mark.parametrize(
    ("prompt", "weight"), [("%q(w=0)\nImplement", 0.0), ("%q(w=0.5)\nImplement", 0.5)]
)
def test_a_lighter_successor_starts_at_once(
    home: Path, prompt: str, weight: float
) -> None:
    root = planner(home, **own_process_fields())
    with role_weights(ROLE_WEIGHTS):
        coder = _successor(root, prompt=prompt)
    assert _stamp(coder) == (weight, True, "worker", ROOT)
    assert read_turn(coder)["run_started_at"]


def test_a_heavier_successor_is_admitted_and_counted_once(home: Path) -> None:
    root = planner(home, **own_process_fields())
    with role_weights(ROLE_WEIGHTS):
        coder = _successor(root)
    own_key = Path(coder).name
    assert _stamp(coder) == (4.0, True, "worker", own_key)
    assert "run_started_at" not in read_turn(coder)

    ctx, state = _loop(root, coder)
    with machine(4):
        admit_inprocess_successor(ctx, state)
    assert read_turn(coder)["run_started_at"]
    assert occupied() == {own_key: 4.0}
    # The planner has its real weight back, on the coder's claim.
    restored = read_turn(root)
    assert _stamp(root) == (1.0, False, None, own_key)
    assert "monitor_queue_weight_overridden" not in restored
    assert ctx.agent_meta["runner_claim_owner_key"] == own_key

    # The coder's next turn in the loop continues the coder, not the planner.
    with role_weights(ROLE_WEIGHTS):
        later = _successor(Path(coder), suffix="--1")
    assert _stamp(later) == (4.0, True, "worker", own_key)
    assert read_turn(later)["run_started_at"]


def test_a_killed_wait_gives_the_planner_its_weight_back(home: Path) -> None:
    root = planner(home, **own_process_fields())
    with role_weights(ROLE_WEIGHTS):
        coder = _successor(root)
    seen: list[dict[str, float]] = []

    def wait(*_args: Any, **_kwargs: Any) -> str:
        seen.append(occupied())
        raise SystemExit(143)

    ctx, state = _loop(root, coder)
    with (
        patch("sase.axe.run_agent_successor_admission.wait_for_runner_slot", wait),
        pytest.raises(SystemExit),
    ):
        admit_inprocess_successor(ctx, state)
    assert seen == [{}]
    assert _stamp(root) == (1.0, False, None, ROOT)


def test_the_successors_own_budget_reaches_admission(home: Path) -> None:
    root = planner(home, **own_process_fields())
    prompt = "%q(1, p=3)\nImplement"
    with role_weights(ROLE_WEIGHTS):
        coder = _successor(root, prompt=prompt)
    ctx, state = _loop(root, coder, prompt)
    with patch("sase.axe.run_agent_successor_admission.wait_for_runner_slot") as wait:
        admit_inprocess_successor(ctx, state)
    assert wait.call_args.kwargs["wait_runners"] == 1
    assert wait.call_args.kwargs["wait_priority"] == 3


def _approve_in_process(home: str, timestamp: str, barrier: Any, results: Any) -> None:
    """One runner whose planner is approved at the same moment as another's."""
    os.environ["SASE_HOME"] = home
    root = planner(
        Path(home), timestamp, name=f"{timestamp}--plan", **own_process_fields()
    )
    with role_weights(ROLE_WEIGHTS):
        coder = create_followup_artifacts(
            "proj",
            read_turn(root),
            "--code",
            timestamp,
            agent_name_override=f"{timestamp}--code",
            workflow_name=timestamp,
            prev_artifacts_dir=str(root),
        )
    ctx, state = _loop(root, coder)
    barrier.wait(timeout=30)
    with (
        patch("sase.axe.run_agent_wait_slots.get_max_running_agents", return_value=4),
        patch("sase.axe.run_agent_wait_slots._RUNNER_SLOT_POLL_INTERVAL", 0.05),
    ):
        admit_inprocess_successor(ctx, state)
    results.put(("started", occupied()))
    finish(Path(coder))
    finish(root)


def test_two_simultaneous_approvals_start_one_coder_at_a_time(home: Path) -> None:
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    results = context.Queue()
    runners = [
        context.Process(
            target=_approve_in_process, args=(str(home), stamp, barrier, results)
        )
        for stamp in ("20261229130000", "20261229130001")
    ]
    for runner in runners:
        runner.start()
    seen = [results.get(timeout=90) for _ in runners]
    for runner in runners:
        runner.join(timeout=30)
        assert runner.exitcode == 0
    # Each coder saw only its own four units, and no planner claim is left.
    assert [list(claims.values()) for _, claims in seen] == [[4.0], [4.0]]


# -- gate and monitor members ------------------------------------------------


def test_gate_and_monitor_members_carry_the_role(home: Path) -> None:
    from sase.gate_turn.member import _GATE_INHERITED_METADATA_FIELDS
    from sase.monitor.member import _MONITOR_INHERITED_METADATA_FIELDS
    from sase.turns.member import create_agent_session_turn_member

    coder = write_turn(
        home,
        CODER,
        {
            "name": "s--code",
            "agent_session": "s",
            "agent_session_role": "code",
            "queue_weight": 4.0,
            "queue_weight_explicit": True,
            "agent_role": "worker",
            "runner_claim_owner_key": CODER,
        },
    )
    for kind, fields in (
        ("gate", _GATE_INHERITED_METADATA_FIELDS),
        ("monitor", _MONITOR_INHERITED_METADATA_FIELDS),
    ):
        member = create_agent_session_turn_member(
            "proj",
            read_turn(coder),
            agent_session="s",
            suffix=f"--{kind}",
            prev_artifacts_timestamp=CODER,
            workspace_num=None,
            turn_kind=kind,
            agent_session_role=kind,
            inherited_metadata_fields=fields,
        )
        assert _stamp(member) == (4.0, True, "worker", CODER)


@pytest.mark.parametrize("ending", ["admitted", "killed", "canceled"])
def test_the_loop_admits_a_turn_before_its_provider_runs(
    tmp_path: Path, ending: str
) -> None:
    from sase.agent.bead_cancel import BeadCanceledError
    from tests._axe_run_agent_runner_retry_helpers import (
        EXEC,
        WorkflowResult,
        base_patches,
        run_main,
    )

    order: list[str] = []
    patches = base_patches(str(tmp_path / "artifacts"))

    def admit(_ctx: Any, _state: Any) -> None:
        order.append("admit")
        if ending == "killed":
            patches[f"{EXEC}.was_killed"].return_value = True
            raise SystemExit(143)
        if ending == "canceled":
            raise BeadCanceledError(
                SimpleNamespace(reason="sase-9 was canceled")  # type: ignore[arg-type]
            )

    def execute(*_args: Any, **_kwargs: Any) -> WorkflowResult:
        order.append("provider")
        return WorkflowResult("success")

    patches[f"{EXEC}.get_retry_config"] = lambda *_args: None
    patches[f"{EXEC}.admit_inprocess_successor"] = admit
    patches["sase.macro.workflow_runner.execute_workflow"] = execute
    run_main(patches, tmp_path)
    assert order == (["admit", "provider"] if ending == "admitted" else ["admit"])
    done = tmp_path / "artifacts" / "done.json"
    if ending == "killed":
        # Nobody asked for this stop, so the run leaves its records open.
        assert not done.exists()
        return
    assert json.loads(done.read_text("utf-8"))["outcome"] == (
        "completed" if ending == "admitted" else "stopped"
    )


@pytest.mark.parametrize(("capacity", "share"), [("0.75x", 0.75), ("5/8", 0.625)])
def test_queued_worker_refreshes_only_its_role_budget(
    home: Path, capacity: str, share: float
) -> None:
    from sase.core.runner_slots import (
        collect_runner_slot_records,
        runner_capacity_snapshot,
    )

    settings = {"worker": {"weight": 4, "capacity": capacity}}
    with (
        patch(
            "sase.core.runner_slots._queue_weight._role_config", return_value=settings
        ),
        machine(2),
    ):
        worker = _phase(home, CODER)
        assert not try_admit(worker)
        marker = worker / "waiting.json"
        parked = json.loads(marker.read_text())
        assert parked["queue_capacity_from_role"]
        assert parked["queue_capacity_multiplier"] == share
        # A second runner scanning the parked worker sees the same cap.
        snapshot = runner_capacity_snapshot(
            collect_runner_slot_records(), lambda _: True, effective_limit=2
        )
        assert snapshot["waiters"][0]["admission_limit"] == 2
        settings["worker"] = {"weight": 1, "capacity": 8}
        assert not try_admit(worker)
        updated = json.loads(marker.read_text())
        assert "queue_capacity_multiplier" not in updated
        assert updated["queue_capacity"] == 8
        assert updated["slot_requested_at"] == parked["slot_requested_at"]
        assert updated["queue_weight"] == 4
        settings["worker"] = {"weight": 1}
        assert not try_admit(worker)
        assert "queue_capacity_from_role" not in json.loads(marker.read_text())
    with machine(4):
        assert try_admit(worker)
        assert occupied() == {CODER: 4.0}


@pytest.mark.parametrize("typed", [False, True])
def test_inprocess_worker_admission_uses_the_live_role_unless_typed(
    home: Path, typed: bool
) -> None:
    from sase.axe.run_agent_wait_slots import try_claim_runner_slot_without_parking

    root = planner(home, **own_process_fields())
    # The other agent must not be among the planner's released process records.
    planner(
        home,
        LATER,
        queue_weight=12.0,
        pid=os.getppid(),
        runner_claim_owner_key=LATER,
        agent_session="other",
        name="other",
    )
    prompt = "%q:20 Implement" if typed else "Implement"
    settings = {"worker": {"weight": 4, "capacity": "0.75x"}}
    with (
        patch(
            "sase.core.runner_slots._queue_weight._role_config", return_value=settings
        ),
        machine(20),
    ):
        coder = _successor(root, prompt=prompt)
        ctx, state = _loop(root, coder, prompt)

        def wait(*args: Any, **kwargs: Any) -> str:
            started = try_claim_runner_slot_without_parking(*args, **kwargs)
            if not typed:
                assert started is None
                settings["worker"]["capacity"] = "0.8x"
                started = try_claim_runner_slot_without_parking(*args, **kwargs)
            assert started is not None
            return started

        with patch("sase.axe.run_agent_successor_admission.wait_for_runner_slot", wait):
            admit_inprocess_successor(ctx, state)
    assert occupied() == {LATER: 12.0, Path(coder).name: 4.0}
