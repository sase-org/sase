"""Monitor and gate chain anchors: one assignment settled across several turns."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.ace.tui.models.agent_commit_expectation import (
    COMMIT_EXPECTATION_LOUD_STYLE,
    COMMIT_EXPECTATION_QUIET_STYLE,
    load_agent_commit_expectation,
)
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    MODE_OPTIONAL,
    SOURCE_WORK_TASK_BEAD,
)
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.bead.work import task_work_segment_env
from sase.finalizers.commit_expectation_publish import (
    publish_commit_expectation_outcome,
)
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_STATUS_FILENAME,
    latest_commit_expectation_record,
)
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.monitor.settlement import settle_monitor_commit_expectation
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.service import create_gate
from tests._commit_expectation_acceptance_helpers import (
    PLAN_REF,
    PROJECT,
    advise,
    commit_marker,
    epic_envs,
    finalize,
    launch_stamp,
    make_turn,
    notes_fixture,  # noqa: F401 (registers the ``notes`` fixture)
    open_assigned_beads,  # noqa: F401 (registers the autouse fixture)
    our_notifications,
    read_meta,
    settled_line,
    settled_status,
    write_meta,
)
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    gate_spec,
    make_gate_turn_member,
)


def _monitor_payload(
    *, next_action: str | None = None, completion: str | None = None
) -> dict[str, Any]:
    """Return the slice of a staged monitor launch payload the advisory reads."""
    resources = {"prepared_intent_ref": completion} if completion else {}
    return {
        "workspace": {"claim_context": {"suffix": "--mon", "next_action": next_action}},
        "resources": resources,
    }


def test_commit_then_completed_verification_monitor_is_met(
    notes: list[tuple[str, str, str]],
) -> None:
    (phase_env, _land) = epic_envs(True)
    stamp = launch_stamp(phase_env)
    assert stamp is not None
    starter = make_turn(
        "20261215100000", stamp, markers=[commit_marker()], phase_bead_id="e1.1"
    )
    finalize(starter, "monitored")
    assert settled_status(starter) == "pending"

    member_dir = Path(
        create_followup_artifacts(
            PROJECT,
            read_meta(starter),
            "--mon",
            starter.name,
            agent_name_override="e1.1--mon",
            workflow_name="e1.1",
            agent_session_role="monitor",
            stamp_creating_process=False,
            prev_artifacts_dir=str(starter),
            timestamp="20261215100100",
        )
    )
    member_meta = read_meta(member_dir)
    assert (
        member_meta[COMMIT_EXPECTATION_FIELD]["assignment_id"]
        == (stamp["assignment_id"])
    )
    member_meta.update(
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="completed",
        monitor_followup_outcome="launched",
    )
    write_meta(member_dir, member_meta)
    settle_monitor_commit_expectation(str(member_dir))
    assert settled_status(member_dir) == "pending"

    resumed = make_turn(
        "20261215100200",
        member_meta[COMMIT_EXPECTATION_FIELD],
        parent_timestamp=member_dir.name,
        phase_bead_id="e1.1",
    )
    assert advise(resumed) is None
    finalize(resumed)

    assert settled_status(resumed) == "met"
    assert settled_status(starter) == "met"
    assert our_notifications() == [] and notes == []


def test_prepared_completion_commit_settles_met_without_an_advisory(
    notes: list[tuple[str, str, str]],
) -> None:
    (env,) = task_work_segment_env("sase-42")
    stamp = launch_stamp(env)
    assert stamp is not None and stamp["source"] == SOURCE_WORK_TASK_BEAD
    starter = make_turn("20261215100000", stamp, name="sase-42", bead_id="sase-42")

    # A staged prepared-completion monitor leaves the verdict to its member.
    assert advise(starter, staged_monitor=_monitor_payload(completion="i-1")) is None
    finalize(starter, "monitored")
    # The host commits the prepared declaration into the starter's receipts.
    (starter / "commit_results.json").write_text(json.dumps([commit_marker()]))
    member = make_turn(
        "20261215100100",
        {**stamp, "inherited_from": "sase-42"},
        name="sase-42",
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="completed",
        monitor_followup_outcome="host-completed",
    )
    settle_monitor_commit_expectation(str(member))

    assert settled_status(member) == "met"
    assert our_notifications() == [] and notes == []


def test_stopped_monitor_chain_warns_once_across_replays(
    notes: list[tuple[str, str, str]],
) -> None:
    """Regression anchor sase-1ra.11.1.1: the polling monitor was stopped."""
    (phase_env, _land) = epic_envs(True)
    stamp = launch_stamp(phase_env)
    assert stamp is not None
    starter = make_turn("20261215100000", stamp, phase_bead_id="e1.1")
    assert (
        advise(starter, staged_monitor=_monitor_payload(next_action="#resume")) is None
    )
    finalize(starter, "monitored")
    member = make_turn(
        "20261215100100",
        {**stamp, "inherited_from": "e1.1"},
        parent_timestamp=starter.name,
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="stopped",
        monitor_next_action="#resume",
        monitor_followup_outcome="suppressed",
        phase_bead_id="e1.1",
    )

    settle_monitor_commit_expectation(str(member))

    found = latest_commit_expectation_record(starter)
    assert found is not None and found[0] == member
    assert found[1].status.cause == "ended at --mon stopped"
    assert settled_line(member) == "NO COMMIT (unexplained): ended at --mon stopped"
    view = load_agent_commit_expectation(str(member))
    assert view is not None and view.style == COMMIT_EXPECTATION_LOUD_STYLE
    assert len(our_notifications()) == 1
    assert [text for _p, _b, text in notes] == [
        "NO COMMIT (unexplained): ended at --mon stopped (agent e1.1)"
    ]

    # A replayed settlement, a copied marker, and a direct republish of the
    # same assignment never re-settle or warn again.
    before = (member / COMMIT_EXPECTATION_STATUS_FILENAME).read_text()
    (member / "commit_results.json").write_text(json.dumps([commit_marker()]))
    settle_monitor_commit_expectation(str(member))
    publish_commit_expectation_outcome(member)
    assert (member / COMMIT_EXPECTATION_STATUS_FILENAME).read_text() == before
    assert len(our_notifications()) == 1 and len(notes) == 1


def test_phase_worker_chain_ending_at_a_rejected_gate_warns_once(
    gate_home: Path, notes: list[tuple[str, str, str]]
) -> None:
    """Requirement A4: a rejected gate with no follow-up ends the chain."""
    (phase_env, _land) = epic_envs(True)
    stamp = launch_stamp(phase_env)
    assert stamp is not None
    starter = make_turn("20261215100000", stamp, phase_bead_id="e1.1")
    finalize(starter, "gated")
    assert settled_status(starter) == "pending"
    turn = {**DEFAULT_TURN, "branches": {"reject": {"prompt": None}}}
    gate = create_gate(gate_spec("e1-1-review", turn=turn))
    member = Path(
        make_gate_turn_member(
            "e1-1-review",
            gate.bundle_path,
            turn=turn,
            creator_agent="e1.1",
            creator_meta=read_meta(starter),
            prev_artifacts_timestamp=starter.name,
        )
    )
    assert (
        read_meta(member)[COMMIT_EXPECTATION_FIELD]["assignment_id"]
        == (stamp["assignment_id"])
    )
    execute_gate_selection(gate.bundle_path, ["reject"], {}, source="test")
    record = read_gate_turn_marker(PROJECT, str(member))
    assert record is not None

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    found = latest_commit_expectation_record(starter)
    assert found is not None and found[0] == member
    cause = "ended at --gate answered reject (no follow-up)"
    assert found[1].status.cause == cause
    assert settled_line(starter) == f"NO COMMIT (unexplained): {cause}"
    view = load_agent_commit_expectation(str(member))
    assert view is not None and view.style == COMMIT_EXPECTATION_LOUD_STYLE
    assert len(our_notifications()) == 1
    assert [(bead, text) for _p, bead, text in notes] == [
        ("e1.1", f"NO COMMIT (unexplained): {cause} (agent lane--gate)")
    ]

    settle_gate_turn(record, gate_state="answered", reason="replayed")
    assert len(our_notifications()) == 1 and len(notes) == 1


def test_opted_out_phases_survive_the_truthy_copy_loop(
    notes: list[tuple[str, str, str]],
) -> None:
    committing_env, clean_env, _land = epic_envs(
        False, False, phase_plan_ids={"e1.1": "verify", "e1.2": "smoke"}
    )
    committing = launch_stamp(committing_env)
    clean = launch_stamp(clean_env)
    assert committing is not None and clean is not None
    assert (committing["mode"], clean["mode"]) == (MODE_OPTIONAL, MODE_OPTIONAL)
    assert clean["source"] == f"{PLAN_REF}#smoke"

    committed = make_turn("20261215100000", committing, markers=[commit_marker()])
    finalize(committed)
    assert settled_status(committed) == "met"

    # The optional stamp is "false-looking" (it never demands a commit) but
    # must still ride the truthy-only metadata copy into the monitor member.
    starter = make_turn("20261215100100", clean, name="e1.2", phase_bead_id="e1.2")
    assert advise(starter) is None
    finalize(starter, "monitored")
    member_dir = Path(
        create_followup_artifacts(
            PROJECT,
            read_meta(starter),
            "--mon",
            starter.name,
            agent_name_override="e1.2--mon",
            workflow_name="e1.2",
            agent_session_role="monitor",
            stamp_creating_process=False,
            prev_artifacts_dir=str(starter),
            timestamp="20261215100200",
        )
    )
    member_meta = read_meta(member_dir)
    inherited = member_meta[COMMIT_EXPECTATION_FIELD]
    assert inherited["mode"] == MODE_OPTIONAL
    assert inherited["assignment_id"] == clean["assignment_id"]
    member_meta.update(
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="completed",
        monitor_followup_outcome="host-completed",
    )
    write_meta(member_dir, member_meta)
    settle_monitor_commit_expectation(str(member_dir))

    assert settled_status(member_dir) == "optional_none"
    assert settled_line(member_dir) == "no commit (optional)"
    view = load_agent_commit_expectation(str(member_dir))
    assert view is not None and view.style == COMMIT_EXPECTATION_QUIET_STYLE
    assert our_notifications() == [] and notes == []
