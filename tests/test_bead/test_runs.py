"""Runs on a bead: storage, how both sides read, and closes that deliver."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from sase.bead import cli as bead_cli
from sase.bead.cli_detail import (
    IssueDetailIndex,
    render_issue_detail,
    render_issue_detail_json,
    resolve_issue_detail,
)
from sase.bead.model import (
    BeadReturn,
    BeadWorksOn,
    Issue,
    IssueType,
    Resolution,
    ReturnOutcome,
    Status,
)
from sase.bead.project import BeadProject
from sase.bead.run_presentation import run_view
from sase.bead.runs import bead_runs, delivered_bead_ids_from_output
from sase.core import _bead_mutation_crud, bead_mutation_facade, bead_read_facade
from sase.main.parser import create_parser
from sase.scripts import sase_chop_bead_stale_cleanup as stale_cleanup

NAMED_TITLE = "Flaky under the full parallel lane"


def _named(project: BeadProject) -> str:
    named = project.create(NAMED_TITLE, IssueType.TASK, task_type="bug", size="small")
    project.update(named.id, status=Status.READY.value)
    return named.id


def _attach(
    project: BeadProject, named_id: str, title: str = "Fix the tests", **works_on: str
) -> str:
    run = project.create(
        title,
        IssueType.TASK,
        task_type="bug",
        size="small",
        works_on=BeadWorksOn(named_id, **works_on),
    )
    project.update(run.id, status=Status.IN_PROGRESS.value)
    project.add_dependency(named_id, run.id)
    return run.id


def _record(project: BeadProject, run_id: str, outcome: str, summary: str) -> None:
    project.record_return(
        run_id,
        outcome=outcome,
        summary=summary,
        verify="Run the tests",
        no_evidence="A test",
    )


def _show_text(project: BeadProject, bead_id: str) -> str:
    return render_issue_detail(
        resolve_issue_detail(project, bead_id), relativize_design=False
    )


def _show_json(project: BeadProject, bead_id: str) -> dict[str, object]:
    return json.loads(render_issue_detail_json(resolve_issue_detail(project, bead_id)))


def _section(text: str, heading: str) -> list[str]:
    lines = text.splitlines()
    if heading not in lines:
        return []
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if not lines[i]), len(lines))
    return lines[start:end]


def _run_cli(*argv: str) -> None:
    args = create_parser().parse_args(["bead", *argv])
    getattr(bead_cli, f"handle_bead_{argv[0]}")(args)


def test_a_run_stores_the_bead_it_works_on(project_dir: Path) -> None:
    with BeadProject(project_dir) as project:
        named_id = _named(project)
        run = project.show(_attach(project, named_id.rsplit("-", 1)[-1]))
        plain = _show_json(project, named_id)["issue"]
        stored = _show_json(project, run.id)["issue"]

    assert run.works_on == BeadWorksOn(named_id, "when_done")
    assert run.close_requires_return is True
    assert isinstance(stored, dict) and isinstance(plain, dict)
    assert stored["works_on"] == {"bead_id": named_id, "close": "when_done"}
    assert "works_on" not in plain


def test_an_unknown_close_value_loads_and_means_never() -> None:
    assert not BeadWorksOn("sase-lk", "on_accept").closes_when_done
    assert not BeadWorksOn("sase-lk", "never").closes_when_done


def test_create_refuses_a_core_that_would_drop_the_link(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with BeadProject(project_dir) as project:
        named_id = _named(project)
        monkeypatch.setattr(
            _bead_mutation_crud, "optional_rust_binding", lambda _name: None
        )
        assert not bead_mutation_facade.bead_create_supports_works_on()
        with pytest.raises(
            bead_mutation_facade.IncompatibleBeadCreateBindingError,
            match="cannot store the bead that a run works on",
        ):
            _attach(project, named_id)
        assert [issue.id for issue in project.list_issues()] == [named_id]


def test_the_bead_lists_its_runs_apart_from_other_blockers(project_dir: Path) -> None:
    with BeadProject(project_dir) as project:
        named_id = _named(project)
        first = _attach(project, named_id)
        _record(project, first, "partial", "Fixed two of the three rows")
        project.close([first])
        second = _attach(project, named_id, "Fix the last row")
        blocker = project.create(
            "Other blocker", IssueType.TASK, task_type="bug", size="small"
        ).id
        project.add_dependency(named_id, blocker)

        text = _show_text(project, named_id)
        payload = _show_json(project, named_id)
        indexed = IssueDetailIndex.from_issues(project.list_issues()).resolve(
            project.show(named_id)
        )

    runs = _section(text, "RUNS")
    assert [row.split()[1] for row in runs] == [second, first]
    assert runs[0].startswith(f"  ● {second}   running now")
    assert runs[0].endswith("   Fix the last row")
    assert runs[1].startswith(f"  ◐ {first}   partial · ")
    assert runs[1].endswith("   Fixed two of the three rows")
    # Both rows start their last column at the same place.
    assert runs[0].index("Fix the last") == runs[1].index("Fixed two")
    [dependency] = _section(text, "DEPENDS ON")
    assert blocker in dependency

    depends_on, json_runs = payload["depends_on"], payload["runs"]
    assert isinstance(depends_on, list) and isinstance(json_runs, list)
    assert {row["id"] for row in depends_on} == {first, second, blocker}
    assert [row["id"] for row in json_runs] == [second, first]
    assert json_runs[1]["return_outcome"] == "partial"
    assert json_runs[1]["return_summary"] == "Fixed two of the three rows"
    assert json_runs[0]["return_outcome"] is None
    assert [run.id for run in indexed.runs] == [second, first]


@pytest.mark.parametrize(
    ("works_on", "ending"),
    [({}, "closes when done"), ({"close": "never"}, "stays open")],
)
def test_the_run_names_its_bead_below_the_task_type(
    project_dir: Path, works_on: dict[str, str], ending: str
) -> None:
    with BeadProject(project_dir) as project:
        named_id = _named(project)
        run_id = _attach(project, named_id, **works_on)
        blocking = _show_text(project, run_id).splitlines()
        payload = _show_json(project, run_id)
        # The link outlives the dependency, so this needs its own lookup.
        project.remove_dependencies(named_id, [run_id])
        released = _show_text(project, run_id).splitlines()

    line = f"For {named_id} · {NAMED_TITLE} · {ending}"
    assert blocking[blocking.index(line) - 1].startswith("Task type:")
    assert line in released
    link = payload["works_on"]
    assert isinstance(link, dict)
    assert (link["id"], link["delivered"]) == (named_id, False)


def test_a_missing_named_bead_reads_as_not_found(project_dir: Path) -> None:
    with BeadProject(project_dir) as project:
        named_id = _named(project)
        run_id = _attach(project, named_id)
        project.remove_dependencies(named_id, [run_id])
        project.remove_many([named_id])
        text = _show_text(project, run_id)
        payload = _show_json(project, run_id)

    assert f"For {named_id} · (not found) · closes when done" in text.splitlines()
    link = payload["works_on"]
    assert isinstance(link, dict)
    assert (link["resolved"], link["delivered"]) == (False, False)


def test_closing_a_run_names_and_settles_the_bead_it_delivers(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commit, settle = Mock(return_value=True), Mock()
    monkeypatch.setattr("sase.bead.cli_crud_lifecycle.auto_commit_bead_store", commit)
    monkeypatch.setattr(
        "sase.bead.close_gate_settle.settle_closed_task_bead_gates", settle
    )
    with BeadProject(project_dir) as project:
        named_id = _named(project)
        run_id = _attach(project, named_id)
        _record(project, run_id, "done", "Fixed every row")

    _run_cli("close", run_id)

    output = capsys.readouterr().out
    assert f"✓ Closed          {run_id} — Fix the tests" in output
    assert f"↳ Delivered       {named_id} — {NAMED_TITLE}" in output
    assert delivered_bead_ids_from_output(output) == [named_id]
    assert commit.call_args.args[0] == (
        f"chore(beads): close {run_id}, delivering {named_id}"
    )
    assert settle.call_args.args[1] == {run_id, named_id}
    with BeadProject(project_dir) as project:
        named = project.show(named_id)
        payload = _show_json(project, run_id)
    assert named.status is Status.CLOSED
    assert bead_read_facade.delivered_by(named.close_reason) == run_id
    link = payload["works_on"]
    assert isinstance(link, dict) and link["delivered"] is True


def test_closing_a_partial_run_notes_the_bead_and_delivers_nothing(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commit = Mock(return_value=True)
    monkeypatch.setattr("sase.bead.cli_crud_lifecycle.auto_commit_bead_store", commit)
    with BeadProject(project_dir) as project:
        named_id = _named(project)
        run_id = _attach(project, named_id)
        _record(project, run_id, "partial", "Fixed two of the three rows")

    _run_cli("close", run_id)

    output = capsys.readouterr().out
    assert f"+ Noted           {named_id} — {NAMED_TITLE}" in output
    assert delivered_bead_ids_from_output(output) == []
    assert commit.call_args.args[0] == f"chore(beads): close {run_id}"
    with BeadProject(project_dir) as project:
        assert project.show(named_id).status is Status.READY


def test_a_delegated_parent_is_not_called_delivered() -> None:
    outcome: dict[str, object] = {
        "closed_ids": ["sase-1.1", "sase-1", "sase-lk"],
        "cascade_closed_ids": ["sase-1", "sase-lk"],
        "noted_ids": [],
        "issues": [
            {"id": "sase-1.1", "close_reason": None},
            {"id": "sase-1", "close_reason": "delegated work landed"},
            {"id": "sase-lk", "close_reason": "delivered by sase-1"},
        ],
    }
    from sase.bead.mutation_commit import close_mutation_commit_message

    assert (
        close_mutation_commit_message(outcome)
        == "chore(beads): close sase-1.1, delivering sase-lk"
    )


def test_the_stale_sweep_leaves_a_bead_alone_while_a_run_is_on_it(
    project_dir: Path,
) -> None:
    with BeadProject(project_dir) as project:
        named_id = _named(project)
        idle_id = _named(project)
        run_id = _attach(project, named_id)
        store = project.beads_dir
        held = {issue.id for issue in stale_cleanup._ready_task_beads(store)}
        project.close([run_id], resolution="canceled", reason="Not needed")
        released = {issue.id for issue in stale_cleanup._ready_task_beads(store)}

    assert held == {idle_id}
    assert released == {named_id, idle_id}


def _run(**changes: object) -> Issue:
    run = Issue(
        "sase-26a",
        "Fix the tests",
        issue_type=IssueType.TASK,
        status=Status.IN_PROGRESS,
        created_at="2026-12-20T11:46:00Z",
        works_on=BeadWorksOn("sase-lk"),
    )
    return replace(run, **changes)  # type: ignore[arg-type]


def _returned(outcome: ReturnOutcome) -> BeadReturn:
    return BeadReturn(
        outcome,
        "What was done",
        "Run the tests",
        "agent",
        "2026-12-20T12:00:00Z",
        no_evidence="A test",
    )


@pytest.mark.parametrize(
    ("changes", "glyph", "state", "saved_state", "headline"),
    [
        ({}, "●", "running 14m", "running", "Fix the tests"),
        ({"status": Status.OPEN}, "○", "open 14m", "open", "Fix the tests"),
        (
            {"resolution": Resolution.DONE, "return_record": ReturnOutcome.DONE},
            "✓",
            "done · Dec 20",
            "done · 2026-12-20",
            "What was done",
        ),
        (
            {"resolution": Resolution.DONE, "return_record": ReturnOutcome.PARTIAL},
            "◐",
            "partial · Dec 20",
            "partial · 2026-12-20",
            "What was done",
        ),
        (
            {"resolution": Resolution.DONE, "return_record": ReturnOutcome.DECLINED},
            "✗",
            "declined · Dec 20",
            "declined · 2026-12-20",
            "What was done",
        ),
        (
            {"resolution": Resolution.CANCELED},
            "✗",
            "canceled · Dec 20",
            "canceled · 2026-12-20",
            "Fix the tests",
        ),
    ],
)
def test_run_states(
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, object],
    glyph: str,
    state: str,
    saved_state: str,
    headline: str,
) -> None:
    from sase.core import time as core_time

    now = core_time.to_local(datetime.fromisoformat("2026-12-20T12:00:00+00:00"))
    monkeypatch.setattr("sase.core.time.local_now", lambda: now)
    if "resolution" in changes:
        changes = {
            **changes,
            "status": Status.CLOSED,
            "closed_at": "2026-12-20T12:00:00Z",
        }
    if isinstance(outcome := changes.get("return_record"), ReturnOutcome):
        changes = {**changes, "return_record": _returned(outcome)}
    run = _run(**changes)

    view = run_view(run)
    assert (view.glyph, view.state, view.headline) == (glyph, state, headline)
    assert run_view(run, relative=False).state == saved_state


def test_only_dependencies_that_name_the_bead_are_runs() -> None:
    on_it = _run()
    on_another = _run(id="sase-26b", works_on=BeadWorksOn("sase-zz"))
    newer = _run(id="sase-26c", created_at="2026-12-21T00:00:00Z")
    blocker = _run(id="sase-26d", works_on=None)

    runs = bead_runs("sase-lk", (on_it, None, on_another, newer, blocker))

    assert [run.id for run in runs] == ["sase-26c", "sase-26a"]
