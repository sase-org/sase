"""The RESEARCH section in the shared bead read/show detail view."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import shutil

import pytest

from sase.artifact_cli.read import handle_read
from sase.bead.cli_detail_research import _first_heading
from sase.bead.model import BeadLink, BeadTier, Issue, IssueType
from sase.linked_repos import hidden_sidecar_clone_dir, sidecar_repo_clone_dir
from tests._conftest_environment import redirect_sase_home
from tests.main.test_artifact_project_query import _ATLAS, _args, _project
from tests.test_bead.cli_show_style_test_helpers import install_view, strip_sgr
from tests.test_bead.resolution_test_helpers import bead_store_snapshot
from tests.test_bead.test_cli_approved_plans import _LINK, _archive, _view

_OLD = "plan:202612/old.md"
_NEW = "plan:202612/new.md"
_EPIC = "plan:202612/epic.md"
_STUDY = "research:202612/study.md"
_OTHER = "research:202612/other.md"


def _research(*entries: tuple[str, str | None]) -> str:
    return "\nresearch:" + "".join(
        f"\n  - {ref}" if why is None else f"\n  - ref: {ref}\n    why: {why}"
        for ref, why in entries
    )


def _direct(ref: str, why: str) -> BeadLink:
    return BeadLink(ref, "derives-from", why, origin="manual", direction="out")


def _task(*links: BeadLink) -> Issue:
    return Issue("bd-1", "Task", issue_type=IssueType.TASK, links=list(links))


def _section(text: str) -> str:
    assert text.count("\nRESEARCH") == 1
    return text.split("\nRESEARCH")[1].split("\n\n")[0].rstrip("\n")


def _wire(capsys: pytest.CaptureFixture[str], bead: str, *args: str) -> dict:
    return json.loads(_view(capsys, "read", bead, "-f", "json", *args))


@pytest.fixture
def archive(project_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    redirect_sase_home(monkeypatch, project_dir / "home")
    monkeypatch.setattr(
        "sase.bead.cli_detail_links.resolve_artifact_link_store", lambda: None
    )
    return project_dir / "sdd" / "plans"


@pytest.fixture
def sidecars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with the study in this checkout. Returns its plans archive."""
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    primary = _project(tmp_path, "atlas", _ATLAS)
    monkeypatch.chdir(primary)
    path = Path(sidecar_repo_clone_dir(primary, "research"), "202612/study.md")
    path.parent.mkdir(parents=True)
    path.write_text("---\ntitle: x\n---\n\n# The study\n", encoding="utf-8")
    return Path(sidecar_repo_clone_dir(primary, "plans"))


def test_direct_link_moves_out_of_links(
    archive: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task = _task(
        _direct(_STUDY, "Sets the rules"),
        replace(_direct(_OTHER, "Shares a cause"), relation="related"),
        _direct("plan:202612/p.md", "Continues it"),
    )
    install_view(monkeypatch, {task.id: task})

    read = _view(capsys, "read", task.id)
    assert _section(read) == (
        f" (1)\n  ∴ {_STUDY}\n    Sets the rules\n"
        f'    → sase artifact read {_STUDY} "<why>"'
    )
    links = read.split("LINKS (2)")[1]
    assert _OTHER in links and "plan:202612/p.md" in links and _STUDY not in links

    show = _view(capsys, "show", task.id)
    assert _section(show) == f" (1)\n  ∴ {_STUDY}\n    Sets the rules"
    wire = _wire(capsys, task.id)
    assert wire["research"] == [
        {"ref": _STUDY, "why": "Sets the rules", "title": None, "plan": None}
    ]
    assert len(wire["artifact_links"]) == 3

    assert "RESEARCH" not in _view(capsys, "read", task.id, "--no-links")
    assert "research" not in _wire(capsys, task.id, "--no-links")


def test_newest_plans_reason_wins_and_each_report_shows_once(
    archive: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task = _task(
        _direct(_STUDY, "Direct reason"),
        _direct("research:202612/direct.md", "Only here"),
        replace(_LINK, target_ref=_OLD),
        replace(_LINK, target_ref=_NEW),
    )
    install_view(monkeypatch, {task.id: task})
    tale = "tier: tale\nbead: bd-1\ntitle: T\ncreate_time: 2026-12-0"
    _archive(
        archive,
        {
            _OLD: tale + "1 10:00:00" + _research((_STUDY, "Old"), (_OTHER, "Kept")),
            _NEW: tale + "2 10:00:00" + _research((_STUDY, "New"), (_OTHER, None)),
        },
    )

    read = _view(capsys, "read", task.id)
    assert (
        read.index("APPROVED PLANS (2)") < read.index("RESEARCH (3)")
        and "LINKS (" not in read
    )
    assert "Direct reason" not in read and "    Old" not in read
    assert [
        (item["ref"], item["why"], item["plan"])
        for item in _wire(capsys, task.id)["research"]
    ] == [
        (_STUDY, "New", _NEW),
        # A plain entry has no reason, so it must not hide an older one.
        (_OTHER, "Kept", _OLD),
        ("research:202612/direct.md", "Only here", None),
    ]


@pytest.mark.parametrize("tier", ["epic", "legend"])
def test_epic_and_phase_show_the_epic_plans_research(
    tier: str,
    sidecars: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic = Issue(
        "bd-1", "Epic", issue_type=IssueType.PLAN, tier=BeadTier.EPIC, design=_EPIC
    )
    phase = Issue("bd-1.1", "Phase", issue_type=IssueType.PHASE, parent_id=epic.id)
    install_view(monkeypatch, {epic.id: epic, phase.id: phase})
    _archive(
        sidecars,
        {_EPIC: f"tier: {tier}" + _research((_STUDY, "Rules"), (_OTHER, None))},
    )

    for bead in (epic, phase):
        # The plan is the bead's own, so --no-links keeps it.
        for flags in ((), ("--no-links",)):
            read = _view(capsys, "read", bead.id, *flags)
            assert _section(read) == (
                f" (2)\n  ∴ The study\n    Rules\n    from {_EPIC}\n"
                f'    → sase artifact read {_STUDY} "<why>"\n'
                f"  ∴ {_OTHER}\n    from {_EPIC}\n"
                f'    → sase artifact read {_OTHER} "<why>"'
            )
            assert _wire(capsys, bead.id, *flags)["research"] == [
                {"ref": _STUDY, "why": "Rules", "title": "The study", "plan": _EPIC},
                {"ref": _OTHER, "why": None, "title": None, "plan": _EPIC},
            ]
        assert f"    from {_EPIC}\n    {_STUDY}\n" in _view(capsys, "show", bead.id)
        labelled = tier == "legend" and bead is epic
        assert ("(legend plan)" in read) is labelled


def test_only_a_legend_says_that_it_has_no_research(
    archive: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epics = {
        f"bd-{n}": Issue(
            f"bd-{n}",
            "Epic",
            issue_type=IssueType.PLAN,
            tier=BeadTier.EPIC,
            design=f"plan:202612/{tier}.md",
        )
        for n, tier in enumerate(("legend", "epic", "gone"))
    }
    install_view(monkeypatch, epics)
    _archive(
        archive,
        {f"plan:202612/{tier}.md": f"tier: {tier}" for tier in ("legend", "epic")},
    )
    assert _section(_view(capsys, "read", "bd-0")) == "\n  (none recorded)"
    assert "research" not in _wire(capsys, "bd-0")
    for bead in ("bd-1", "bd-2"):
        assert "RESEARCH" not in _view(capsys, "read", bead)


def test_narrow_wrap_and_style_keep_the_same_text(
    sidecars: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task = _task(_direct(_STUDY, "Sets the takeover rules and both refusals"))
    install_view(monkeypatch, {task.id: task})
    flags = (task.id, "--wrap", "28", "--color", "always")
    plain = _view(capsys, "read", *flags, "--style", "plain")
    assert strip_sgr(_view(capsys, "read", *flags, "--style", "rich")) == plain
    assert _section(plain) == (
        " (1)\n  ∴ The study\n    Sets the takeover rules\n    and both refusals\n"
        f'    → sase artifact read {_STUDY} "<why>"'
    )


def test_another_projects_bead_reads_with_its_project_name(
    archive: Path,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.bead.project import BeadProject
    from sase.sdd.artifact_link_beads import add_bead_endpoint_link

    install_view(monkeypatch, {})
    other = project_dir / "other"
    other.mkdir()
    with BeadProject.init(other) as project:
        bead = project.create("Foreign", IssueType.TASK, task_type="bug", size="small")
        add_bead_endpoint_link(
            project.beads_dir,
            issue_id=bead.id,
            target_ref=_STUDY,
            relation="derives-from",
            description="Sets the rules",
            origin="manual",
            direction="out",
        )
    snapshot = bead_store_snapshot(
        "gh_acme__other", other, bead.id, project_label="other"
    )
    monkeypatch.setattr(
        "sase.bead.cross_project.enabled_project_store_snapshots", lambda: (snapshot,)
    )
    read = _view(capsys, "read", bead.id)
    assert f'→ sase artifact read -p other {_STUDY} "<why>"' in _section(read)
    assert "gh_acme__other" not in _section(read)


def test_title_comes_from_the_hidden_clone_without_fetching(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    monkeypatch.chdir(_project(tmp_path, "atlas", _ATLAS))
    ref = "research:202608/report.md"
    task = _task(_direct(ref, "Sets the rules"))
    install_view(monkeypatch, {task.id: task})

    def fetch(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a bead read fetched a report")

    with monkeypatch.context() as patch:
        patch.setattr(
            "sase.artifact_cli.project_query.ensure_hidden_sidecar_clone_root", fetch
        )
        hidden = Path(hidden_sidecar_clone_dir(_ATLAS, "research"))
        assert f"∴ {ref}\n    Sets the rules" in _view(capsys, "read", task.id)
        assert not hidden.exists()

    assert handle_read(_args()) == 0
    capsys.readouterr()
    shutil.rmtree(tmp_path / "atlas.git")
    assert "∴ atlas\n    Sets the rules" in _view(capsys, "read", task.id)


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("# Plain #\n", "Plain"),
        ("---\n# comment\n---\nIntro\n## Second level\n# Later\n", "Second level"),
        ("```sh\n# not this\n```\n\n# After `code`\n", "After `code`"),
        ("# Red\x1b[31m\n", "Red[31m"),
        ("#hashtag\n\nNo heading\n", None),
        ("", None),
    ],
)
def test_first_heading(tmp_path: Path, text: str, title: str | None) -> None:
    path = tmp_path / "report.md"
    path.write_text(text, encoding="utf-8")
    assert _first_heading(path) == title
