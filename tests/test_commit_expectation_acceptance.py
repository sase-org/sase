"""Cross-phase acceptance anchors for the expected-commit policy (epic sase-1yu).

Each test drives one anchor end to end: a real launch entry point builds the
child env, the runner's stamp helper writes ``commit_expectation``, the
finalize or monitor hook settles it, and the advisory, publication (one
notification and one bead note per assignment), CLI line, and TUI view all
read the result. A regression in any phase's hand-off to the next fails here
even when that phase's own unit tests still pass.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.models.agent_commit_expectation import (
    COMMIT_EXPECTATION_LOUD_STYLE,
    COMMIT_EXPECTATION_QUIET_STYLE,
    load_agent_commit_expectation,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    MODE_OPTIONAL,
    MODE_REQUIRED,
    NO_COMMIT_REASON_ARCHIVE_FILENAME,
    SASE_COMMIT_EXPECTATION_ENV,
    SOURCE_ROLE_CODE,
    SOURCE_WORK_PHASE_BEAD,
    SOURCE_WORK_TASK_BEAD,
    apply_launch_commit_expectation,
    apply_followup_commit_expectation,
    consume_commit_expectation_request,
    relaunch_commit_expectation_env,
)
from sase.axe.run_agent_exec_attempts import snapshot_attempt
from sase.axe.run_agent_exec_finalize import (
    _settle_commit_expectation as finalize_settle,
)
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.bead.model import PhaseSize
from sase.bead.work import epic_work_segment_env, task_work_segment_env
from sase.bead.work_plan import EpicWorkPlan, _PhaseAssignment
from sase.core.agent_artifact_paths import canonical_agent_artifact_path
from sase.finalizers import commit_expectation_facts as facts_module
from sase.finalizers import commit_expectation_publish as publish
from sase.finalizers import commit_expectation_settlement as settlement
from sase.finalizers.commit_expectation_advisory import (
    build_commit_expectation_advisory,
)
from sase.finalizers.commit_expectation_facts import _AssignedBeadFact
from sase.finalizers.commit_expectation_publish import (
    NOTIFICATION_SENDER,
    publish_commit_expectation_outcome,
)
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_ERROR_FILENAME,
    COMMIT_EXPECTATION_STATUS_FILENAME,
    latest_commit_expectation_record,
)
from sase.finalizers.commit_expectation_surfaces import commit_expectation_line
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.monitor.settlement import settle_monitor_commit_expectation
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    gate_spec,
    make_gate_turn_member,
)

PROJECT = "proj"
PLAN_REF = "plan:202612/rollout.md"
SHA = "c" * 40
ALREADY_DONE = "already_done: the parser fix landed in commit 4f2c9e1 earlier"
BLOCKED = "blocked: the migration needs sudo to install the system package"


@pytest.fixture(autouse=True)
def _open_assigned_beads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read every assigned bead as open, without touching a bead store."""
    monkeypatch.delenv("SASE_SDD_BEADS_DIR", raising=False)
    monkeypatch.setattr(
        facts_module,
        "_read_assigned_bead",
        lambda bead_id, _dir, _meta: _AssignedBeadFact(bead_id=bead_id, closed=False),
    )


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    written: list[tuple[str, str, str]] = []

    def _writer(project: str, bead_id: str, text: str) -> None:
        written.append((project, bead_id, text))

    monkeypatch.setattr(publish, "_append_bead_note", _writer)
    return written


# -- launch entry points -----------------------------------------------------


def _phase(
    bead_id: str,
    wave: int,
    *,
    expect_commit: bool = True,
    size: PhaseSize = PhaseSize.SMALL,
) -> _PhaseAssignment:
    return _PhaseAssignment(
        bead_id=bead_id,
        agent_name=bead_id,
        waits_on=(),
        blocker_bead_ids=(),
        wave=wave,
        size=size,
        expect_commit=expect_commit,
    )


def _epic_envs(
    *expect_commits: bool,
    sizes: tuple[PhaseSize, ...] | None = None,
    **kwargs: Any,
) -> tuple[dict[str, str], ...]:
    """Return ``sase bead work`` segment envs: one per phase, then the lander."""
    waves = tuple(
        (
            _phase(
                f"e1.{index}",
                index - 1,
                expect_commit=expect,
                size=(sizes[index - 1] if sizes is not None else PhaseSize.SMALL),
            ),
        )
        for index, expect in enumerate(expect_commits, start=1)
    )
    plan = EpicWorkPlan(
        epic_id="e1",
        launch_tag_id="e1",
        total_phase_count=len(waves),
        phase_bead_ids=tuple(wave[0].bead_id for wave in waves),
        waves=waves,
        land_agent_name="e1.land",
        land_waits_on=tuple(wave[0].bead_id for wave in waves),
    )
    return epic_work_segment_env(plan, plan_ref=PLAN_REF, **kwargs)


def _direct_approval_env(tmp_path: Path) -> dict[str, str]:
    """Return the child env the direct-approval coder ladder launches with."""
    from sase.main.plan_direct_approval_launch import launch_coder_once

    seen: list[dict[str, str]] = []

    def _fake_launch(_prompt: str, extra_env: Any = None, **_kwargs: Any) -> Any:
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
        launch_coder_once("+demo #coder(plan:202612/work.md)", tmp_path / "work.md")
    [env] = seen
    return env


def _launch_stamp(
    env: Mapping[str, str] | None = None, *, role: str | None = None
) -> dict[str, Any] | None:
    """Stamp a child's metadata the way the runner does from its launch env."""
    meta: dict[str, Any] = {}
    apply_launch_commit_expectation(
        meta,
        request=consume_commit_expectation_request(dict(env or {})),
        agent_session_role=role,
    )
    return meta.get(COMMIT_EXPECTATION_FIELD)


# -- turns, settlement, and surfaces -----------------------------------------


def _marker(method: str = "create_commit", **overrides: Any) -> dict[str, Any]:
    marker: dict[str, Any] = {
        "method": method,
        "run_id": "run",
        "cwd": "/repo",
        "result": SHA,
        "commit_sha": SHA,
        "pushed": True,
    }
    marker.update(overrides)
    return marker


def _deferral_result() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "deferred",
        "instances": [
            {
                "instance_id": "commit",
                "status": "deferred",
                "deferral": {"reason": "generated_output", "paths": ["a"]},
                "evidence": [{"kind": "deferred_repo", "value": "chezmoi:generated:a"}],
            }
        ],
    }


def _turn(
    timestamp: str,
    stamp: Mapping[str, Any] | None,
    *,
    name: str = "e1.1",
    markers: list[dict[str, Any]] | None = None,
    finalizer_result: Mapping[str, Any] | None = None,
    reason: str | None = None,
    **meta_extra: Any,
) -> Path:
    path = canonical_agent_artifact_path(PROJECT, "ace-run", timestamp)
    path.mkdir(parents=True)
    meta: dict[str, Any] = {"name": name, "cl_name": "gh_org__proj", **meta_extra}
    if stamp is not None:
        meta[COMMIT_EXPECTATION_FIELD] = dict(stamp)
    if reason is not None:
        meta["output_variables"] = {"NO_COMMIT_REASON": reason}
    _write_meta(path, meta)
    if markers is not None:
        (path / "commit_results.json").write_text(json.dumps(markers), encoding="utf-8")
    if finalizer_result is not None:
        (path / "finalizer_result.json").write_text(
            json.dumps(finalizer_result), encoding="utf-8"
        )
    return path


def _read_meta(turn: Path) -> dict[str, Any]:
    return json.loads((turn / "agent_meta.json").read_text(encoding="utf-8"))


def _write_meta(turn: Path, meta: Mapping[str, Any]) -> None:
    (turn / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _set_reason(turn: Path, reason: str) -> None:
    """Record ``NO_COMMIT_REASON`` the way ``sase var set`` leaves it."""
    meta = _read_meta(turn)
    meta.setdefault("output_variables", {})["NO_COMMIT_REASON"] = reason
    _write_meta(turn, meta)


def _finalize(turn: Path, loop_outcome: str = "completed") -> None:
    """Run the agent runner's finalize-step settlement hook for *turn*."""
    finalize_settle(
        SimpleNamespace(artifacts_dir=str(turn)),  # type: ignore[arg-type]
        SimpleNamespace(current_artifacts_dir=str(turn), loop_outcome=loop_outcome),  # type: ignore[arg-type]
    )


def _advise(
    turn: Path, *, staged_monitor: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """Return the live ``sase final context`` advisory for a clean tree."""
    return build_commit_expectation_advisory(
        turn,
        pending_commit_repo_kinds=(),
        staged_handoff_kind=None if staged_monitor is None else "monitor",
        staged_handoff_payload=staged_monitor,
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


def _status(turn: Path) -> str | None:
    found = latest_commit_expectation_record(turn)
    return None if found is None else found[1].status.status


def _line(turn: Path) -> str | None:
    found = latest_commit_expectation_record(turn)
    return None if found is None else commit_expectation_line(found[1])


def _ours() -> list[Any]:
    return [n for n in load_notifications() if n.sender == NOTIFICATION_SENDER]


# -- anchors -----------------------------------------------------------------


def test_committing_fallback_coder_sees_no_advisory_and_no_chip(
    tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    stamp = _launch_stamp(_direct_approval_env(tmp_path))
    assert stamp is not None and stamp["source"] == SOURCE_ROLE_CODE
    turn = _turn("20261215100000", stamp, name="coder", markers=[_marker()])

    assert _advise(turn) is None
    _finalize(turn)

    assert _status(turn) == "met"
    assert _line(turn) == "met · 1 commit"
    view = load_agent_commit_expectation(str(turn))
    assert view is not None and view.chip_label is None and view.detail_line is None
    assert _ours() == [] and notes == []


@pytest.mark.parametrize(
    ("reason", "status", "loud", "kind"),
    [
        (ALREADY_DONE, "explained", False, "already_done"),
        (BLOCKED, "explained", True, "blocked"),
        (None, "unexplained", True, "unexplained"),
    ],
)
def test_clean_phase_worker_gets_the_ladder_and_settles_with_the_right_loudness(
    notes: list[tuple[str, str, str]],
    reason: str | None,
    status: str,
    loud: bool,
    kind: str,
) -> None:
    phase_env, _land = _epic_envs(True)
    stamp = _launch_stamp(phase_env)
    assert stamp is not None and stamp["source"] == SOURCE_WORK_PHASE_BEAD
    turn = _turn("20261215100000", stamp, phase_bead_id="e1.1")

    advisory = _advise(turn)
    assert advisory is not None and advisory["satisfied"] is False
    assert "NO_COMMIT_REASON" in advisory["ladder"][-1]
    if reason is not None:
        _set_reason(turn, reason)
        advisory = _advise(turn)
        assert advisory is not None and advisory["satisfied"] is True
    _finalize(turn)

    found = latest_commit_expectation_record(turn)
    assert found is not None
    record = found[1]
    assert record.status.status == status and record.status.loud is loud
    line = commit_expectation_line(record)
    assert line.startswith(f"NO COMMIT ({kind}): ")
    if reason is not None:
        assert line.startswith(f"NO COMMIT ({kind}):{reason.split(':', 1)[1]}")
    # Light adjudication: ``already_done`` with the bead still open warns.
    assert ("is still open" in line) is (kind == "already_done")
    view = load_agent_commit_expectation(str(turn))
    assert view is not None and view.chip_label is not None
    assert view.style == (
        COMMIT_EXPECTATION_LOUD_STYLE if loud else COMMIT_EXPECTATION_QUIET_STYLE
    )
    assert len(_ours()) == (1 if loud else 0)
    [(_project, bead_id, text)] = notes
    assert bead_id == "e1.1" and text.startswith(f"{line} (agent e1.1)")


def test_commit_then_completed_verification_monitor_is_met(
    notes: list[tuple[str, str, str]],
) -> None:
    (phase_env, _land) = _epic_envs(True)
    stamp = _launch_stamp(phase_env)
    assert stamp is not None
    starter = _turn("20261215100000", stamp, markers=[_marker()], phase_bead_id="e1.1")
    _finalize(starter, "monitored")
    assert _status(starter) == "pending"

    member_dir = Path(
        create_followup_artifacts(
            PROJECT,
            _read_meta(starter),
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
    member_meta = _read_meta(member_dir)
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
    _write_meta(member_dir, member_meta)
    settle_monitor_commit_expectation(str(member_dir))
    assert _status(member_dir) == "pending"

    resumed = _turn(
        "20261215100200",
        member_meta[COMMIT_EXPECTATION_FIELD],
        parent_timestamp=member_dir.name,
        phase_bead_id="e1.1",
    )
    assert _advise(resumed) is None
    _finalize(resumed)

    assert _status(resumed) == "met"
    assert _status(starter) == "met"
    assert _ours() == [] and notes == []


def test_prepared_completion_commit_settles_met_without_an_advisory(
    notes: list[tuple[str, str, str]],
) -> None:
    (env,) = task_work_segment_env("sase-42")
    stamp = _launch_stamp(env)
    assert stamp is not None and stamp["source"] == SOURCE_WORK_TASK_BEAD
    starter = _turn("20261215100000", stamp, name="sase-42", bead_id="sase-42")

    # A staged prepared-completion monitor leaves the verdict to its member.
    assert _advise(starter, staged_monitor=_monitor_payload(completion="i-1")) is None
    _finalize(starter, "monitored")
    # The host commits the prepared declaration into the starter's receipts.
    (starter / "commit_results.json").write_text(json.dumps([_marker()]))
    member = _turn(
        "20261215100100",
        {**stamp, "inherited_from": "sase-42"},
        name="sase-42",
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="completed",
        monitor_followup_outcome="host-completed",
    )
    settle_monitor_commit_expectation(str(member))

    assert _status(member) == "met"
    assert _ours() == [] and notes == []


def test_stopped_monitor_chain_warns_once_across_replays(
    notes: list[tuple[str, str, str]],
) -> None:
    """Regression anchor sase-1ra.11.1.1: the polling monitor was stopped."""
    (phase_env, _land) = _epic_envs(True)
    stamp = _launch_stamp(phase_env)
    assert stamp is not None
    starter = _turn("20261215100000", stamp, phase_bead_id="e1.1")
    assert (
        _advise(starter, staged_monitor=_monitor_payload(next_action="#resume")) is None
    )
    _finalize(starter, "monitored")
    member = _turn(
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
    assert _line(member) == "NO COMMIT (unexplained): ended at --mon stopped"
    view = load_agent_commit_expectation(str(member))
    assert view is not None and view.style == COMMIT_EXPECTATION_LOUD_STYLE
    assert len(_ours()) == 1
    assert [text for _p, _b, text in notes] == [
        "NO COMMIT (unexplained): ended at --mon stopped (agent e1.1)"
    ]

    # A replayed settlement, a copied marker, and a direct republish of the
    # same assignment never re-settle or warn again.
    before = (member / COMMIT_EXPECTATION_STATUS_FILENAME).read_text()
    (member / "commit_results.json").write_text(json.dumps([_marker()]))
    settle_monitor_commit_expectation(str(member))
    publish_commit_expectation_outcome(member)
    assert (member / COMMIT_EXPECTATION_STATUS_FILENAME).read_text() == before
    assert len(_ours()) == 1 and len(notes) == 1


def test_phase_worker_chain_ending_at_a_rejected_gate_warns_once(
    gate_home: Path, notes: list[tuple[str, str, str]]
) -> None:
    """Requirement A4: a rejected gate with no follow-up ends the chain."""
    (phase_env, _land) = _epic_envs(True)
    stamp = _launch_stamp(phase_env)
    assert stamp is not None
    starter = _turn("20261215100000", stamp, phase_bead_id="e1.1")
    _finalize(starter, "gated")
    assert _status(starter) == "pending"
    turn = {**DEFAULT_TURN, "branches": {"reject": {"prompt": None}}}
    gate = create_gate(gate_spec("e1-1-review", turn=turn))
    member = Path(
        make_gate_turn_member(
            "e1-1-review",
            gate.bundle_path,
            turn=turn,
            creator_agent="e1.1",
            creator_meta=_read_meta(starter),
            prev_artifacts_timestamp=starter.name,
        )
    )
    assert (
        _read_meta(member)[COMMIT_EXPECTATION_FIELD]["assignment_id"]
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
    assert _line(starter) == f"NO COMMIT (unexplained): {cause}"
    view = load_agent_commit_expectation(str(member))
    assert view is not None and view.style == COMMIT_EXPECTATION_LOUD_STYLE
    assert len(_ours()) == 1
    assert [(bead, text) for _p, bead, text in notes] == [
        ("e1.1", f"NO COMMIT (unexplained): {cause} (agent lane--gate)")
    ]

    settle_gate_turn(record, gate_state="answered", reason="replayed")
    assert len(_ours()) == 1 and len(notes) == 1


@pytest.mark.parametrize(
    ("markers", "finalizer_result", "status"),
    [
        pytest.param(
            [_marker("sdd_commit", repo_name="beads")], None, "unexplained", id="sdd"
        ),
        pytest.param(
            [_marker(cwd="/ws/sase/repos/linked/sase-core", repo_name="sase-core")],
            None,
            "met",
            id="linked-only",
        ),
        pytest.param([_marker()], _deferral_result(), "met", id="mixed"),
        pytest.param(None, _deferral_result(), "met", id="deferral-only"),
        pytest.param(None, None, "unexplained", id="final-none"),
    ],
)
def test_live_advisory_and_settled_record_agree_on_the_evidence(
    markers: list[dict[str, Any]] | None,
    finalizer_result: dict[str, Any] | None,
    status: str,
) -> None:
    # ``final-none`` is a ``%final:none`` or finalizers-disabled run: no
    # commit receipt and no finalizer result, yet the stamp still decides.
    stamp = _launch_stamp(role="code")
    assert stamp is not None
    turn = _turn(
        "20261215100000",
        stamp,
        name="coder",
        workspace_dir="/ws",
        markers=markers,
        finalizer_result=finalizer_result,
    )

    advisory = _advise(turn)
    _finalize(turn)

    assert _status(turn) == status
    assert (advisory is None) is (status == "met")


@pytest.mark.parametrize("role", ["plan", "research", None])
def test_landers_planners_and_researchers_are_never_stamped(
    notes: list[tuple[str, str, str]], role: str | None
) -> None:
    (_phase_env, land_env) = _epic_envs(True)
    env = land_env if role is None else {}
    stamp = _launch_stamp(env, role=role)
    assert stamp is None
    turn = _turn("20261215100000", stamp, name="e1.land")

    assert _advise(turn) is None
    _finalize(turn)

    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
    assert load_agent_commit_expectation(str(turn)) is None
    assert _ours() == [] and notes == []


def test_xlarge_child_epic_planner_and_completed_monitor_are_silent(
    notes: list[tuple[str, str, str]],
) -> None:
    planner_env, _land_env = _epic_envs(True, sizes=(PhaseSize.XLARGE,))
    assert _launch_stamp(planner_env) is None
    planner = _turn("20261215101000", None, name="e1.1", phase_bead_id="e1.1")
    _finalize(planner, "epic_approved")

    monitor = _turn(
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
    assert _ours() == [] and notes == []


@pytest.mark.parametrize("committed", [True, False], ids=["commit", "clean"])
def test_large_phase_tale_coder_starts_a_fresh_required_assignment(
    notes: list[tuple[str, str, str]],
    committed: bool,
) -> None:
    planner_env, _land_env = _epic_envs(True, sizes=(PhaseSize.LARGE,))
    assert _launch_stamp(planner_env) is None
    planner = _turn("20261215102000", None, name="e1.1", phase_bead_id="e1.1")
    base_meta = _read_meta(planner)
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
    coder_meta = _read_meta(coder_dir)
    apply_followup_commit_expectation(
        coder_meta,
        base_meta,
        agent_session_role="code",
        predecessor="e1.1",
    )
    _write_meta(coder_dir, coder_meta)

    stamp = coder_meta[COMMIT_EXPECTATION_FIELD]
    assert stamp["mode"] == MODE_REQUIRED and stamp["source"] == SOURCE_ROLE_CODE
    assert coder_meta["phase_bead_id"] == "e1.1"
    if committed:
        (coder_dir / "commit_results.json").write_text(
            json.dumps([_marker()]), encoding="utf-8"
        )
    _finalize(coder_dir)

    assert _status(coder_dir) == ("met" if committed else "unexplained")
    if committed:
        assert _ours() == []
        assert notes == []
    else:
        assert len(_ours()) == 1
        assert notes[0][1] == "e1.1"
        assert notes[0][2].startswith("NO COMMIT (unexplained):")


def test_large_phase_opted_out_tale_starts_optional_and_settles_quietly(
    tmp_path: Path,
    notes: list[tuple[str, str, str]],
) -> None:
    from sase.axe.commit_expectation_plan import tale_coder_commit_expectation_env

    planner_env, _land_env = _epic_envs(True, sizes=(PhaseSize.LARGE,))
    assert _launch_stamp(planner_env) is None
    planner = _turn("20261215103000", None, name="e1.1", phase_bead_id="e1.1")
    tale_path = tmp_path / "opted-out-tale.md"
    tale_path.write_text(
        "---\ntier: tale\ntitle: Verify rollout\ngoal: Verify rollout\n"
        "size: small\nexpect_commit: false\n---\n# Plan\nRun the checks.\n",
        encoding="utf-8",
    )
    request_env = tale_coder_commit_expectation_env(
        tale_path, plan_ref="plan:202612/opted-out-tale.md"
    )
    base_meta = _read_meta(planner)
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
    coder_meta = _read_meta(coder_dir)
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
    _write_meta(coder_dir, coder_meta)
    _finalize(coder_dir)

    assert _status(coder_dir) == "optional_none"
    assert _ours() == [] and notes == []


def test_large_phase_rejected_plan_gate_is_silent(
    gate_home: Path,
    notes: list[tuple[str, str, str]],
) -> None:
    planner_env, _land_env = _epic_envs(True, sizes=(PhaseSize.LARGE,))
    assert _launch_stamp(planner_env) is None
    planner = _turn("20261215104000", None, name="lane", phase_bead_id="e1.1")
    _finalize(planner, "gated")
    turn = {**DEFAULT_TURN, "branches": {"reject": {"prompt": None}}}
    gate = create_gate(gate_spec("lane-review", turn=turn))
    member = Path(
        make_gate_turn_member(
            "lane-review",
            gate.bundle_path,
            turn=turn,
            creator_agent="lane",
            creator_meta=_read_meta(planner),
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
    assert _ours() == [] and notes == []


def test_large_task_planner_is_unstamped_when_proposing_an_epic(
    notes: list[tuple[str, str, str]],
) -> None:
    (env,) = task_work_segment_env("sase-42", size=PhaseSize.LARGE)
    assert SASE_COMMIT_EXPECTATION_ENV not in env
    assert _launch_stamp(env) is None
    turn = _turn("20261215105000", None, name="sase-42", bead_id="sase-42")
    _finalize(turn, "epic_approved")

    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
    assert load_agent_commit_expectation(str(turn)) is None
    assert _ours() == [] and notes == []


def test_opted_out_phases_survive_the_truthy_copy_loop(
    notes: list[tuple[str, str, str]],
) -> None:
    committing_env, clean_env, _land = _epic_envs(
        False, False, phase_plan_ids={"e1.1": "verify", "e1.2": "smoke"}
    )
    committing = _launch_stamp(committing_env)
    clean = _launch_stamp(clean_env)
    assert committing is not None and clean is not None
    assert (committing["mode"], clean["mode"]) == (MODE_OPTIONAL, MODE_OPTIONAL)
    assert clean["source"] == f"{PLAN_REF}#smoke"

    committed = _turn("20261215100000", committing, markers=[_marker()])
    _finalize(committed)
    assert _status(committed) == "met"

    # The optional stamp is "false-looking" (it never demands a commit) but
    # must still ride the truthy-only metadata copy into the monitor member.
    starter = _turn("20261215100100", clean, name="e1.2", phase_bead_id="e1.2")
    assert _advise(starter) is None
    _finalize(starter, "monitored")
    member_dir = Path(
        create_followup_artifacts(
            PROJECT,
            _read_meta(starter),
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
    member_meta = _read_meta(member_dir)
    inherited = member_meta[COMMIT_EXPECTATION_FIELD]
    assert inherited["mode"] == MODE_OPTIONAL
    assert inherited["assignment_id"] == clean["assignment_id"]
    member_meta.update(
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="completed",
        monitor_followup_outcome="host-completed",
    )
    _write_meta(member_dir, member_meta)
    settle_monitor_commit_expectation(str(member_dir))

    assert _status(member_dir) == "optional_none"
    assert _line(member_dir) == "no commit (optional)"
    view = load_agent_commit_expectation(str(member_dir))
    assert view is not None and view.style == COMMIT_EXPECTATION_QUIET_STYLE
    assert _ours() == [] and notes == []


def test_phase_relaunched_by_bead_id_starts_a_fresh_assignment(
    notes: list[tuple[str, str, str]],
) -> None:
    (env,) = _epic_envs(True, launch_names=frozenset({"e1.1"}))
    first = _launch_stamp(env)
    assert first is not None and first["mode"] == MODE_REQUIRED
    failed = _turn("20261215100000", first, phase_bead_id="e1.1", reason=BLOCKED)
    _finalize(failed)
    assert _status(failed) == "explained" and len(notes) == 1

    relaunched = _launch_stamp(relaunch_commit_expectation_env(_read_meta(failed)))
    assert relaunched is not None
    assert relaunched["source"] == SOURCE_WORK_PHASE_BEAD
    assert relaunched["assignment_id"] != first["assignment_id"]
    retry = _turn(
        "20261215100100",
        relaunched,
        parent_timestamp=failed.name,
        phase_bead_id="e1.1",
    )

    # The old run's reason never satisfies the new assignment.
    advisory = _advise(retry)
    assert advisory is not None and advisory["satisfied"] is False
    _finalize(retry)

    assert _status(retry) == "unexplained"
    assert _status(failed) == "explained"
    assert len(notes) == 2 and len(_ours()) == 2


def test_in_process_retry_archives_a_stale_reason(
    notes: list[tuple[str, str, str]],
) -> None:
    stamp = _launch_stamp(role="code")
    turn = _turn("20261215100000", stamp, name="coder", reason=ALREADY_DONE)
    advisory = _advise(turn)
    assert advisory is not None and advisory["satisfied"] is True

    snapshot_attempt(
        str(turn),
        1,
        status="failed",
        start_epoch=1.0,
        end_epoch=2.0,
        error_full="boom",
        error_snippet="boom",
        model="opus",
        used_fallback=False,
    )

    archived = turn / "attempts" / "01" / NO_COMMIT_REASON_ARCHIVE_FILENAME
    assert json.loads(archived.read_text()) == {"NO_COMMIT_REASON": ALREADY_DONE}
    advisory = _advise(turn)
    assert advisory is not None and advisory["satisfied"] is False
    _finalize(turn)
    assert _status(turn) == "unexplained"


def test_feature_errors_fall_back_with_a_diagnostic(
    monkeypatch: pytest.MonkeyPatch, notes: list[tuple[str, str, str]]
) -> None:
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("core unavailable")

    monkeypatch.setattr(settlement, "project_session_commit_status", _boom)
    monkeypatch.setattr(
        "sase.finalizers.commit_expectation_advisory.gather_assignment_facts", _boom
    )
    stamp = _launch_stamp(role="code")
    turn = _turn("20261215100000", stamp, name="coder")

    assert _advise(turn) is None
    _finalize(turn)

    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
    error = json.loads((turn / COMMIT_EXPECTATION_ERROR_FILENAME).read_text())
    assert "core unavailable" in error["error"]
    assert load_agent_commit_expectation(str(turn)) is None
    assert _ours() == [] and notes == []
