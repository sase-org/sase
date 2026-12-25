"""Foreign existing-ID command routing acceptance coverage."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.bead.model import BeadTier, Issue, IssueType, Status
from sase.bead.project import BeadProject
from tests.test_bead._cli_command_routing_acceptance_helpers import (
    assert_dependencies,
    assert_missing,
    assert_notes_contain,
    assert_plus_ones,
    assert_status,
    revision_chain,
    route_enabled_projects,
    route_only_enabled_owner,
    run_bead_entry,
    seed_closed_issue,
    seed_deep_historical_issue,
    seed_dependency_pair,
    seed_issue,
    tree_state,
)


@pytest.mark.parametrize(
    ("name", "setup", "argv", "assertion"),
    [
        (
            "open",
            lambda owner: seed_closed_issue(owner, "Foreign open"),
            lambda issue: ["open", issue.id],
            lambda owner, issue, _out: assert_status(owner, issue.id, Status.OPEN),
        ),
        (
            "note",
            lambda owner: seed_issue(owner, "Foreign note", IssueType.TASK),
            lambda issue: ["note", issue.id, "routed note", "--author", "tester"],
            lambda owner, issue, _out: assert_notes_contain(
                owner,
                issue.id,
                "routed note",
            ),
        ),
        (
            "+1",
            lambda owner: seed_issue(owner, "Foreign +1", IssueType.TASK),
            lambda issue: [
                "+1",
                issue.id,
                "-n",
                "routed evidence",
                "-a",
                "other@example.com",
            ],
            lambda owner, issue, _out: assert_plus_ones(owner, issue.id, 1),
        ),
        (
            "update",
            lambda owner: seed_issue(owner, "Foreign update", IssueType.TASK),
            lambda issue: ["update", issue.id, "--status", "in_progress"],
            lambda owner, issue, _out: assert_status(
                owner,
                issue.id,
                Status.IN_PROGRESS,
            ),
        ),
        (
            "apply-status",
            lambda owner: seed_issue(owner, "Foreign apply", IssueType.TASK),
            lambda issue: ["apply-status", issue.id, "in_progress"],
            lambda owner, issue, _out: assert_status(
                owner,
                issue.id,
                Status.IN_PROGRESS,
            ),
        ),
        (
            "snooze",
            lambda owner: seed_issue(owner, "Foreign snooze", IssueType.TASK),
            lambda issue: [
                "snooze",
                issue.id,
                "-u",
                "2099-01-01T00:00:00Z",
                "-r",
                "waiting",
            ],
            lambda owner, issue, _out: assert_status(owner, issue.id, Status.SNOOZED),
        ),
        (
            "close",
            lambda owner: seed_issue(owner, "Foreign close", IssueType.PLAN),
            lambda issue: ["close", issue.id, "--note", "verified"],
            lambda owner, issue, _out: assert_status(owner, issue.id, Status.CLOSED),
        ),
        (
            "rm",
            lambda owner: seed_issue(owner, "Foreign remove", IssueType.TASK),
            lambda issue: ["rm", issue.id],
            lambda owner, issue, _out: assert_missing(owner, issue.id),
        ),
    ],
)
def test_public_dispatch_routes_foreign_existing_id_mutations(
    name: str,
    setup: Callable[[Path], Issue],
    argv: Callable[[Issue], list[str]],
    assertion: Callable[[Path, Issue, str], None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del name
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    issue = setup(owner)
    route_only_enabled_owner(monkeypatch, owner, issue.id)
    monkeypatch.chdir(caller)

    code, out, err = run_bead_entry(
        argv(issue),
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assertion(owner, issue, out)
    assert not (caller / "sdd" / "beads").exists()


def test_public_dispatch_routes_foreign_dep_add_rm_list_and_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    issue, blocker = seed_dependency_pair(owner)
    route_enabled_projects(monkeypatch, (owner, (issue.id, blocker.id)))
    monkeypatch.chdir(caller)

    code, out, err = run_bead_entry(
        ["dep", "add", issue.id, blocker.id],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert f"{issue.id} depends on {blocker.id}" in out
    assert_dependencies(owner, issue.id, [blocker.id])

    code, out, err = run_bead_entry(
        ["dep", "list", issue.id, "--format", "json"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert issue.id in out
    assert blocker.id in out

    code, out, err = run_bead_entry(
        ["dep", "tree", issue.id, "--format", "json"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert issue.id in out
    assert blocker.id in out

    code, out, err = run_bead_entry(
        ["dep", "rm", issue.id, blocker.id],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert f"{issue.id} no longer depends on {blocker.id}" in out
    assert_dependencies(owner, issue.id, [])
    assert not (caller / "sdd" / "beads").exists()


def test_public_dispatch_routes_foreign_ref_add_list_resolve_and_rm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    issue = seed_issue(owner, "Foreign refs", IssueType.TASK)
    route_only_enabled_owner(monkeypatch, owner, issue.id)
    monkeypatch.chdir(caller)
    reference_workspaces: list[Path | None] = []

    def fake_artifact_context(workspace: Path | None = None) -> None:
        reference_workspaces.append(workspace)
        return None

    monkeypatch.setattr(
        "sase.bead.cli_refs.artifact_reference_context",
        fake_artifact_context,
    )

    code, out, err = run_bead_entry(
        ["ref", "add", issue.id, "plan:owner.md"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert "plan:owner.md" in out

    code, out, err = run_bead_entry(
        ["ref", "list", issue.id, "--resolve", "--json"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert reference_workspaces == [owner]
    payload = json.loads(out)
    assert payload["results"][0]["issue_id"] == issue.id
    assert payload["results"][0]["refs"][0]["rendered"] == "plan:owner.md"

    code, out, err = run_bead_entry(
        ["ref", "rm", issue.id, "plan:owner.md"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert "plan:owner.md" in out
    with BeadProject(owner) as project:
        assert project.show(issue.id).refs == []
    assert not (caller / "sdd" / "beads").exists()


def test_public_dispatch_routes_foreign_history_and_lost_note_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    issue_id = revision_chain(owner)
    route_only_enabled_owner(monkeypatch, owner, issue_id)
    monkeypatch.chdir(caller)

    code, out, err = run_bead_entry(
        ["history", issue_id, "--format", "json"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert json.loads(out)["issue_id"] == issue_id

    code, out, err = run_bead_entry(
        ["history", issue_id, "--lost-notes", "--restore", "--yes"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert code == 0
    assert err == ""
    assert "Restored 2 lost note revisions" in out
    assert_notes_contain(owner, issue_id, "(restored")
    assert not (caller / "sdd" / "beads").exists()


def test_close_foreign_task_settles_gate_in_owner_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    issue = seed_issue(owner, "Foreign task close", IssueType.TASK)
    route_only_enabled_owner(monkeypatch, owner, issue.id)
    monkeypatch.chdir(caller)
    settlements: list[tuple[str, set[str]]] = []
    monkeypatch.setattr(
        "sase.bead.close_gate_settle.settle_closed_task_bead_gates",
        lambda project, ids: settlements.append((project, set(ids))),
    )

    code, _out, err = run_bead_entry(
        ["close", issue.id, "--note", "verified"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assert settlements == [("owner", {issue.id})]


def test_close_foreign_epic_phase_selector_scans_owner_justfile_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    with BeadProject.init(owner) as project:
        epic = project.create("Foreign epic", IssueType.PLAN, tier=BeadTier.EPIC)
        first = project.create("First phase", IssueType.PHASE, parent_id=epic.id)
        second = project.create("Second phase", IssueType.PHASE, parent_id=epic.id)
    owner.joinpath("Justfile").write_text("symvision src\n", encoding="utf-8")
    caller.joinpath("Justfile").write_text(
        f'--epic-symbol "{first.id}(CallerOnly)"\n',
        encoding="utf-8",
    )
    route_enabled_projects(monkeypatch, (owner, (epic.id, first.id, second.id)))
    monkeypatch.chdir(caller)

    code, out, err = run_bead_entry(
        ["close", epic.id, "--phases", "1", "--note", "verified"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assert first.id in out
    assert_status(owner, first.id, Status.CLOSED)
    assert_status(owner, second.id, Status.OPEN)
    assert not (caller / "sdd" / "beads").exists()


def test_deep_foreign_close_from_outside_uses_owner_and_caller_at_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    deep_id = seed_deep_historical_issue(owner)
    (caller / "note.txt").write_text("caller note\n", encoding="utf-8")
    (caller / "reason.txt").write_text("caller reason\n", encoding="utf-8")
    route_only_enabled_owner(monkeypatch, owner, deep_id)
    monkeypatch.chdir(caller)

    code, out, err = run_bead_entry(
        [
            "close",
            deep_id,
            "--note",
            "@note.txt",
            "--reason",
            "@reason.txt",
            "--no-push",
        ],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assert deep_id in out
    with BeadProject(owner) as project:
        closed = project.show(deep_id)
    assert closed.status is Status.CLOSED
    assert closed.close_reason == "caller reason\n"
    assert "caller note" in closed.notes_text
    assert not (caller / "sdd" / "beads").exists()


def test_public_dispatch_work_dry_run_routes_foreign_epic_without_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fake_cli_work_macros: None,
) -> None:
    del fake_cli_work_macros
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    with BeadProject.init(owner) as project:
        epic = project.create("Foreign work", IssueType.PLAN, tier=BeadTier.EPIC)
        phase = project.create("Phase", IssueType.PHASE, parent_id=epic.id)
    route_enabled_projects(monkeypatch, (owner, (epic.id, phase.id)))
    monkeypatch.chdir(caller)
    before = tree_state(owner / "sdd" / "beads")

    code, out, err = run_bead_entry(
        ["work", epic.id, "--dry-run", "--yes", "--wait", f"bead={phase.id}"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assert "Multi-prompt (dry run)" in out
    assert f"#bd/work_phase_bead:{phase.id}" in out
    assert tree_state(owner / "sdd" / "beads") == before
    assert not (caller / "sdd" / "beads").exists()
