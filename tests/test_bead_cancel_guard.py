"""No automatic start gets past a person's cancel of the bead behind it."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent.bead_cancel import (
    BeadCanceledError,
    accept_canceled_bead,
    cancel_stops_agents,
    canceled_start,
    refuse_canceled_spawn,
)
from sase.agent.hijack.spawn_guard import HijackLatchedError
from sase.agent.launch_bead import (
    LAUNCH_BEAD_CLOSE_EVENT_FIELD,
    LAUNCH_BEAD_ID_FIELD,
    launch_bead_env,
    launch_close_events,
)
from sase.agent.start_refusal import StartRefusedError
from sase.bead.changes.origin import BeadEventOrigin, bead_event_origin
from sase.running_field import WorkspaceClaimError
from sase.turns.followup import TurnFollowupWorkspace, launch_turn_followup
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)

# --- The question every start asks ---------------------------------------------


@pytest.mark.parametrize("origin", ["human", "bridge"])
def test_a_persons_cancel_forbids_the_next_turn(
    world: CancelWorld, origin: BeadEventOrigin
) -> None:
    task = world.task()
    turn = world.turn(task)
    assert canceled_start(turn) is None

    event = world.cancel(task, origin=origin)

    canceled = canceled_start(turn)
    assert canceled is not None
    assert (canceled.canceled_bead_id, canceled.close_event_id) == (task, event)
    assert canceled.reason == f"bead {task} was canceled, so nothing new starts for it"


def test_a_persons_cancel_stops_a_follower_from_starting(world: CancelWorld) -> None:
    task = world.task()
    env = launch_bead_env(task, follows=[task])
    refuse_canceled_spawn(PROJECT, env, None)

    world.cancel(task, origin="human")

    with pytest.raises(BeadCanceledError):
        refuse_canceled_spawn(PROJECT, env, None)


@pytest.mark.parametrize("origin", ["agent", "host"])
def test_nobody_elses_cancel_does(world: CancelWorld, origin: BeadEventOrigin) -> None:
    task = world.task()
    world.cancel(task, origin=origin)
    assert canceled_start(world.turn(task)) is None


def test_a_cancel_reaches_the_beads_below_and_names_the_one_canceled(
    world: CancelWorld,
) -> None:
    sponsor = world.task()
    world.cancel(sponsor)
    _epic, phase, _ = world.epic(sponsor)

    canceled = canceled_start(world.turn(phase))

    assert canceled is not None
    assert canceled.reason == (
        f"bead {sponsor} was canceled, so nothing new starts for {phase}"
    )


def test_turns_the_cancel_does_not_cover(world: CancelWorld) -> None:
    kept, canceled, other = world.task(), world.task(), world.task()
    world.cancel(kept, keep_agents=True)
    event = world.cancel(canceled)
    known = {LAUNCH_BEAD_CLOSE_EVENT_FIELD: event}

    assert canceled_start(world.turn(kept)) is None
    assert canceled_start(world.turn(canceled, **known)) is None
    assert canceled_start(world.turn(other)) is None
    assert canceled_start(world.turn()) is None

    old = world.turn(canceled)
    world.store.open(canceled)
    assert canceled_start(old) is None


def test_a_turn_from_before_launch_beads_uses_its_assigned_bead(
    world: CancelWorld,
) -> None:
    task = world.task()
    turn = world.turn(bead_id=task)
    world.cancel(task)
    assert canceled_start(turn) is not None


def test_an_unreadable_store_allows_the_start(
    world: CancelWorld, tmp_path: Path
) -> None:
    task = world.task()
    turn = world.turn(task)
    world.cancel(task)
    world.lose_store(tmp_path)

    assert canceled_start(turn) is None
    refuse_canceled_spawn(PROJECT, launch_bead_env(task), None)


def test_the_setting_turned_off_allows_every_start(world: CancelWorld) -> None:
    task = world.task()
    turn = world.turn(task)
    world.cancel(task)
    world.stops_agents(False)

    assert canceled_start(turn) is None
    refuse_canceled_spawn(PROJECT, launch_bead_env(task), turn)


@pytest.mark.parametrize(
    "config, expected",
    [
        ({"bead": {"cancel": {"stops_agents": True}}}, True),
        ({"bead": {"cancel": {"stops_agents": False}}}, False),
        ({"bead": {"cancel": {"stops_agents": "yes"}}}, False),
        ({"bead": {"cancel": None}}, False),
        ({}, False),
        (None, False),
    ],
)
def test_only_an_exact_true_turns_it_on(
    config: object, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.config.load_merged_config", lambda: config)
    assert cancel_stops_agents() is expected


# --- Launches a person makes on purpose -------------------------------------------


def test_only_a_deliberate_launch_records_a_cancel_above_an_open_bead(
    world: CancelWorld,
) -> None:
    sponsor, closed = world.task(), world.task()
    above = world.cancel(sponsor)
    event = world.cancel(closed)
    epic, phase, _ = world.epic(sponsor)
    beads = [epic, phase, closed, world.task()]
    beads_dir = world.store.beads_dir

    automatic = launch_close_events(beads_dir, beads, deliberate=False)
    deliberate = launch_close_events(beads_dir, beads, deliberate=True)

    assert automatic == {closed: event}
    assert deliberate == {epic: above, phase: above, closed: event}
    refuse_canceled_spawn(PROJECT, launch_bead_env(phase, deliberate[phase]), None)
    with pytest.raises(BeadCanceledError):
        refuse_canceled_spawn(PROJECT, launch_bead_env(phase), None)


def test_a_later_cancel_stops_a_deliberate_launch_again(world: CancelWorld) -> None:
    task = world.task()
    first = world.cancel(task)
    turn = world.turn(task, **{LAUNCH_BEAD_CLOSE_EVENT_FIELD: first})
    world.store.open(task)
    second = world.cancel(task)

    canceled = canceled_start(turn)

    assert canceled is not None and canceled.close_event_id == second


def test_a_person_may_continue_a_turn_and_an_agent_may_not(world: CancelWorld) -> None:
    task = world.task()
    turn = world.turn(bead_id=task)
    event = world.cancel(task)

    with bead_event_origin("agent"):
        accept_canceled_bead(turn)
    assert canceled_start(turn) is not None

    with bead_event_origin("human"):
        accept_canceled_bead(turn)
    assert canceled_start(turn) is None
    meta = read_json(turn, "agent_meta.json")
    assert meta[LAUNCH_BEAD_ID_FIELD] == task
    assert meta[LAUNCH_BEAD_CLOSE_EVENT_FIELD] == event


# --- Spawned agents -----------------------------------------------------------------


def _spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> MagicMock:
    from sase.agent.launch_spawn import spawn_agent_subprocess
    from sase.running_field import ClaimResult

    process = MagicMock(return_value=4321)
    monkeypatch.setattr(
        "sase.core.agent_launch_facade.spawn_prepared_agent_process", process
    )
    monkeypatch.setattr(
        "sase.running_field.claim_workspace",
        lambda *_args, **_kwargs: ClaimResult(success=True),
    )
    monkeypatch.setattr(
        "sase.config.require_agent_owner_identity", lambda: SimpleNamespace()
    )
    project_file = tmp_path / PROJECT / f"{PROJECT}.sase"
    project_file.parent.mkdir(exist_ok=True)
    project_file.write_text("", encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    spawn_agent_subprocess(
        cl_name="cl",
        project_file=str(project_file),
        project_name=PROJECT,
        workspace_dir=str(workspace),
        workspace_num=3,
        workflow_name="ace(run)-1",
        prompt="Do the work.",
        timestamp="20261223_120000",
        **kwargs,
    )
    return process


def test_an_agent_for_a_canceled_bead_is_never_spawned(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    env = launch_bead_env(task)
    _spawn(tmp_path, monkeypatch, extra_env=env).assert_called_once()
    event = world.cancel(task)

    with pytest.raises(BeadCanceledError, match=task):
        _spawn(tmp_path, monkeypatch, extra_env=env)

    # Unrelated agents and a launch that knew of the cancel are not affected.
    _spawn(tmp_path, monkeypatch).assert_called_once()
    _spawn(
        tmp_path, monkeypatch, extra_env=launch_bead_env(task, event)
    ).assert_called_once()


def test_a_successor_is_judged_by_an_older_predecessor(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.hijack.spawn_guard import latch_guard_from_predecessor

    task = world.task()
    predecessor = world.turn(bead_id=task, project_file="/tmp/proj.sase")
    world.cancel(task)

    with pytest.raises(BeadCanceledError):
        _spawn(
            tmp_path,
            monkeypatch,
            latch_guard=latch_guard_from_predecessor(artifacts_dir=predecessor),
        )


# --- Follow-up launches ---------------------------------------------------------------


@pytest.mark.parametrize("refused_at", [1, 2, 3])
def test_no_follow_up_fallback_works_around_a_refusal(
    refused_at: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.bead_cancel import CanceledBead

    module = "sase.turns.followup_launch"
    monkeypatch.setattr(f"{module}._workspace_is_claimed", lambda *_args: True)
    monkeypatch.setattr(f"{module}._workspace_dir_for_num", lambda *_args: "/tmp/zero")
    refusal = BeadCanceledError(CanceledBead("p-1", "p-1", "event-1"))
    attempts: list[int] = []

    def spawn(_prompt: str, _dir: str, num: int, *_rest: object) -> Any:
        attempts.append(num)
        if len(attempts) == refused_at:
            raise refusal
        raise WorkspaceClaimError("busy", workspace_num=num)

    with pytest.raises(BeadCanceledError):
        launch_turn_followup(
            project_name=PROJECT,
            meta_workspace_num=7,
            meta_workspace_dir="/tmp/seven",
            transfer_from_pid=1,
            compose_prompt=lambda _reason: "Continue.",
            spawn=spawn,
            workspace=TurnFollowupWorkspace(
                meta_pairing_reason=lambda *_args: "",
                fresh_claim_reason=lambda *_args: "",
                pool_claim_reason=lambda *_args: "",
                workspace_zero_reason=lambda *_args: "",
            ),
            record_launched=MagicMock(side_effect=AssertionError),
            record_not_launchable=MagicMock(side_effect=AssertionError),
        )

    assert len(attempts) == refused_at


def test_refusals_are_not_the_errors_that_fallbacks_catch() -> None:
    for refusal in (BeadCanceledError, HijackLatchedError):
        assert issubclass(refusal, StartRefusedError)
        assert not issubclass(refusal, (RuntimeError, OSError, ValueError))
        assert not issubclass(refusal, WorkspaceClaimError)


@pytest.mark.parametrize("kind", ["monitor", "gate"])
def test_a_settled_turn_leaves_its_follow_up_unlaunched_without_an_error(
    kind: str, world: CancelWorld
) -> None:
    """Both launchers report the cancel, and settlement records it quietly."""
    from sase.axe.run_agent_helpers_artifacts import update_meta_field
    from sase.gate_turn.followup import launch_gate_followup_agent
    from sase.gate_turn.settlement import _GATE_SETTLEMENT_CONFIG
    from sase.monitor._settlement_followup import _MONITOR_SETTLEMENT_CONFIG
    from sase.monitor.followup import launch_followup_agent
    from sase.turns.settlement import settle_turn_claim_and_followup

    task = world.task()
    turn = world.turn(
        task, agent_session="lane", **{f"{kind}_next_action": "Carry on."}
    )
    world.cancel(task)
    released: list[str | None] = []
    monitor = kind == "monitor"
    launch_kwargs: dict[str, Any] = {"project_name": PROJECT}
    if monitor:
        launch_kwargs.update(
            monitor_state="completed", exit_code=0, elapsed_seconds=1.0, capture=None
        )
    else:
        launch_kwargs.update(
            gate_state="completed", policy=None, envelope={}, response={}
        )

    error = settle_turn_claim_and_followup(
        turn,
        read_json(turn, "agent_meta.json"),
        shell_state="completed",
        project_name=PROJECT,
        config=_MONITOR_SETTLEMENT_CONFIG if monitor else _GATE_SETTLEMENT_CONFIG,
        release_claim=lambda _meta, project: released.append(project),
        launch_followup=(
            launch_followup_agent if monitor else launch_gate_followup_agent
        ),
        launch_kwargs=launch_kwargs,
        update_meta_field=update_meta_field,
    )

    assert error is None
    assert released == [PROJECT]
    meta = read_json(turn, "agent_meta.json")
    assert meta[f"{kind}_followup_outcome"] == "suppressed"
    assert task in meta[f"{kind}_followup_canceled_reason"]
    assert f"{kind}_followup_error" not in meta
    assert f"{kind}_followup_agent" not in meta


# --- In-process successors --------------------------------------------------------------


def test_an_in_process_successor_is_refused_before_it_exists(
    world: CancelWorld, tmp_path: Path
) -> None:
    from sase.axe.run_agent_successor_inprocess import continue_as_inprocess_successor

    task = world.task()
    turn = world.turn(task)
    world.cancel(task)
    create = MagicMock()

    with pytest.raises(BeadCanceledError):
        continue_as_inprocess_successor(
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(current_artifacts_dir=turn),  # type: ignore[arg-type]
            SimpleNamespace(prompt="Continue."),  # type: ignore[arg-type]
            create_artifacts=create,
        )

    create.assert_not_called()


# --- Queued launches -----------------------------------------------------------------------


def test_a_unit_canceled_while_it_waits_is_not_dispatched(
    world: CancelWorld, tmp_path: Path
) -> None:
    from dataclasses import replace

    from sase.core.agent_launch_wire import WaitTargetWire
    from tests._launch_admission_helpers import agent_result, agent_unit, plan, run_plan

    task, free = world.task(), world.task()
    known = world.cancel(free)

    def unit(logical_id: str, bead_id: str, order: int) -> Any:
        waits = [WaitTargetWire(kind="agent", name="builder")]
        built = agent_unit(logical_id, source_order=order, waits=waits)
        return replace(built, payload=replace(built.payload, bead_id=bead_id))

    launch_plan = replace(
        plan(unit("unit-1", task, 0), unit("unit-2", free, 1)),
        selected_project=PROJECT,
    )
    done = False
    dispatched: list[str] = []

    def dispatch(unit: Any, _fingerprint: str) -> Any:
        dispatched.append(unit.logical_id)
        return True, "x", None, [agent_result(tmp_path)]

    def run() -> Any:
        return run_plan(
            tmp_path,
            launch_plan,
            wait_resolver=lambda *_args, **_kwargs: [
                {
                    "target": {"kind": "agent", "name": "builder"},
                    "resolved": done,
                    "outcome": "launched" if done else None,
                }
            ],
            agent_dispatcher=dispatch,
        )

    run()
    assert dispatched == []
    world.cancel(task)
    done = True
    progress, response_dir = run()

    # unit-2's bead was already canceled when its launch was submitted.
    assert dispatched == ["unit-2"]
    assert progress.admission_complete
    journal = "".join(
        path.read_text(encoding="utf-8") for path in response_dir.rglob("*.jsonl")
    )
    entries = [json.loads(line) for line in journal.splitlines()]
    [canceled] = [entry for entry in entries if entry["phase"] == "cancelled"]
    assert canceled["logical_id"] == "unit-1"
    assert task in canceled["message"]
    assert known
