"""Standing tasks through the CLI, scheduler history and a real temporary store."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.axe import (
    config,
    standing_agents,
    standing_detail,
    standing_inventory,
    standing_rows,
    standing_start,
    state,
)
from sase.bead import cli as bead_cli
from sase.bead.changes.origin import bead_event_origin
from sase.bead.cli_detail import (
    render_issue_detail,
    render_issue_detail_json,
    resolve_issue_detail,
)
from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
from sase.bead.model import Issue, IssueType, Status
from sase.bead.operation_context import local_operation_context
from sase.bead.project import BeadProject
from sase.core.rust import require_rust_binding
from sase.main import standing_handler
from sase.scripts._bead_task_triage_state import gateable_beads
from tests._bead_cancel_helpers import (
    PROJECT,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._standing_agents_helpers import (
    AgentWorld,
    agent_world,  # noqa: F401 (registers the agents fixture)
)
from tests._standing_launch_helpers import (
    ROUTINE,
    proposal,
    standing_world,  # noqa: F401 (registers the standing fixture)
)
from tests.main.parser_cli_helpers import parse_sase_args
from tests.test_bead.resolution_test_helpers import bead_store_snapshot

pytest_plugins = ["tests.axe_chop_runner_fixtures"]


def _command(*args: str) -> int:
    return standing_handler.handle_standing_command(
        parse_sase_args(["standing", *args])
    )


def _task(project: BeadProject, key: str = "docs") -> Issue:
    return project.create(
        "Docs match the code",
        IssueType.TASK,
        size="small",
        task_type="standing",
        external_ref=f"standing:{key}",
    )


def _run(project: BeadProject, task: Issue, index: int, *, ready: bool = False) -> str:
    ref = f"job-run:daily/refresh/{index}"
    store = str(project.beads_dir)
    response = require_rust_binding("bead_standing_start")(
        store,
        {
            "standing_id": task.id,
            "external_ref": ref,
            "title": f"Refresh {index}",
            "size": "small",
            "item": f"doc-{index}.md",
            "evidence": "outdated",
            "created_by": f"requester-{index}",
            "now": f"2026-07-01T12:{index:02d}:00Z",
            "ready": ready,
        },
        origin="host",
    )
    if not ready:
        require_rust_binding("bead_standing_hold")(store, ref, origin="host")
    return str(response["issue"]["id"])


def _configure(monkeypatch: pytest.MonkeyPatch, project_dir: Path) -> None:
    with BeadProject(project_dir) as project:
        store = bead_store_snapshot(
            "gh_team__demo",
            project_dir,
            beads_dir=project.beads_dir,
            project_label="Demo",
            project_refs=frozenset({"gh_team__demo", "Demo"}),
        )
    for module in (standing_inventory, standing_handler, standing_start):
        monkeypatch.setattr(module, "enabled_project_store_snapshots", lambda: (store,))
    monkeypatch.setattr(
        standing_handler,
        "resolve_operation_context_for_project",
        lambda *args, **kwargs: local_operation_context(),
    )
    routine = config._parse_lumberjacks(
        {
            "daily": {
                "description": "Checks",
                "chops": {
                    "refresh": {
                        "description": "Refresh docs",
                        "standing": "default-key",
                        "for_each": [
                            {
                                "project": "gh_team__demo",
                                "overrides": {"standing": "docs"},
                            }
                        ],
                    },
                    "legacy": {"description": "No standing key"},
                },
            }
        }
    )
    monkeypatch.setattr(
        standing_inventory,
        "load_axe_config",
        lambda: config.AxeConfig(lumberjacks=routine),
    )
    state.write_chop_run(
        state.ChopRunEntry(
            run_id="check1",
            lumberjack_name="daily",
            chop_name=routine["daily"].chops[0].name,
            started_at="2026-07-01T11:59:00Z",
            finished_at="2026-07-01T12:00:00Z",
            duration_ms=1,
            status="no_op",
            reason="No new commits",
        )
    )


def test_list_new_pause_resume_and_reopen(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _configure(monkeypatch, project_dir)
    assert _command() == 0
    listing = capsys.readouterr().out
    assert "no standing task yet" in listing and "daily/refresh" in listing
    assert "gh_team" not in listing and "legacy" not in listing

    def decline(prompt: str) -> str:
        assert "Create standing task" in prompt
        assert "No new commits" in capsys.readouterr().out
        return "n"

    monkeypatch.setattr("builtins.input", decline)
    assert _command("new", "-t", "Docs match the code") == 0
    with BeadProject(project_dir) as project:
        assert not project.list_issues()
    assert (
        _command("new", "refresh", "-P", "demo", "-t", "Docs match the code", "-y") == 0
    )
    with BeadProject(project_dir) as project:
        [task] = project.list_issues()
        assert task.external_ref == "standing:docs"
        assert task.task_type == "standing"
        orphan = _task(project, "another")
    assert _command("new", "-y") == 1
    assert "already exists" in capsys.readouterr().err
    assert _command("pause", task.id, "-r", "Release freeze") == 0
    capsys.readouterr()
    assert _command("list", "-f", "json") == 0
    paused, remote = json.loads(capsys.readouterr().out)
    assert paused["project"] == "Demo" and paused["state"] == "paused"
    assert paused["reason"] == "Release freeze"
    assert paused["last_check"]["summary"] == "No new commits"
    assert remote["id"] == orphan.id and remote["last_check"] is None
    assert _command() == 0
    listing = capsys.readouterr().out
    assert f"sase standing resume {task.id}" in listing
    assert "1 needs you" in listing and orphan.id in listing
    assert _command("resume", task.id) == 0
    with BeadProject(project_dir) as project:
        fields = project.show(task.id).task_type_fields
        assert "resumed_at" in fields and "paused_at" not in fields
        project.close([task.id], reason="retired")
    prompts: list[str] = []

    def confirm(prompt: str) -> str:
        prompts.append(prompt)
        return "yes"

    monkeypatch.setattr("builtins.input", confirm)
    assert _command("new", "daily/refresh") == 0
    assert prompts[0].startswith(f"Reopen {task.id}")
    with BeadProject(project_dir) as project:
        assert project.show(task.id).status is Status.OPEN
        assert len(project.list_issues()) == 2


@pytest.mark.parametrize("args", [("new",), ("pause", "demo-1"), ("resume", "demo-1")])
def test_agent_mutations_fail_before_store_or_prompt(
    args: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    with bead_event_origin("agent"):
        assert _command(*args) == 1
    assert "/sase_gate" in capsys.readouterr().err


def test_an_agent_can_ask_for_a_run_even_if_the_check_fails(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _configure(monkeypatch, project_dir)
    with BeadProject(project_dir) as project:
        task = _task(project)
    monkeypatch.setenv("SASE_AGENT_NAME", "helper")
    assert _command("start", task.id, "-w", "The API changed") == 0
    said = capsys.readouterr().out
    with BeadProject(project_dir) as project:
        [request] = [bead for bead in project.list_issues() if bead.task_type == "run"]
    assert f"Requested {request.id} on {task.id}" in said
    assert (request.status, request.creation_reason) == (
        Status.READY,
        "The API changed",
    )
    assert request.task_type_fields["evidence"].startswith("The check could not tell")


def test_show_has_bounded_run_history_including_released_holds(
    project: BeadProject,
) -> None:
    task = _task(project)
    runs = []
    for index in range(21):
        run_id = _run(project, task, index)
        runs.append(run_id)
        require_rust_binding("bead_standing_settle")(
            str(project.beads_dir),
            run_id,
            {
                "verdict": "fixed",
                "summary": "Updated",
                "verify": "Check docs",
                "evidence": ["abcdef0"],
                "now": f"2026-07-01T12:{index:02d}:01Z",
            },
            origin="host",
        )
    detail = resolve_issue_detail(project, task.id)
    assert not detail.depends_on
    text = render_issue_detail(detail, relativize_design=False)
    assert "RUNS · 21 total, newest 20 shown" in text
    assert "doc-0.md" not in text and "doc-20.md · Updated" in text
    assert "✓" in text and "fixed" in text
    payload = json.loads(render_issue_detail_json(detail))
    assert payload["runs_total"] == 21
    assert [run["id"] for run in payload["runs"]] == runs[:0:-1]
    assert payload["runs"][0]["task_type_fields"]["verdict"] == "fixed"


def test_newer_requests_do_not_hide_an_active_run(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, project_dir)
    with BeadProject(project_dir) as project:
        task = _task(project)
        active = _run(project, task, 0)
        for index in range(1, 21):
            _run(project, task, index, ready=True)
        detail = resolve_issue_detail(project, task.id)
        assert len(detail.runs) == 20
        assert all(run.status is Status.READY for run in detail.runs)
        assert "[RUNNING]" in render_issue_detail(detail, relativize_design=False)
    [row] = standing_rows.standing_rows()
    assert row.state == "running" and row.run_id == active


def test_open_run_is_folded_and_is_activity_not_a_blocker(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with BeadProject(project_dir) as project:
        task = _task(project)
        run_id = _run(project, task, 1)
        assert not gateable_beads(
            project.beads_dir, today=date.today(), release="1.0.0"
        )
        with pytest.raises(TaskBeadWorkError, match=f"sase standing start {task.id}"):
            launch_task_bead_work(
                project, task.id, dry_run=True, yes=True, no_push=True
            )
    bead_cli.handle_bead_list(parse_sase_args(["bead", "list"]))
    text = capsys.readouterr().out
    assert task.id in text and "running · 1 run" in text and run_id not in text
    bead_cli.handle_bead_list(parse_sase_args(["bead", "list", "-T", "run"]))
    assert run_id in capsys.readouterr().out
    bead_cli.handle_bead_blocked(parse_sase_args(["bead", "blocked"]))
    assert "No blocked issues" in capsys.readouterr().out


def test_scheduler_beads_do_not_enter_ordinary_sweeps(
    project: BeadProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from sase.bead._stranded_facts_beads import payload_for_snapshot
    from sase.doctor._bead_store import _claim_advisories
    from sase.external_mirror._issue_planning import build_identity_index
    from sase.scripts import sase_chop_bead_stale_cleanup as cleanup
    from sase.scripts._bead_gate_projects import ProjectInventory
    from sase.task_types import get_task_type_registry

    task = _task(project)
    request = project.show(_run(project, task, 1, ready=True))
    # Only the request needs a person, and only through its own gate.
    gateable = gateable_beads(project.beads_dir, today=date.today(), release="1.0.0")
    assert [issue.id for issue in gateable] == [request.id]
    candidates = [task, request]
    assert not payload_for_snapshot("demo", 100, candidates, [])["beads"]
    scan = Mock()
    monkeypatch.setattr("sase.doctor._bead_store.scan_agent_artifacts", scan)
    assert not _claim_advisories(candidates, project.root_dir)
    scan.assert_not_called()
    mirrored = [
        replace(issue, external_ref="github:owner/repo#1", refs=["bug:1"])
        for issue in candidates
    ]
    assert not build_identity_index(mirrored, project="demo")

    monkeypatch.setattr(cleanup, "_ready_task_beads", lambda path: candidates)
    monkeypatch.setattr(cleanup, "stale_task_bead", lambda *args, **kwargs: True)
    entries, skipped, _ = cleanup._collect_stale(
        Mock(),
        ProjectInventory((("demo", project.beads_dir),)),
        min_plus_ones=1,
        stale_after_days=1,
        now=datetime.now(UTC),
        task_type_registry=get_task_type_registry(),
    )
    assert not skipped and not entries


def test_scheduled_facts_are_local_and_ignore_manual_checks(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, project_dir)
    with BeadProject(project_dir) as project:
        task = _task(project)
        other = _task(project, "remote")
    [job] = standing_inventory.configured_jobs(
        standing_inventory.enabled_project_store_snapshots()
    )
    for source in ("scheduled", "manual"):
        state.write_chop_run(
            state.ChopRunEntry(
                run_id=source,
                lumberjack_name=job.routine,
                chop_name=job.instance,
                started_at="2026-07-02T11:59:00Z",
                finished_at="2026-07-02T12:00:00Z",
                duration_ms=1,
                status="success",
                reason=source,
                source="scheduled" if source == "scheduled" else "manual",
                result={"findings": []},
            )
        )
    by_id = {row.id: row for row in standing_rows.standing_rows()}
    assert by_id[other.id].job is None
    assert by_id[task.id].state == "true"
    check = by_id[task.id].last_check
    assert check is not None and check.summary == "scheduled"


@pytest.mark.parametrize(
    ("result", "summary"),
    [
        (
            {
                "report": {
                    "blocks": [
                        {"kind": "text", "text": "Looked at the last release"},
                        {"kind": "headline", "text": "Cannot tell yet"},
                        {"kind": "headline", "text": "Something else"},
                    ]
                }
            },
            "Cannot tell yet",
        ),
        ({"report": {"blocks": []}}, "check_failed"),
        ({}, "check_failed"),
    ],
)
def test_a_failed_check_says_what_its_headline_says(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: dict[str, object],
    summary: str,
) -> None:
    _configure(monkeypatch, project_dir)
    with BeadProject(project_dir) as project:
        _task(project)
    [job] = standing_inventory.configured_jobs(
        standing_inventory.enabled_project_store_snapshots()
    )
    state.write_chop_run(
        state.ChopRunEntry(
            run_id="check2",
            lumberjack_name=job.routine,
            chop_name=job.instance,
            started_at="2026-07-02T11:59:00Z",
            finished_at="2026-07-02T12:00:00Z",
            duration_ms=1,
            status="check_error",
            error="check_failed",
            source="scheduled",
            result=result,
        )
    )
    [row] = standing_rows.standing_rows()
    assert row.state == "error"
    assert row.last_check is not None and row.last_check.summary == summary


def test_an_undecided_check_leaves_the_task_open_and_says_why(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, project_dir)
    with BeadProject(project_dir) as project:
        _task(project)
    [job] = standing_inventory.configured_jobs(
        standing_inventory.enabled_project_store_snapshots()
    )
    reason = "nothing has tried the fix yet"
    state.write_chop_run(
        state.ChopRunEntry(
            run_id="check2",
            lumberjack_name=job.routine,
            chop_name=job.instance,
            started_at="2026-07-02T11:59:00Z",
            finished_at="2026-07-02T12:00:00Z",
            duration_ms=1,
            status="no_op",
            reason=reason,
            source="scheduled",
            result={"status": "undecided", "reason": reason},
        )
    )
    [row] = standing_rows.standing_rows()
    assert row.state == "open"
    assert row.last_check is not None and row.last_check.summary == reason


# --- Runs that wait for their first agent ----------------------------------------


def _shown(agents: AgentWorld, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """Return the state of the list and what it waits for, as the details do."""
    world = agents.standing
    chop = replace(world.chop, target={"project": PROJECT})
    routines = {ROUTINE: SimpleNamespace(name=ROUTINE, chops=[chop])}
    store = bead_store_snapshot(
        PROJECT,
        world.tmp_path,
        beads_dir=world.beads_dir,
        project_label=PROJECT,
        project_refs=frozenset({PROJECT}),
    )
    monkeypatch.setattr(
        standing_inventory, "enabled_project_store_snapshots", lambda: (store,)
    )
    monkeypatch.setattr(
        standing_inventory,
        "load_axe_config",
        lambda: SimpleNamespace(lumberjacks=routines),
    )
    [row] = standing_rows.standing_rows()
    assert row.id is not None
    detail = standing_detail.load_standing_detail(
        PROJECT, world.beads_dir, world.bead(row.id)
    )
    assert detail.state == row.state
    assert row.run_id == world.runs(world.bead(row.id))[0].id
    waiting = dict(detail.facts).get("Waiting", "")
    assert waiting.endswith(row.reason) if row.state == "waiting" else not waiting
    return row.state, waiting or row.run_id


def test_a_run_waits_until_one_of_its_agents_starts(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents.standing.task()
    agents.standing.reports(proposal("split"), proposal("review"))
    run = agents.launch()
    assert _shown(agents, monkeypatch) == ("running", run.id)

    agents.queue("split", waiting_for=["other-agent"])
    assert _shown(agents, monkeypatch) == ("running", run.id)

    agents.queue("review", waiting_for=["split"])
    agents.make_older(hours=2)
    # The pinned clock of these tests is behind the scheduler's.
    monkeypatch.setattr("sase.core.time.local_now", lambda: datetime.now())
    state_shown, reason = _shown(agents, monkeypatch)
    assert state_shown == "waiting"
    assert reason.startswith(f"{run.id} · ")
    assert "split waits for other-agent" in reason
    assert "review waits for split" in reason


def test_launches_without_a_turn_say_what_they_wait_for(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents.standing.task()
    run = agents.launch()
    monkeypatch.setattr(
        standing_agents,
        "look_at_agents",
        lambda *_args: standing_agents.RunAgents(working=True),
    )
    monkeypatch.setattr(
        standing_agents, "queued_launches", lambda *_args: ("split: queued",)
    )
    assert _shown(agents, monkeypatch) == ("waiting", f"{run.id} · split: queued")


@pytest.mark.parametrize("problem", ["gap", "error", "reviewed", "started", "ended"])
def test_a_run_reads_as_running_unless_it_surely_waits(
    agents: AgentWorld, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    agents.standing.task()
    run = agents.launch()
    agents.queue("split")
    looks: list[str] = []

    def look(*_args: object) -> standing_agents.RunAgents:
        looks.append(problem)
        if problem == "error":
            raise OSError("no such directory")
        return standing_agents.RunAgents(gap="a turn cannot be read")

    monkeypatch.setattr(standing_agents, "look_at_agents", look)
    [opened] = agents.open
    if problem == "reviewed":
        replace(opened, review=True).save()
    elif problem == "started":
        replace(opened, seen_started=True).save()
    elif problem == "ended":
        replace(opened, ended_at=opened.started_at).save()
    expected = "checking" if problem == "ended" else "running"
    assert _shown(agents, monkeypatch) == (expected, run.id)
    # Nothing is left to see once the agents have ended.
    assert bool(looks) == (problem in {"gap", "error", "started"})


def test_what_needs_a_person_comes_first(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, project_dir)
    with BeadProject(project_dir) as project:
        closed, idle, busy, paused = (
            _task(project, key) for key in ("closed", "idle", "busy", "paused")
        )
        run_id = _run(project, busy, 1)
        project.close([closed.id], reason="retired")
        project.set_standing_pause(paused.id, "Release freeze")
    rows = standing_rows.standing_rows()
    assert [(row.id, row.state) for row in rows] == [
        (paused.id, "paused"),
        # The job of this project that has no task yet.
        (None, "missing"),
        (busy.id, "running"),
        (idle.id, "open"),
        (closed.id, "closed"),
    ]
    assert [bool(row.needs_you) for row in rows] == [True, True, False, False, False]
    assert rows[1].needs_you[0]["command"] == "sase standing new daily/refresh -P Demo"
    assert rows[2].run_id == run_id
