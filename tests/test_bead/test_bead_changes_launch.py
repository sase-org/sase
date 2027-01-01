"""Task launches seed change tracking from launch, not from the first turn."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.bead.changes.origin import bead_event_origin
from sase.bead.changes.followers import AgentDelivery, bead_followers, bead_readers
from sase.bead.changes.reminder import pending_change_reminder
from sase.bead.changes.session import (
    LaunchBeadBaseline,
    change_session_id,
    current_change_session,
    read_launch_baseline,
    seed_launch_baselines,
    start_change_session,
)
from sase.bead.changes.signals import publish_changes
from sase.bead.changes.unread import start_finishing, unread_bead_changes
from sase.bead.cli_work_commit import TaskLaunchCheckpointError
from sase.bead.cli_work_task import TaskBeadWorkError
from sase.bead.model import IssueType, PhaseSize
from sase.bead.project import BeadProject
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.bead_changes_facade import (
    list_session_records,
    read_session_record,
    update_session_record,
)
from tests.test_bead._task_shape_helpers import (
    SWARM_BLOCK,
    WORKER_BLOCK,
    ShapeCli,
    shape_cli_fixture,  # noqa: F401
)
from tests.test_bead._work_sase_swarm_helpers import (
    NamedLaunchResult,
    install_swarm_fixture,  # noqa: F401
    swarm_cli_fixture,  # noqa: F401
)
from tests.test_bead.cli_work_helpers import write_bead_agent_meta

type _Factory = Callable[[str], ShapeCli]

PLANNED_SWARM = "Draft.\n---\n%wait Deliver."


@pytest.fixture(autouse=True)
def isolated_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep the change ledger and owner identity isolated to this test."""
    ledger = tmp_path / "bead_changes"
    monkeypatch.setattr(
        "sase.core.bead_changes_facade._ledger_root", lambda: str(ledger)
    )
    owner = AgentOwnerIdentity("alice", "athena")
    monkeypatch.setattr("sase.config.get_agent_owner_identity", lambda: owner)
    monkeypatch.setattr("sase.config.require_agent_owner_identity", lambda: owner)
    return ledger


def _add_person_note(project_dir: Path, task_id: str, text: str) -> str:
    """Append one human note and publish it to the change signal."""
    with bead_event_origin("human"), BeadProject(project_dir) as proj:
        issue = proj.append_note(task_id, text, author="bryan")
        publish_changes(proj.beads_dir, [task_id])
        return issue.notes[-1].id


def _as_agent(monkeypatch: pytest.MonkeyPatch, name: str, bead_id: str) -> None:
    monkeypatch.setenv("SASE_AGENT_NAME", name)
    monkeypatch.setenv("SASE_BEAD_ID", bead_id)
    monkeypatch.delenv("SASE_PHASE_BEAD_ID", raising=False)
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)


def _start_owner_turn(
    monkeypatch: pytest.MonkeyPatch,
    project_dir: Path,
    owner: str,
    task_id: str,
) -> None:
    _as_agent(monkeypatch, owner, task_id)
    start_change_session(artifacts_dir=None, workspace_dir=project_dir)


# --- Edit before a waiting owner starts -------------------------------------


@pytest.mark.parametrize(
    ("block", "owner_suffix"),
    [
        (SWARM_BLOCK, ".final"),
        (PLANNED_SWARM, ".s2"),
        (WORKER_BLOCK, ""),
    ],
    ids=["declared-swarm", "planned-swarm", "single-worker"],
)
def test_edit_before_a_waiting_owner_starts_stays_unread(
    shape_cli: _Factory,
    monkeypatch: pytest.MonkeyPatch,
    block: str,
    owner_suffix: str,
) -> None:
    cli = shape_cli(block)
    task = cli.task_id
    owner = f"{task}{owner_suffix}"

    result = cli.launch()
    assert result.launched and result.agent_name == owner

    # Every launched agent tracks the bead from here, and only one owns it.
    [call] = cli.calls
    roles = {record.session_id: record.role for record in list_session_records(task)}
    assert roles == {
        change_session_id(name): "owner" if name == owner else "follower"
        for name in call["expected_names"]
    }
    assert all(record.baseline for record in list_session_records(task))

    # A person edits the task while the owner is still waiting to start.
    note_id = _add_person_note(cli.project_dir, task, "Keep the old output format.")

    with BeadProject(cli.project_dir) as proj:
        deliveries = bead_followers(task).deliveries(proj.beads_dir, [note_id])
        everyone = bead_readers(task).deliveries(proj.beads_dir, [note_id])
    assert deliveries[note_id].agents == (AgentDelivery(owner, "saved"),)
    assert everyone[note_id].agents == tuple(
        AgentDelivery(name, "saved", role="owner" if name == owner else "follower")
        for name in sorted(call["expected_names"])
    )

    # Starting the owner's first turn must not swallow the mid-wait edit.
    _start_owner_turn(monkeypatch, cli.project_dir, owner, task)
    session = current_change_session()
    assert session is not None
    unread = unread_bead_changes(session, cwd=cli.project_dir)
    assert [change.event_id for change in unread] == [note_id]

    reminder = pending_change_reminder(session.session_id, task)
    assert reminder is not None
    assert [change.event_id for change in reminder.changes] == [note_id]


def test_earliest_launch_stamp_wins_when_the_agent_starts_first(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with BeadProject(project_dir) as proj:
        task = proj.create(
            "Fast starter", IssueType.TASK, task_type="bug", size=PhaseSize.SMALL
        ).id
        baseline = read_launch_baseline(proj.beads_dir, task)
    assert baseline is not None

    # Edit arrives after the launch read, then the agent starts before the
    # launcher finishes writing the launch baseline.
    note_id = _add_person_note(project_dir, task, "Arrived before first turn.")
    _start_owner_turn(monkeypatch, project_dir, task, task)
    session = current_change_session()
    assert session is not None
    assert unread_bead_changes(session, cwd=project_dir) == ()

    seed_launch_baselines(baseline, {task: "owner"})

    unread = unread_bead_changes(session, cwd=project_dir)
    assert [change.event_id for change in unread] == [note_id]


def test_update_session_record_accepts_an_explicit_timestamp() -> None:
    session_id = change_session_id("demo-1")
    update_session_record(
        session_id,
        "demo-1",
        at="2026-12-30T10:05:00.000000Z",
        baseline_event_ids=["e0", "e1"],
    )
    update_session_record(
        session_id,
        "demo-1",
        at="2026-12-30T10:00:00.000000Z",
        baseline_event_ids=["e0"],
    )
    record = read_session_record(session_id, "demo-1")
    assert record is not None
    assert record.baseline == frozenset({"e0"})


# --- Edit between the two reads ---------------------------------------------


def test_edit_between_the_event_read_and_the_prompt_read_stays_unread(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    owner = f"{task}.final"
    injected_note_ids: list[str] = []

    real_show = BeadProject.show

    def edit_before_prompt_read(self: BeadProject, issue_id: str) -> Any:
        if issue_id == task and not injected_note_ids:
            # Edit lands after read_launch_baseline() and before proj.show()
            # reads the text that goes into the prompt.
            self.update(task, description="Updated between the two reads.")
            note_id = self.append_note(task, "Mid-launch note.").notes[-1].id
            publish_changes(self.beads_dir, [task])
            injected_note_ids.append(note_id)
        return real_show(self, issue_id)

    monkeypatch.setattr(BeadProject, "show", edit_before_prompt_read)

    assert cli.launch().launched
    assert len(injected_note_ids) == 1
    [call] = cli.calls
    assert "Updated between the two reads." in call["query"]

    _start_owner_turn(monkeypatch, cli.project_dir, owner, task)
    session = current_change_session()
    assert session is not None
    unread = unread_bead_changes(session, cwd=cli.project_dir)
    unread_ids = {change.event_id for change in unread}
    assert injected_note_ids[0] in unread_ids
    assert any(change.kind == "fields_edited" for change in unread)


# --- Relaunch under the same name -------------------------------------------


@pytest.mark.parametrize(
    ("block", "owner_suffix"),
    [(SWARM_BLOCK, ".final"), (WORKER_BLOCK, "")],
    ids=["swarm", "single-worker"],
)
def test_relaunch_under_the_same_name_clears_old_cutoff_and_keeps_unread_changes(
    shape_cli: _Factory,
    monkeypatch: pytest.MonkeyPatch,
    block: str,
    owner_suffix: str,
) -> None:
    cli = shape_cli(block)
    task = cli.task_id
    owner = f"{task}{owner_suffix}"

    # Run 1 launches, runs, and finishes with a cutoff.
    assert cli.launch().launched
    _start_owner_turn(monkeypatch, cli.project_dir, owner, task)
    session = current_change_session()
    assert session is not None
    assert start_finishing(session, cwd=cli.project_dir) == ()
    first_record = session.record()
    assert first_record is not None and first_record.has_cutoff
    first_baseline = first_record.baseline

    # An edit lands after Run 1 finished; for Run 1 it was too late.
    between_note = _add_person_note(cli.project_dir, task, "Between runs.")
    with BeadProject(cli.project_dir) as proj:
        before_relaunch = bead_followers(task).deliveries(
            proj.beads_dir, [between_note]
        )
    assert before_relaunch[between_note].agents == (AgentDelivery(owner, "too_late"),)

    # Mark Run 1's agent artifacts completed so relaunch replaces them under
    # the exact same agent name.
    if block == SWARM_BLOCK:
        cli.swarm(task)
    else:
        cli.agent(task, bead_id=task)

    assert cli.launch().launched

    # Immediately after relaunch (before Run 2 starts), Run 1's cutoff is
    # cleared and its earliest baseline is preserved so unread work is not lost.
    relaunched_record = session.record()
    assert relaunched_record is not None
    assert not relaunched_record.has_cutoff
    assert relaunched_record.baseline == first_baseline

    # A new edit made while Run 2 is waiting is tracked as saved, not too_late.
    after_relaunch = _add_person_note(cli.project_dir, task, "After relaunch.")
    with BeadProject(cli.project_dir) as proj:
        deliveries = bead_followers(task).deliveries(
            proj.beads_dir, [between_note, after_relaunch]
        )
    assert deliveries[between_note].agents == (AgentDelivery(owner, "saved"),)
    assert deliveries[after_relaunch].agents == (AgentDelivery(owner, "saved"),)

    _start_owner_turn(monkeypatch, cli.project_dir, owner, task)
    unread_ids = [
        change.event_id for change in unread_bead_changes(session, cwd=cli.project_dir)
    ]
    assert between_note in unread_ids
    assert after_relaunch in unread_ids

    # Finishing Run 2 still records a new cutoff after the launch clear time.
    session.update(read_event_ids=unread_ids)
    assert start_finishing(session, cwd=cli.project_dir) == ()
    finished_again = session.record()
    assert finished_again is not None and finished_again.has_cutoff


def test_partial_swarm_relaunch_without_owner_leaves_owners_record_alone(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(PLANNED_SWARM)
    task = cli.task_id
    owner = f"{task}.s2"

    # Seed an already-finished owner record with a cutoff.
    assert cli.launch().launched
    _start_owner_turn(monkeypatch, cli.project_dir, owner, task)
    session = current_change_session()
    assert session is not None
    start_finishing(session, cwd=cli.project_dir)
    assert session.record() is not None and session.record().has_cutoff  # type: ignore[union-attr]

    # Mark s1 failed and s2 waiting so only s1 is relaunched.
    write_bead_agent_meta(
        cli.home,
        f"{task}.s1",
        done=True,
        outcome="failed",
        agent_clan=task,
        agent_clan_generation=f"g-{task}",
        extra_meta={"launch_bead_id": task, "swarm_owner": owner},
    )
    write_bead_agent_meta(
        cli.home,
        owner,
        waiting=True,
        bead_id=task,
        agent_clan=task,
        agent_clan_generation=f"g-{task}",
        extra_meta={"launch_bead_id": task, "swarm_owner": owner},
    )

    assert cli.launch().launched
    assert cli.calls[-1]["expected_names"] == {f"{task}.s1"}
    record = session.record()
    assert record is not None and record.has_cutoff


# --- Failed launch and tracking failures ------------------------------------


def test_failed_spawn_writes_no_launch_baseline(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("spawn boom")),
    )

    with pytest.raises(TaskBeadWorkError, match="spawn boom"):
        cli.launch()

    assert list_session_records(task) == ()


def test_partial_spawn_writes_no_launch_baseline(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    monkeypatch.setattr(
        "sase.agent.partial_launch.rollback_partial_launch_results",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: [NamedLaunchResult(f"{task}.alpha", 5)],
    )

    with pytest.raises(TaskBeadWorkError, match="returned 1 results"):
        cli.launch()

    assert list_session_records(task) == ()


def test_failed_checkpoint_writes_no_launch_baseline(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    task = cli.task_id
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            TaskLaunchCheckpointError("checkpoint failed")
        ),
    )

    with pytest.raises(TaskBeadWorkError, match="checkpoint failed"):
        cli.launch()

    assert list_session_records(task) == ()


def test_dry_run_writes_no_launch_baseline(shape_cli: _Factory) -> None:
    cli = shape_cli(SWARM_BLOCK)
    assert cli.launch(dry_run=True).launch_state == "dry_run"
    assert list_session_records(cli.task_id) == ()


@pytest.mark.parametrize(
    "broken_target",
    [
        "sase.bead.changes.session.query_bead_changes",
        "sase.bead.changes.session.update_session_record",
    ],
    ids=["read-failure", "write-failure"],
)
def test_tracking_failure_is_logged_and_falls_back_to_first_turn(
    shape_cli: _Factory,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    broken_target: str,
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    task = cli.task_id
    caplog.set_level(logging.WARNING, logger="sase.bead.changes.session")

    with monkeypatch.context() as broken:
        broken.setattr(
            broken_target,
            lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("ledger down")),
        )
        assert cli.launch().launched

    assert "launch baseline" in caplog.text
    assert list_session_records(task) == ()

    # Fallback: the agent starts tracking on its first turn as before.
    _start_owner_turn(monkeypatch, cli.project_dir, task, task)
    later_note = _add_person_note(cli.project_dir, task, "After first turn.")
    session = current_change_session()
    assert session is not None
    unread = unread_bead_changes(session, cwd=cli.project_dir)
    assert [change.event_id for change in unread] == [later_note]


def test_read_launch_baseline_returns_launch_baseline_fields(
    project_dir: Path,
) -> None:
    with BeadProject(project_dir) as proj:
        task = proj.create(
            "Check shape", IssueType.TASK, task_type="bug", size=PhaseSize.SMALL
        ).id
        baseline = read_launch_baseline(proj.beads_dir, task)

    assert isinstance(baseline, LaunchBeadBaseline)
    assert baseline.bead_id == task
    assert baseline.event_ids
    assert baseline.at.endswith("Z")


def test_plain_task_launch_without_sase_block_seeds_baseline(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.bead.cli_work_task import launch_task_bead_work
    from sase.bead.work import VCSLaunchContext
    from sase.macro.models import InputArg, InputType
    from sase.macro.tags import MacroTag
    from sase.macro.workflow_models import Workflow
    from tests.test_bead.cli_work_helpers import FakeLaunchResult

    worker = Workflow(
        name="bd/work_task",
        description="Work task",
        tags=frozenset({MacroTag.work_task_bead}),
        inputs=[InputArg(name="bead_id", type=InputType.WORD)],
    )
    monkeypatch.setattr(
        "sase.bead.macros.resolve_work_task_macro",
        lambda **_kwargs: worker,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: [FakeLaunchResult()],
    )

    with BeadProject(project_dir) as proj:
        task = proj.create(
            "Plain bug task", IssueType.TASK, task_type="bug", size=PhaseSize.SMALL
        ).id
        result = launch_task_bead_work(
            proj, task, dry_run=False, yes=True, no_push=True
        )
    assert result.launched

    note_id = _add_person_note(project_dir, task, "Note before first turn.")
    _start_owner_turn(monkeypatch, project_dir, task, task)
    session = current_change_session()
    assert session is not None
    unread = unread_bead_changes(session, cwd=project_dir)
    assert [change.event_id for change in unread] == [note_id]
