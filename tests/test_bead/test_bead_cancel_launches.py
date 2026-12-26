"""Recoveries and epic launches leave a canceled bead alone."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent.bead_cancel import BeadCanceledError
from sase.agent.launch_bead import (
    LAUNCH_BEAD_CLOSE_EVENT_FIELD,
    SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV,
)
from sase.bead.changes.origin import bead_event_origin
from sase.bead.cli_work_from_plan import EpicSponsorCanceledError, work_from_plan_file
from sase.bead.cli_work_handler import launch_epic_bead_work
from sase.bead.epic_from_plan import create_and_launch_epic_from_plan
from sase.bead.epic_launch import finish_epic_launch
from sase.bead.epic_launch_handoff import (
    CompletionNotificationPayload,
    defer_epic_completion,
)
from sase.bead.epic_rearm import _collect_epic_rearm_facts
from sase.bead.recovery_submit import RecoveryGuardError, check_recovery_close_token
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests.test_bead.cli_work_from_plan_helpers import (
    epic_plan_with_parent,
    write_plan_update,
)
from tests.test_bead.cli_work_helpers import FakeLaunchResult

# --- Epic launches --------------------------------------------------------------------


def _create(
    world: CancelWorld,
    tmp_path: Path,
    sponsor: str,
    planner: str | None,
    launch: Callable[..., bool] = lambda *_args: True,
) -> Any:
    plan = tmp_path / "plan.md"
    plan.write_text(epic_plan_with_parent(sponsor), encoding="utf-8")

    def commit(path: Path, content: str, _message: str) -> bool:
        path.write_text(content, encoding="utf-8")
        return True

    return create_and_launch_epic_from_plan(
        world.store,
        plan_path=plan,
        plan_ref="plan:x.md",
        commit_plan_update=commit,
        launch_work=launch,
        planner_artifacts_dir=planner,
    )


def test_an_approved_epic_is_not_created_under_a_canceled_sponsor(
    world: CancelWorld, tmp_path: Path
) -> None:
    sponsor = world.task()
    planner = world.turn(sponsor)
    event = world.cancel(sponsor)
    before = {issue.id for issue in world.store.list_issues()}

    with pytest.raises(BeadCanceledError, match=sponsor):
        _create(world, tmp_path, sponsor, planner)
    assert {issue.id for issue in world.store.list_issues()} == before

    # A planner launched in spite of the cancel passes that on, and so does a
    # person who launches the plan by hand.
    knowing = world.turn(sponsor, **{LAUNCH_BEAD_CLOSE_EVENT_FIELD: event})
    assert _create(world, tmp_path, sponsor, knowing).epic.parent_id == sponsor
    assert _create(world, tmp_path, sponsor, None).epic.parent_id == sponsor


def test_a_canceled_parent_counts_when_the_planner_worked_for_another_bead(
    world: CancelWorld, tmp_path: Path
) -> None:
    sponsor = world.task()
    planner = world.turn(world.task())
    world.cancel(sponsor)
    with pytest.raises(BeadCanceledError, match=sponsor):
        _create(world, tmp_path, sponsor, planner)


@pytest.mark.parametrize("canceled_during_launch", [False, True])
def test_the_plan_launch_reports_the_cancel_and_leaves_no_epic(
    canceled_during_launch: bool,
    project_dir: Path,
    world: CancelWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.bead.cli_work_handler_errors import BeadWorkError
    from sase.bead.model import IssueType, PhaseSize
    from sase.bead.project import BeadProject

    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda text: text)
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan._commit_plan_file", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan._write_and_commit_plan_file", write_plan_update
    )
    with BeadProject(project_dir) as opened:
        sponsor = opened.create(
            title="Task",
            issue_type=IssueType.TASK,
            size=PhaseSize.SMALL,
            task_type="bug",
            creation_reason="Cancel guard test",
        ).id
    planner = world.turn(world.task())
    refusal = BeadCanceledError(MagicMock(reason=f"bead {sponsor} was canceled"))

    def canceled_sponsor(*_args: object) -> Any:
        return None if canceled_during_launch else refusal.canceled

    def launch(*_args: object, **_kwargs: object) -> bool:
        raise BeadWorkError("agent launch failed", graph_published=True) from refusal

    for module in ("bead._cli_work_from_plan_transaction", "agent.bead_cancel"):
        monkeypatch.setattr(f"sase.{module}.canceled_sponsor", canceled_sponsor)
    monkeypatch.setattr("sase.bead.cli_work_handler.launch_epic_bead_work", launch)
    source = project_dir / "incoming" / "rollout.md"
    source.parent.mkdir()
    source.write_text(epic_plan_with_parent(sponsor), encoding="utf-8")

    with pytest.raises(EpicSponsorCanceledError, match=sponsor):
        work_from_plan_file(
            str(source),
            dry_run=False,
            yes=True,
            no_push=False,
            render=False,
            creator_artifacts_dir=planner,
        )

    with BeadProject(project_dir) as opened:
        assert [issue.id for issue in opened.list_issues()] == [sponsor]


def test_a_canceled_epic_launch_ends_quietly(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SASE_MONITOR_ARTIFACTS_DIR", raising=False)
    notify = MagicMock()
    monkeypatch.setattr("sase.notifications.senders.notify_workflow_complete", notify)
    reason = "bead p-1 was canceled, so nothing new starts for it"

    def finish(planner: str) -> None:
        finish_epic_launch(
            "plan.md", artifacts_dir=planner, cl_name="cl", canceled_reason=reason
        )

    alone, waited_for = world.turn(), world.turn()
    finish(alone)
    notify.assert_not_called()

    assert defer_epic_completion(
        waited_for,
        CompletionNotificationPayload(
            sender="user-agent",
            cl_name="cl",
            success=True,
            notes=["Planner finished"],
            action=None,
            action_data={},
            extra_files=[],
            silent=False,
            tags=["done"],
        ),
    )
    finish(waited_for)

    # The planner's own completion was waiting for the launch, so it still goes out.
    notify.assert_called_once()
    sent = str(notify.call_args)
    assert "Planner finished" in sent and reason in sent
    assert "failed" not in sent.lower()


@pytest.mark.parametrize("json_output", [True, False])
def test_the_command_does_not_fail_for_a_canceled_epic(
    json_output: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.bead import cli as bead_cli
    from tests.test_bead.cli_work_helpers import make_args

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise EpicSponsorCanceledError("bead p-1 was canceled")

    monkeypatch.setattr("sase.bead.cli_work_from_plan.work_from_plan_file", refuse)
    finish = MagicMock()
    monkeypatch.setattr("sase.bead.epic_launch.finish_epic_launch", finish)
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan", encoding="utf-8")

    bead_cli.handle_bead_work(make_args(str(plan), yes=True, json_output=json_output))

    out, err = capsys.readouterr()
    assert err == ""
    if json_output:
        payload = json.loads(out)
        assert payload["ok"] is True and payload["launched"] is False
        assert payload["reason"] == "bead p-1 was canceled"
    else:
        assert out == "Epic not launched: bead p-1 was canceled\n"
    assert finish.call_args.kwargs["canceled_reason"] == "bead p-1 was canceled"


@pytest.mark.usefixtures("fake_cli_work_macros")
@pytest.mark.parametrize("by_hand", [True, False])
def test_only_a_launch_by_hand_overrides_a_cancel_above_the_epic(
    by_hand: bool, world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    sponsor = world.task()
    above = world.cancel(sponsor)
    epic, *_phases = world.epic(sponsor)
    envs: list[dict[str, str]] = []

    def launch(_query: str, **kwargs: Any) -> list[FakeLaunchResult]:
        envs.extend(kwargs["segment_extra_env"])
        return [FakeLaunchResult()]

    monkeypatch.setattr(
        "sase.bead.cli_work_handler_publish.launch_bead_work_agents", launch
    )
    with bead_event_origin("human"):
        launch_epic_bead_work(
            world.store,
            epic,
            dry_run=False,
            yes=True,
            no_push=True,
            before_agent_launch=lambda *_args: None,
            planner_artifacts_dir=None if by_hand else world.turn(sponsor),
        )

    assert len(envs) == 3
    recorded = {env.get(SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV) for env in envs}
    assert recorded == ({above} if by_hand else {None})


# --- Recoveries ------------------------------------------------------------------------


def test_a_recovery_guard_refuses_an_epic_below_a_canceled_bead(
    world: CancelWorld,
) -> None:
    sponsor = world.task()
    world.cancel(sponsor)
    epic, *_phases = world.epic(sponsor)
    load = MagicMock()

    with pytest.raises(RecoveryGuardError, match=f"bead {sponsor} was canceled"):
        check_recovery_close_token(PROJECT, epic, "token", load_report=load)

    load.assert_not_called()


def test_rearm_treats_an_epic_below_a_canceled_bead_as_closed(
    world: CancelWorld,
) -> None:
    sponsor = world.task()
    world.cancel(sponsor)
    below, *_ = world.epic(sponsor)
    free, *_ = world.epic()

    facts = _collect_epic_rearm_facts(
        PROJECT, [below, free], current_boot_id="b", cutoff=None, include_zombie=False
    )

    statuses = {epic["epic_id"]: epic["epic_status"] for epic in facts["epics"]}
    assert statuses[below] == "closed"
    assert statuses[free] != "closed"


def test_the_liveness_job_submits_nothing_for_it(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.scripts import sase_chop_epic_liveness as job
    from tests._epic_liveness_helpers import make_inspection, make_report, make_row
    from sase.core.recovery_facade import RecoveryActivation

    sponsor = world.task()
    epic, *_phases = world.epic(sponsor)
    world.cancel(sponsor)
    submit = MagicMock()
    monkeypatch.setattr(job, "submit_recovery_launch", submit)
    counts = job._RecoveryCounts()
    row = make_row(epic, close_at=1500.0)
    activation = RecoveryActivation(PROJECT, "1970-01-01T00:16:40+00:00", 1)

    submitted = job._process_candidate(
        PROJECT,
        row,
        make_report(PROJECT, row, generated_at=2000.0),
        make_inspection(PROJECT, activation),
        now=2000.0,
        owner_machine="athena",
        cursor=job.EpicLivenessCursor(),
        counts=counts,
    )

    assert not submitted
    submit.assert_not_called()
    assert counts.fields()["canceled"] == 1
    assert counts.warnings == []


def test_a_failed_agent_is_not_restarted_and_nobody_is_told(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.auto_restart import ledger as ledger_mod
    from sase.agent.auto_restart._healer_common import HealerTarget
    from sase.agent.auto_restart.healer_flow import heal_claimed

    task = world.task()
    failed = Path(world.turn(task))
    done = {"outcome": "failed", "error": "ImportError: gone"}
    (failed / "done.json").write_text(json.dumps(done), encoding="utf-8")
    world.cancel(task)
    told, relaunched = MagicMock(), MagicMock()
    for name in ("resurface_healer", "escalate_healer"):
        monkeypatch.setattr(f"sase.agent.auto_restart._healer_common.{name}", told)
    monkeypatch.setattr(
        "sase.agent.auto_restart.healer_flow.relaunch_claimed", relaunched
    )
    stored = SimpleNamespace(
        record=SimpleNamespace(key="k", episode_id=None, lineage_root=None), extra={}
    )
    monkeypatch.setattr(ledger_mod, "advance_ledger_record", lambda row, *_a, **_k: row)
    monkeypatch.setattr(ledger_mod, "delete_doorbells_for", lambda *_args: None)
    monkeypatch.setattr(
        "sase.agent.auto_restart._healer_common.annotate_record",
        lambda row, **_kwargs: row,
    )

    outcome = heal_claimed(
        stored,
        HealerTarget(artifacts_dir=failed, project=PROJECT, agent_name="agent-0"),
        done=done,
        meta={"name": "agent-0"},
        dry_run=False,
        now=0.0,
        silenced=True,
    )

    assert (outcome.action, outcome.reason) == ("declined", "bead_canceled")
    assert task in outcome.reason_text
    relaunched.assert_not_called()
    told.assert_not_called()


def test_stranded_work_below_a_canceled_bead_is_not_escalated(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.scripts import _escalation_chop_strand as strand
    from sase.scripts._escalation_chop_common import Counts

    sponsor = world.task()
    _epic, phase, _ = world.epic(sponsor)
    launch = MagicMock()
    monkeypatch.setattr(strand, "launch_reserved", launch)
    monkeypatch.setattr(strand, "concrete_strand_recovery_decision", launch)
    world.cancel(sponsor)
    counts = Counts()

    assert not strand.reserve_and_launch(
        PROJECT,
        SimpleNamespace(bead_id=phase),  # type: ignore[arg-type]
        {},
        MagicMock(),
        counts=counts,
        now=0.0,
    )
    launch.assert_not_called()
    assert counts.skipped == 1


@pytest.mark.parametrize("canceled", [True, False])
def test_a_canceled_incident_does_not_come_back_as_a_question(
    canceled: bool, world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.scripts import _escalation_chop_transitions as transitions
    from sase.scripts._escalation_chop_common import Counts

    task = world.task()
    predecessor = world.turn(task)
    if canceled:
        world.cancel(task)
    incident = {
        "state": "cancelled",
        "payload": {"predecessor_artifacts_dir": predecessor},
    }
    publish = MagicMock(return_value=True)
    monkeypatch.setattr(transitions, "publish_boundary", publish)
    monkeypatch.setattr(
        transitions, "cancel_incident", lambda *_args: {"incident": incident}
    )
    counts = Counts()

    transitions.finish_failure("i", "stopped", stopped=True, counts=counts, now=0.0)

    assert publish.called is not canceled
    assert counts.cancelled == 1


# --- The extra "read this change" turn -----------------------------------------------------


@pytest.mark.parametrize("canceled", [True, False])
def test_a_cancel_asks_for_no_extra_turn(
    canceled: bool, world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.finalizers import bead_change_recovery as recovery
    from sase.llm_provider.types import InvokeResult

    task = world.task()
    turn = world.turn(task)
    if canceled:
        world.cancel(task)
    extra_turn = MagicMock(return_value=InvokeResult(content="extra"))
    monkeypatch.setattr(recovery, "_hands_off", lambda _dir: False)
    monkeypatch.setattr(
        recovery, "current_change_session", lambda **_kwargs: MagicMock(bead_id=task)
    )
    monkeypatch.setattr(recovery, "start_finishing", lambda *_a, **_k: [MagicMock()])
    monkeypatch.setattr(recovery, "unread_bead_changes", lambda *_a, **_k: [])
    monkeypatch.setattr(recovery, "_run_recovery_turn", extra_turn)
    first = InvokeResult(content="done")

    result, warning = recovery.settle_bead_changes(
        MagicMock(),
        provider=None,
        invoke_result=first,
        model_tier="large",
        suppress_output=True,
        model_override=None,
        artifacts_dir=turn,
    )

    assert warning is None
    assert extra_turn.called is not canceled
    assert (result is first) is canceled
