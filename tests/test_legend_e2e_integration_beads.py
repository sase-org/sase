"""Legend archive/launch, bead reads, and clan summary (sase-208.8)."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest
from rich.text import Text

from sase.bead.model import BeadTier, Issue, IssueType, PhaseSize, Resolution, Status
from sase.bead.project import BeadProject
from tests.plan_validation_helpers import (
    SASE_1YX_LEGEND_PLAN,
    SASE_1YX_LEGEND_RESEARCH,
)


def test_archive_launch_research_lineage_and_bead_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sase.artifact_links.derive import DerivableDocument, derive_plan_research
    from sase.bead import cli as bead_cli
    from sase.bead.cli_work_from_plan import work_from_plan_file
    from sase.sdd.frontmatter import parse_frontmatter
    from tests.test_bead.cli_work_from_plan_helpers import write_plan_update
    from tests.test_bead.resolution_test_helpers import isolate_bead_store_resolution

    monkeypatch.setattr(
        "sase.file_references.format_with_prettier",
        lambda content: content,
    )
    with BeadProject.init(tmp_path):
        pass
    isolate_bead_store_resolution(monkeypatch, tmp_path)
    source = tmp_path / "incoming" / "sase_1yx.md"
    source.parent.mkdir()
    source.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan._commit_plan_file",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan._write_and_commit_plan_file",
        write_plan_update,
    )
    launches: list[str] = []
    monkeypatch.setattr(
        "sase.bead.cli_work_handler.launch_epic_bead_work",
        lambda _project, epic_id, **_kwargs: not launches.append(epic_id),
    )

    result = work_from_plan_file(
        str(source),
        dry_run=False,
        yes=True,
        no_push=False,
        render=False,
    )
    frontmatter, _body, _had = parse_frontmatter(
        result.archived_plan_path.read_text(encoding="utf-8")
    )
    assert frontmatter["tier"] == "legend"
    assert result.epic_id is not None
    assert launches == [result.epic_id]
    with BeadProject(tmp_path) as project:
        epic = project.show(result.epic_id)
        assert epic.tier is BeadTier.EPIC
        phases = project.get_epic_children(epic.id)
        assert len(phases) == 11
        assert sum(1 for phase in phases if phase.size is PhaseSize.XLARGE) == 4
        rails = next(phase for phase in phases if phase.title == "Shared rails")
        assert rails.size is PhaseSize.LARGE
        child_phase = phases[0]

    def canonicalize(value: str) -> str:
        if value.startswith("research:"):
            return value
        raise ValueError("not a canonical artifact ref")

    monkeypatch.setattr(
        "sase.sdd.artifact_link_store.canonicalize_artifact_link_ref",
        canonicalize,
    )
    candidates = derive_plan_research(
        DerivableDocument(ref="plan:202612/sase_1yx.md", path=result.archived_plan_path)
    )
    assert [(item.relation, item.target_ref) for item in candidates] == [
        ("derives-from", SASE_1YX_LEGEND_RESEARCH)
    ]

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sase.bead.workspace.resolve_primary_workspace", lambda: None)
    monkeypatch.setattr(
        "sase.bead._cli_query_show.plan_reference_roots",
        lambda: (result.archived_plan_path.parent.parent,),
    )
    monkeypatch.setattr(
        "sase.bead._cli_query_show.design_paths_are_relative",
        lambda: False,
    )
    bead_cli.handle_bead_show(argparse.Namespace(id=epic.id, format="full"))
    epic_out = capsys.readouterr().out
    bead_cli.handle_bead_show(argparse.Namespace(id=child_phase.id, format="full"))
    phase_out = capsys.readouterr().out
    assert "Tier: epic (legend plan)" in epic_out
    assert f"RESEARCH\n  {SASE_1YX_LEGEND_RESEARCH}" in epic_out
    assert "EPIC PLAN" in phase_out
    assert f"RESEARCH\n  {SASE_1YX_LEGEND_RESEARCH}" in phase_out
    assert phase_out.index("EPIC PLAN") < phase_out.index("RESEARCH")


def test_canceled_child_epic_leaves_parent_phase_open(tmp_path: Path) -> None:
    with BeadProject.init(tmp_path) as project:
        epic = project.create(
            "Legend program",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            creation_reason="1yx legend parent",
        )
        canceled_phase = project.create(
            "Core epic A",
            IssueType.PHASE,
            parent_id=epic.id,
            size=PhaseSize.XLARGE,
            creation_reason="Commissioned xlarge phase",
        )
        canceled_child = project.create(
            "Child epic canceled",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            parent_id=canceled_phase.id,
            creation_reason="Canceled child epic",
        )
        done_phase = project.create(
            "Core epic B",
            IssueType.PHASE,
            parent_id=epic.id,
            size=PhaseSize.XLARGE,
            creation_reason="Commissioned xlarge phase",
        )
        done_child = project.create(
            "Child epic done",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            parent_id=done_phase.id,
            creation_reason="Done child epic",
        )
        project.close([canceled_child.id], reason="Stopped.", resolution="canceled")
        project.close([done_child.id])

        canceled_parent = project.show(canceled_phase.id)
        done_parent = project.show(done_phase.id)
        assert canceled_parent.status is Status.OPEN
        assert canceled_parent.resolution is None
        assert done_parent.status is Status.CLOSED
        assert done_parent.resolution is Resolution.DONE


def test_clan_summary_1yx_progress_excludes_incidental_child_epic() -> None:
    from sase.scripts.sase_clan_summary_epic import _render_epic_summary

    epic = Issue(
        id="sase-1yx",
        title="sase-1yx platform program",
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
        description="Coordinate the commissioned work.",
        design="plans:202612/sase_1yx.md",
    )
    promised = tuple(
        Issue(
            id=f"{epic.id}.xl{index}",
            title=f"Commissioned epic {index}",
            issue_type=IssueType.PHASE,
            parent_id=epic.id,
            size=PhaseSize.XLARGE,
            status=Status.CLOSED if index < 3 else Status.OPEN,
            resolution=Resolution.DONE if index < 3 else None,
        )
        for index in range(1, 5)
    )
    support = tuple(
        Issue(
            id=f"{epic.id}.support{index}",
            title="Shared rails" if index == 1 else f"Supporting phase {index}",
            issue_type=IssueType.PHASE,
            parent_id=epic.id,
            size=PhaseSize.LARGE if index == 1 else PhaseSize.SMALL,
            status=Status.CLOSED if index < 3 else Status.OPEN,
            resolution=Resolution.DONE if index < 3 else None,
        )
        for index in range(1, 8)
    )
    incidental = Issue(
        id="sase-1yx.support1.child",
        title="Incidental rails epic",
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
        parent_id=support[0].id,
    )
    rendered = Text.from_markup(
        _render_epic_summary(
            epic,
            (*promised, *support),
            authored_tier="legend",
            research=(SASE_1YX_LEGEND_RESEARCH,),
            phase_child_epics=((support[0].id, (incidental,)),),
        )
    ).plain
    lines = rendered.splitlines()
    assert lines[0] == "✵ LEGEND · sase-1yx"
    assert f"Research: {SASE_1YX_LEGEND_RESEARCH}" in lines
    assert "2/4 epics landed · 2/7 support done" in lines
    child_index = next(
        index for index, line in enumerate(lines) if incidental.id in line
    )
    assert lines[child_index].startswith("  └ ")
    assert "CHILD EPICS · 1" not in lines


def test_legend_decisions_load_in_bead_read_and_handoff(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from sase.bead.cli_detail_decisions import decisions_wire_for_detail
    from sase.sdd.plan_decision_handoff import (
        _epic_context_from_meta,
        _stamped_epic_from_design,
    )

    plan_file = tmp_path / "legend_with_decisions.md"
    content = (
        SASE_1YX_LEGEND_PLAN.replace(
            "phases:\n",
            "decided_by: reviewer\n"
            "decided_via: tui\n"
            "decisions:\n"
            "  rollout:\n"
            "    ask: Enable staged pilot?\n"
            "    default: true\n"
            "    answer: true\n"
            "phases:\n",
            1,
        )
        + "\n> [!decision] rollout Run staged pilot.\n"
    )
    plan_file.write_text(content, encoding="utf-8")

    detail = SimpleNamespace(
        issue=Issue(
            id="sase-leg",
            title="Legend",
            issue_type=IssueType.PLAN,
            tier=BeadTier.EPIC,
        ),
        plan=SimpleNamespace(path=str(plan_file)),
    )
    wire = decisions_wire_for_detail(detail)
    assert wire is not None
    assert wire["tier"] == "legend"
    assert wire["decided_by"] == "reviewer"

    from_design = _stamped_epic_from_design(str(plan_file), roots=(tmp_path,))
    assert from_design is not None
    assert from_design.decided_by == "reviewer"

    from_meta = _epic_context_from_meta({"epic_plan_snapshot": str(plan_file)})
    assert from_meta is not None
    assert from_meta.decided_by == "reviewer"
