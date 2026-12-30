"""Approved plan summaries in the shared bead read/show detail view."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import shlex
import subprocess

import pytest

from sase.bead import cli as bead_cli
from sase.bead.cli_detail_style import DetailPalette, DetailStyle
from sase.bead.model import BeadLink, BeadTier, Issue, IssueType, Status
from sase.bead.project import BeadProject
from sase.bead_status_presentation import bead_status_presentation
from sase.main.parser import create_parser
from sase.sdd.artifact_link_beads import add_bead_endpoint_link, rows_from_bead_issues
from tests._conftest_environment import redirect_sase_home
from tests.test_bead.cli_show_style_test_helpers import install_view, strip_sgr
from tests.test_bead.resolution_test_helpers import bead_store_snapshot
from tests.test_bead.sync_test_helpers import init_git_repo

_REASON = "approved plan for this task"
_REF = "plan:202612/copy.md"
_LINK = BeadLink(_REF, "implements", _REASON, origin="derived", direction="in")


def _archive(root: Path, plans: dict[str, str]) -> None:
    root.mkdir(parents=True)
    init_git_repo(root)
    for ref, fields in plans.items():
        path = root / ref.removeprefix("plan:")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\n{fields}\n---\n# Plan\n", encoding="utf-8")
    for args in (["add", "."], ["commit", "-m", "Archive approved plan"]):
        subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)


def _view(capsys: pytest.CaptureFixture[str], command: str, *args: str) -> str:
    argv = ["bead", command, *args, "--pager", "never"]
    if command == "read":
        argv.extend(["-r", "Find the approved plan"])
    parsed = create_parser().parse_args(argv)
    handler = (
        bead_cli.handle_bead_read if command == "read" else bead_cli.handle_bead_show
    )
    handler(parsed)
    return capsys.readouterr().out


@pytest.fixture
def archive(project_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    redirect_sase_home(monkeypatch, project_dir / "home")
    monkeypatch.setattr(
        "sase.bead.cli_detail_links.resolve_artifact_link_store", lambda: None
    )
    return project_dir / "sdd" / "plans"


def test_real_stored_link_and_no_links(
    project_dir: Path,
    archive: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with BeadProject(project_dir) as project:
        task = project.create("Copy", IssueType.TASK, task_type="bug", size="small")
        add_bead_endpoint_link(
            project.beads_dir,
            issue_id=task.id,
            target_ref=_REF,
            relation="implements",
            description=_REASON,
            origin="derived",
            direction="in",
        )
    _archive(
        archive,
        {
            _REF: (
                f"tier: tale\nbead: {task.id}\ntitle: Copy draft\n"
                "goal: Keep the text.\ncreate_time: 2026-12-29 18:11:45"
            )
        },
    )
    (archive / "202612/copy.md").write_text("uncommitted edit", encoding="utf-8")

    show = _view(capsys, "show", task.id)
    assert (
        "APPROVED PLANS (1)\n  ✓ Copy draft\n    tale · approved 2026-12-29 18:11\n    Keep the text."
        in show
    )
    assert show.count(_REF) == 1 and "sase artifact read" not in show
    assert "LINKS (" not in show
    read = _view(capsys, "read", task.id)
    assert f'→ sase artifact read {_REF} "<why>"' in read
    wire = json.loads(_view(capsys, "read", task.id, "-f", "json"))
    assert wire["artifact_links"][0]["counterpart_ref"] == _REF
    (plan,) = wire["approved_plans"]
    assert plan["approved_at"].startswith("2026-12-29T18:11:45")
    assert plan == {
        "ref": _REF,
        "title": "Copy draft",
        "goal": "Keep the text.",
        "tier": "tale",
        "approved_at": plan["approved_at"],
        "epic_id": None,
    }

    # Pinning the caller's own project must not add a redundant -p.
    local = bead_store_snapshot("test-project", project_dir, task.id)
    monkeypatch.setattr(
        "sase.bead.cross_project.origin_for_project_ref", lambda _ref: local.origin
    )
    pinned = _view(capsys, "read", task.id, "-P", "test-project")
    assert f'→ sase artifact read {_REF} "<why>"' in pinned

    def unexpected(*_args: object) -> None:
        pytest.fail("link lookup with --no-links")

    monkeypatch.setattr(
        "sase.workspace_provider._snapshot_git.run_git_bytes", unexpected
    )
    for command in ("read", "show"):
        hidden = _view(capsys, command, task.id, "--no-links")
        assert "APPROVED PLANS" not in hidden and _REF not in hidden
        hidden_json = json.loads(
            _view(capsys, command, task.id, "--no-links", "-f", "json")
        )
        assert (
            "approved_plans" not in hidden_json and "artifact_links" not in hidden_json
        )
        assert "links" not in hidden_json["issue"]


def test_order_epic_status_style_and_wrapping(
    archive: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tied = "plan:202612/a.md"
    epic_ref = "plan:202612/epic.md"
    undated = "plan:202612/another.md"
    task = Issue(
        "bd-1",
        "Task",
        issue_type=IssueType.TASK,
        parent_id="bd-0",
        links=[
            replace(_LINK, target_ref=ref)
            for ref in (_REF, undated, epic_ref, tied, _REF)
        ],
    )
    child = Issue(
        "bd-1.1",
        "Child",
        issue_type=IssueType.PLAN,
        parent_id=task.id,
        tier=BeadTier.EPIC,
        status=Status.IN_PROGRESS,
    )
    install_view(monkeypatch, {task.id: task, child.id: child})
    tale = 'tier: tale\nbead: bd-1\ncreate_time: "2026-12-01 10:25:15"'
    _archive(
        archive,
        {
            tied: tale + "\ntitle: First",
            _REF: tale + "\ntitle: Second",
            epic_ref: (
                "tier: epic\nparent_bead: bd-1\nbead_id: bd-1.1\n"
                "title: Newest\ncreate_time: 2026-12-29 09:06:30\n"
                "goal: Keep the command on one line and wrap this longer goal for reading."
            ),
            undated: (
                "tier: legend\nparent_bead: bd-1\nbead_id: bd-2.1\n"
                "title: Undated\ncreate_time: unknown"
            ),
        },
    )
    flags = (task.id, "--wrap", "36", "--color", "always")
    plain = _view(capsys, "read", *flags, "--style", "plain")
    rich = _view(capsys, "read", *flags, "--style", "rich")
    assert strip_sgr(rich) == plain
    assert (
        plain.index("PARENT")
        < plain.index("APPROVED PLANS (4)")
        < plain.index("CHILDREN")
    )
    section = plain.split("APPROVED PLANS (4)")[1].split("CHILDREN")[0]
    assert "epic bd-1.1 [IN_PROGRESS] · approved 2026-12-29 09:06" in section
    badge = DetailPalette.for_style(DetailStyle.RICH).accent(
        "[IN_PROGRESS]", bead_status_presentation(child.status).cli_style
    )
    assert badge in rich.split("CHILDREN")[0]
    assert "    Keep the command on one line and\n    wrap this longer goal" in section
    assert f'→ sase artifact read {epic_ref} "<why>"' in section
    assert [line.strip() for line in section.splitlines() if "✓" in line] == [
        "✓ Newest",
        "✓ First",
        "✓ Second",
        "✓ Undated",
    ]
    assert "approved" not in section.split("✓ Undated")[1]
    assert "bd-2.1" not in section
    plans = json.loads(_view(capsys, "show", task.id, "-f", "json"))["approved_plans"]
    assert [plan["ref"] for plan in plans] == [epic_ref, tied, _REF, undated]
    assert plans[0]["epic_id"] == child.id
    assert plans[-1]["approved_at"] is None and plans[-1]["epic_id"] is None


def test_no_draft_wrong_month_or_wrong_sponsor(
    archive: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wrong = "plan:202612/wrong.md"
    broken = "plan:202612/broken.md"
    task = Issue(
        "bd-1",
        "Task",
        issue_type=IssueType.TASK,
        links=[replace(_LINK, target_ref=ref) for ref in (_REF, wrong, broken)],
    )
    install_view(monkeypatch, {task.id: task})
    draft = "tier: tale\nbead: bd-1\ntitle: Hidden draft"
    _archive(
        archive,
        {
            "plan:202611/copy.md": draft,
            wrong: "tier: epic\nparent_bead: bd-2\nbead: bd-1\ntitle: Hidden sponsor",
            broken: "title: [broken",
        },
    )
    (archive / "202612/copy.md").write_text(f"---\n{draft}\n---\n", encoding="utf-8")
    local = archive.parent / "proposals"
    _archive(local, {_REF: draft})
    monkeypatch.setattr(
        "sase.bead._cli_query_show.plan_reference_roots", lambda: (archive, local)
    )
    read = _view(capsys, "read", task.id)
    assert "Hidden" not in read
    assert f"✓ {_REF}" in read and read.count("Approved copy unavailable here") == 3
    assert f'After sync → sase artifact read {_REF} "<why>"' in read
    show = _view(capsys, "show", task.id)
    assert show.count(_REF) == 1 and "Hidden" not in show
    plans = json.loads(_view(capsys, "show", task.id, "-f", "json"))["approved_plans"]
    assert plans == [
        {
            "ref": ref,
            "title": None,
            "goal": None,
            "tier": None,
            "approved_at": None,
            "epic_id": None,
        }
        for ref in (broken, _REF, wrong)
    ]


def test_only_owned_approval_rows_move_out_of_links(
    archive: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    task = Issue(
        "bd-1",
        "Task",
        issue_type=IssueType.TASK,
        links=[
            _LINK,
            replace(_LINK, target_ref="plan:202612/manual.md", origin="manual"),
            replace(
                _LINK,
                target_ref="plan:202612/older.md",
                description="derived from the plan's `bead_id:` frontmatter field",
            ),
            replace(_LINK, direction="out"),
            replace(_LINK, relation="related"),
            replace(_LINK, target_ref="research:202612/study.md"),
        ],
    )
    install_view(monkeypatch, {task.id: task})
    pending = replace(task, links=[replace(_LINK, target_ref="plan:202612/pending.md")])

    class Store:
        def load_artifact_rows(self, _ref: str, *, bead_owned_rows: list) -> list:
            return [*bead_owned_rows, *rows_from_bead_issues([pending])]

    monkeypatch.setattr("sase.bead.cli_detail_links.resolve_artifact_link_store", Store)
    text = _view(capsys, "show", task.id)
    assert "APPROVED PLANS (1)" in text
    links = text.split("LINKS (6)")[1]
    for name in ("manual.md", "older.md", "pending.md", "study.md"):
        assert name in links
    assert "→ implements" in links and "↔ related" in links
    assert "    derived\n" in links and "derived · added" not in links
    assert "manual · added 1970-01-01T00:00:00Z by bead-store" in links
    wire = json.loads(_view(capsys, "show", task.id, "-f", "json"))
    assert [plan["ref"] for plan in wire["approved_plans"]] == [_REF]
    assert len(wire["artifact_links"]) == 7


@pytest.mark.parametrize("kind", [IssueType.PHASE, IssueType.PLAN])
def test_approval_rows_on_non_tasks_stay_in_links(
    kind: IssueType,
    archive: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    issue = Issue(
        "bd-1",
        "Non-task",
        issue_type=kind,
        tier=BeadTier.EPIC if kind is IssueType.PLAN else None,
        links=[_LINK],
    )
    install_view(monkeypatch, {issue.id: issue})
    text = _view(capsys, "show", issue.id)
    assert "APPROVED PLANS" not in text and "LINKS (1)" in text
    assert "approved_plans" not in json.loads(
        _view(capsys, "show", issue.id, "-f", "json")
    )


def test_mixed_project_commands_and_archives(
    archive: Path,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ref = "plan:202612/copy 'draft'.md"
    local = Issue(
        "bd-1",
        "Local",
        issue_type=IssueType.TASK,
        links=[replace(_LINK, target_ref=ref)],
    )
    install_view(monkeypatch, {local.id: local})
    other = project_dir / "other"
    other.mkdir()
    with BeadProject.init(other) as project:
        foreign = project.create(
            "Foreign", IssueType.TASK, task_type="bug", size="small"
        )
        add_bead_endpoint_link(
            project.beads_dir,
            issue_id=foreign.id,
            target_ref=ref,
            relation="implements",
            description=_REASON,
            origin="derived",
            direction="in",
        )
    snapshot = bead_store_snapshot(
        "gh_acme__other", other, foreign.id, project_label="other"
    )
    monkeypatch.setattr(
        "sase.bead.cross_project.enabled_project_store_snapshots", lambda: (snapshot,)
    )
    monkeypatch.setattr(
        "sase.bead._cli_query_show.plan_reference_roots",
        lambda workspace=None: ((workspace or project_dir) / "sdd/plans",),
    )
    _archive(archive, {ref: "tier: tale\nbead: bd-1\ntitle: Here"})
    _archive(
        other / "sdd/plans", {ref: f"tier: tale\nbead: {foreign.id}\ntitle: There"}
    )
    read = _view(capsys, "read", local.id, foreign.id, "--wrap", "25")
    assert (
        "✓ Here" in read
        and "✓ There" in read
        and snapshot.origin.project_key not in read
    )
    commands = [
        shlex.split(line.split("→ ")[1])
        for line in read.splitlines()
        if "sase artifact read" in line
    ]
    assert commands == [
        ["sase", "artifact", "read", ref, "<why>"],
        ["sase", "artifact", "read", "-p", "other", ref, "<why>"],
    ]
    wire = json.loads(_view(capsys, "read", local.id, foreign.id, "-f", "json"))
    assert [item["approved_plans"][0]["title"] for item in wire] == ["Here", "There"]
