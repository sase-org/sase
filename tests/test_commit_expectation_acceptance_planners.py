"""Planner-first anchors: large phases and tasks hand the assignment to a coder.

The planning turn itself is never stamped, so an epic proposal or a rejected
plan gate stays silent and only the approved tale's coder owes a commit.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.ace.tui.models.agent_commit_expectation import load_agent_commit_expectation
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    MODE_OPTIONAL,
    MODE_REQUIRED,
    SASE_COMMIT_EXPECTATION_ENV,
    SOURCE_ROLE_CODE,
    apply_followup_commit_expectation,
    consume_commit_expectation_request,
)
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.bead.model import PhaseSize
from sase.bead.work import task_work_segment_env
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_STATUS_FILENAME,
)
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.monitor.settlement import settle_monitor_commit_expectation
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.service import create_gate
from tests._commit_expectation_acceptance_helpers import (
    PROJECT,
    commit_marker,
    epic_envs,
    finalize,
    launch_stamp,
    make_turn,
    notes_fixture,  # noqa: F401 (registers the ``notes`` fixture)
    open_assigned_beads,  # noqa: F401 (registers the autouse fixture)
    our_notifications,
    read_meta,
    settled_status,
    write_meta,
)
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    gate_spec,
    make_gate_turn_member,
)


def test_xlarge_child_epic_planner_and_completed_monitor_are_silent(
    notes: list[tuple[str, str, str]],
) -> None:
    planner_env, _land_env = epic_envs(True, sizes=(PhaseSize.XLARGE,))
    assert launch_stamp(planner_env) is None
    planner = make_turn("20261215101000", None, name="e1.1", phase_bead_id="e1.1")
    finalize(planner, "epic_approved")

    monitor = make_turn(
        "20261215101100",
        None,
        name="e1.1--mon",
        parent_timestamp=planner.name,
        monitor_starter_artifacts_dir=str(planner),
        role_suffix="mon",
        monitor_state="completed",
        monitor_followup_outcome="completed",
        phase_bead_id="e1.1",
    )
    settle_monitor_commit_expectation(str(monitor))

    for turn in (planner, monitor):
        assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
        assert load_agent_commit_expectation(str(turn)) is None
    assert our_notifications() == [] and notes == []


@pytest.mark.parametrize("committed", [True, False], ids=["commit", "clean"])
def test_large_phase_tale_coder_starts_a_fresh_required_assignment(
    notes: list[tuple[str, str, str]],
    committed: bool,
) -> None:
    planner_env, _land_env = epic_envs(True, sizes=(PhaseSize.LARGE,))
    assert launch_stamp(planner_env) is None
    planner = make_turn("20261215102000", None, name="e1.1", phase_bead_id="e1.1")
    base_meta = read_meta(planner)
    coder_dir = Path(
        create_followup_artifacts(
            PROJECT,
            base_meta,
            "--gate",
            planner.name,
            agent_name_override="e1.1--gate",
            workflow_name="e1.1",
            agent_session_role="code",
            stamp_creating_process=False,
            prev_artifacts_dir=str(planner),
            timestamp="20261215102100",
        )
    )
    coder_meta = read_meta(coder_dir)
    apply_followup_commit_expectation(
        coder_meta,
        base_meta,
        agent_session_role="code",
        predecessor="e1.1",
    )
    write_meta(coder_dir, coder_meta)

    stamp = coder_meta[COMMIT_EXPECTATION_FIELD]
    assert stamp["mode"] == MODE_REQUIRED and stamp["source"] == SOURCE_ROLE_CODE
    assert coder_meta["phase_bead_id"] == "e1.1"
    if committed:
        (coder_dir / "commit_results.json").write_text(
            json.dumps([commit_marker()]), encoding="utf-8"
        )
    finalize(coder_dir)

    assert settled_status(coder_dir) == ("met" if committed else "unexplained")
    if committed:
        assert our_notifications() == []
        assert notes == []
    else:
        assert len(our_notifications()) == 1
        assert notes[0][1] == "e1.1"
        assert notes[0][2].startswith("NO COMMIT (unexplained):")


def test_large_phase_opted_out_tale_starts_optional_and_settles_quietly(
    tmp_path: Path,
    notes: list[tuple[str, str, str]],
) -> None:
    from sase.axe.commit_expectation_plan import tale_coder_commit_expectation_env

    planner_env, _land_env = epic_envs(True, sizes=(PhaseSize.LARGE,))
    assert launch_stamp(planner_env) is None
    planner = make_turn("20261215103000", None, name="e1.1", phase_bead_id="e1.1")
    tale_path = tmp_path / "opted-out-tale.md"
    tale_path.write_text(
        "---\ntier: tale\ntitle: Verify rollout\ngoal: Verify rollout\n"
        "size: small\nexpect_commit: false\n---\n# Plan\nRun the checks.\n",
        encoding="utf-8",
    )
    request_env = tale_coder_commit_expectation_env(
        tale_path, plan_ref="plan:202612/opted-out-tale.md"
    )
    base_meta = read_meta(planner)
    coder_dir = Path(
        create_followup_artifacts(
            PROJECT,
            base_meta,
            "--gate",
            planner.name,
            agent_name_override="e1.1--gate",
            workflow_name="e1.1",
            agent_session_role="code",
            stamp_creating_process=False,
            prev_artifacts_dir=str(planner),
            timestamp="20261215103100",
        )
    )
    coder_meta = read_meta(coder_dir)
    apply_followup_commit_expectation(
        coder_meta,
        base_meta,
        agent_session_role="code",
        predecessor="e1.1",
        request=consume_commit_expectation_request(request_env),
    )

    stamp = coder_meta[COMMIT_EXPECTATION_FIELD]
    assert stamp["mode"] == MODE_OPTIONAL
    assert stamp["source"] == "plan:202612/opted-out-tale.md"
    assert coder_meta["phase_bead_id"] == "e1.1"
    write_meta(coder_dir, coder_meta)
    finalize(coder_dir)

    assert settled_status(coder_dir) == "optional_none"
    assert our_notifications() == [] and notes == []


def test_large_phase_rejected_plan_gate_is_silent(
    gate_home: Path,
    notes: list[tuple[str, str, str]],
) -> None:
    planner_env, _land_env = epic_envs(True, sizes=(PhaseSize.LARGE,))
    assert launch_stamp(planner_env) is None
    planner = make_turn("20261215104000", None, name="lane", phase_bead_id="e1.1")
    finalize(planner, "gated")
    turn = {**DEFAULT_TURN, "branches": {"reject": {"prompt": None}}}
    gate = create_gate(gate_spec("lane-review", turn=turn))
    member = Path(
        make_gate_turn_member(
            "lane-review",
            gate.bundle_path,
            turn=turn,
            creator_agent="lane",
            creator_meta=read_meta(planner),
            prev_artifacts_timestamp=planner.name,
        )
    )
    execute_gate_selection(gate.bundle_path, ["reject"], {}, source="test")
    record = read_gate_turn_marker(PROJECT, str(member))
    assert record is not None

    settle_gate_turn(record, gate_state="answered", reason="gate rejected")

    for artifact in (planner, member):
        assert not (artifact / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
        assert load_agent_commit_expectation(str(artifact)) is None
    assert our_notifications() == [] and notes == []


def test_large_task_planner_is_unstamped_when_proposing_an_epic(
    notes: list[tuple[str, str, str]],
) -> None:
    (env,) = task_work_segment_env("sase-42", size=PhaseSize.LARGE)
    assert SASE_COMMIT_EXPECTATION_ENV not in env
    assert launch_stamp(env) is None
    turn = make_turn("20261215105000", None, name="sase-42", bead_id="sase-42")
    finalize(turn, "epic_approved")

    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
    assert load_agent_commit_expectation(str(turn)) is None
    assert our_notifications() == [] and notes == []
