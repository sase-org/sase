"""End-to-end integration tests for ``tier: legend`` (sase-208.8).

A sase-1yx-shaped fixture (4 ``xlarge`` child-epic phases, 1 ``large`` Rails
support phase, 6 remaining prep/pilot/go-live support phases, 6 waves)
exercises proposal, gate review, archive/launch, clan summary, and CLI
across the landed Wave 3 slices.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from rich.text import Text
from textual.app import App, ComposeResult
from textual.widgets import Button, Label, Static

from sase.bead.model import BeadTier, Issue, IssueType, PhaseSize, Resolution, Status
from sase.bead.project import BeadProject
from sase.sdd.plan_summary import plan_counts_summary
from sase.sdd.plan_validate import PlanValidationResult, validate_plan
from sase.sdd.plan_waves import plan_phase_waves
from tests.plan_validation_helpers import (
    SASE_1YX_LEGEND_PLAN,
    SASE_1YX_LEGEND_RESEARCH,
)


def _error_codes(result: PlanValidationResult) -> list[str]:
    return [diagnostic.code for diagnostic in result.diagnostics if diagnostic.is_error]


def _legend_with_research(locator: str) -> str:
    return SASE_1YX_LEGEND_PLAN.replace(
        f"research: {SASE_1YX_LEGEND_RESEARCH}",
        f"research: {locator}",
    )


def _git_repo(root: Path) -> Path:
    import subprocess

    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
    return root


class _ModalHostApp(App[Any]):
    def __init__(self, modal: Any, on_result: list[Any] | None = None) -> None:
        super().__init__()
        self._modal = modal
        self._results = on_result if on_result is not None else []

    def compose(self) -> ComposeResult:
        yield Label("host")

    def on_mount(self) -> None:
        self.push_screen(self._modal, callback=self._results.append)


def _render_plain(renderable: object, *, width: int = 120) -> str:
    console = Console(file=__import__("io").StringIO(), width=width, record=True)
    console.print(renderable)
    return console.export_text()


def test_1yx_fixture_validates_in_authoring_and_archived_modes(tmp_path: Path) -> None:
    from sase.scripts.validate_committed_plans import _sweep_committed_plans

    authoring = validate_plan(SASE_1YX_LEGEND_PLAN, "legend")
    archived = validate_plan(SASE_1YX_LEGEND_PLAN, "legend", mode="archived")
    launch = validate_plan(SASE_1YX_LEGEND_PLAN, "legend", mode="launch")

    assert authoring.ok and archived.ok and launch.ok
    assert authoring.plan is not None
    assert authoring.plan.tier == "legend"
    assert tuple(authoring.plan.research) == (SASE_1YX_LEGEND_RESEARCH,)
    counts = plan_counts_summary(authoring, tier="legend")
    assert counts is not None
    assert counts.epic_phase_count == 4
    assert counts.support_phase_count == 7
    assert counts.wave_count == 6
    waves = plan_phase_waves(authoring.plan.phases)
    assert waves is not None
    assert len(waves) == 6
    assert waves[0] == ("prep",)
    assert "rails" in waves[2]
    assert {"core-a", "core-b"} <= set(waves[2])
    assert {"core-c", "core-d"} <= set(waves[3])

    plan_dir = tmp_path / "202612"
    plan_dir.mkdir()
    (plan_dir / "sase_1yx.md").write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    sweep = _sweep_committed_plans(tmp_path)
    assert sweep.ok is True
    assert sweep.strict_files == 1


def test_propose_guardrails_reject_invalid_legend_and_park_human_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.escalation_stage import stage_plan_handoff
    from sase.main import _plan_propose_nesting as nesting
    from sase.main._plan_propose_validation import validate_plan_text
    from sase.plan_gate import plan_auto_covers_tier, recorded_auto_covers_plan
    from sase.sdd import plan_research_host as host
    from tests._escalation_helpers import write_stage_meta
    from tests._plan_escalation_helpers import ESCALATE_DECISION, patch_plan_stage_core
    from tests.plan_command_handler_helpers import clear_bead_work_association_env

    too_few = SASE_1YX_LEGEND_PLAN.replace("    size: xlarge\n", "    size: large\n")
    missing = SASE_1YX_LEGEND_PLAN.replace(
        f"research: {SASE_1YX_LEGEND_RESEARCH}\n",
        "",
    )
    url = _legend_with_research("https://example.com/report")
    assert "legend-too-few-xlarge-phases" in _error_codes(
        validate_plan(too_few, "legend")
    )
    assert "required-missing" in _error_codes(validate_plan(missing, "legend"))
    assert "research-url-not-allowed" in _error_codes(validate_plan(url, "legend"))

    research_dir = tmp_path / "docs" / "research"
    research_dir.mkdir(parents=True)
    research_file = research_dir / "sase_1yx.md"
    research_file.write_text("pre-existing research\n", encoding="utf-8")
    _git_repo(tmp_path)
    monkeypatch.setattr(host, "_workspace_root", lambda: tmp_path)
    path_plan = _legend_with_research("docs/research/sase_1yx.md")
    (tmp_path / "legend.md").write_text(path_plan, encoding="utf-8")
    research_file.write_text("modified in this turn\n", encoding="utf-8")
    dirty = validate_plan_text(path_plan, "legend", "")
    assert "legend-research-self-created" in _error_codes(dirty)

    monkeypatch.setattr(nesting, "_bead_issue_type", lambda _b, _c: "phase")
    nested = nesting.nested_legend_proposal_error(
        target_tier="legend", active_bead="sase-1yx.3", parent_bead=None
    )
    assert nested is not None and "phase bead" in nested

    legend_path = tmp_path / "legend.md"
    assert plan_auto_covers_tier("legend", None) is False
    assert plan_auto_covers_tier("legend", "epic") is False
    assert recorded_auto_covers_plan("epic", None, legend_path) is False
    assert recorded_auto_covers_plan("legend", "legend", legend_path) is False

    clear_bead_work_association_env(monkeypatch)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    events = patch_plan_stage_core(monkeypatch, decision=dict(ESCALATE_DECISION))
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="legend_plan",
        draft_path=str(legend_path),
        tier="legend",
        bead_association={},
    )
    assert decision.record is not None
    assert events[0]["trigger"] == "legend_plan"
    assert decision.record["payload"]["reason"] == "legend plan floor escalation"


def test_legend_gate_spec_parks_human_review_with_1yx_counts(tmp_path: Path) -> None:
    from sase.notification_gates.kind_validation.plan import validate_plan_spec
    from sase.notification_gates.adapter_registry import adapter_for_kind
    from sase.notification_gates.model_request import GateSpec
    from sase.plan_gate import PLAN_APPROVE_OPTION_ID, build_plan_approval_gate_spec
    from sase.sdd.plan_summary import decode_plan_counts

    plan_file = tmp_path / "sase_1yx.md"
    plan_file.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    spec = build_plan_approval_gate_spec(
        plan_file, "legend-1yx", auto_enabled=True, auto_argument=""
    )
    assert spec["kind"] == "epic_plan"
    assert spec["payload"]["authored_tier"] == "legend"
    assert spec["groups"] == []
    action_data = spec["presentation"]["action_data"]
    assert action_data["plan_tier"] == "legend"
    counts = decode_plan_counts(action_data)
    assert counts is not None
    assert counts.epic_phase_count == 4
    assert counts.support_phase_count == 7
    assert counts.wave_count == 6
    assert counts.primary_research == SASE_1YX_LEGEND_RESEARCH
    approve = next(
        option for option in spec["options"] if option["id"] == PLAN_APPROVE_OPTION_ID
    )
    assert approve["label"] == "Legend"
    assert approve["icon"] == "✵"
    validate_plan_spec(GateSpec.from_mapping(spec), adapter_for_kind("epic_plan"))


async def test_legend_modal_renders_1yx_review_subheader_and_research_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.ace.tui.modals.plan_approval_legend import (
        build_legend_review_summary,
        format_legend_subheader_text,
    )
    from sase.ace.tui.modals.plan_approval_modal import PlanApprovalModal
    from sase.ace.tui.modals.plan_approval_results import PlanApprovalResult

    monkeypatch.setattr(
        "sase.ace.tui.modals.plan_approval_legend._epic_phase_child_policy",
        lambda: ("auto", "standard"),
    )
    plan_file = tmp_path / "sase_1yx.md"
    plan_file.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    summary = build_legend_review_summary(
        plan_content=SASE_1YX_LEGEND_PLAN, include_autonomy=True
    )
    subheader = format_legend_subheader_text(summary).plain
    assert f"∴ Research: {SASE_1YX_LEGEND_RESEARCH}" in subheader
    assert "4 epics (XL) · 7 support phases · 6 waves" in subheader
    assert "Child epics: auto (standard)" in subheader

    modal = PlanApprovalModal(
        str(plan_file),
        default_choice="legend",
        plan_content=SASE_1YX_LEGEND_PLAN,
    )
    results: list[Any] = []
    async with _ModalHostApp(modal, results).run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        title = str(modal.query_one("#plan-approval-title", Static).render())
        assert "✵ Legend Review" in title
        verdict = _render_plain(
            modal.query_one("#plan-verdict-summary", Static).render(), width=200
        )
        assert "→ Launch legend · 4 epics (XL) + 7 support phases" in verdict
        assert str(modal.query_one("#gate-singleton-0", Button).label) == "1 ✵ Legend"
        footer = _render_plain(
            modal.query_one("#plan-approval-footer", Static).render(), width=200
        )
        assert "Enter=✵ Legend" in footer
        assert "R=Research" in footer
        await pilot.press("enter")
        await pilot.pause()
    assert len(results) == 1
    assert isinstance(results[0], PlanApprovalResult)
    assert results[0].action == "legend"


def test_legend_edit_cannot_drop_research_or_xlarge_phases(
    gate_home: Path,
) -> None:
    from sase.notification_gates.adapter_plan import validate_plan_edited_resource
    from sase.notification_gates.service import create_gate
    from sase.plan_approval_actions import PlanApprovalValidationError
    from sase.plan_gate import PLAN_RESOURCE_PATH, build_plan_approval_gate_spec
    from tests._plan_gate_fixtures import write_plan

    plan = write_plan(gate_home, "sase_1yx.md", SASE_1YX_LEGEND_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "legend-edit"))
    reviewed = gate.bundle_path / PLAN_RESOURCE_PATH

    reviewed.write_text(
        SASE_1YX_LEGEND_PLAN.replace(f"research: {SASE_1YX_LEGEND_RESEARCH}\n", ""),
        encoding="utf-8",
    )
    with pytest.raises(PlanApprovalValidationError) as missing:
        validate_plan_edited_resource(kind="epic_plan", path=reviewed)
    assert any(
        diagnostic.code == "required-missing"
        for diagnostic in missing.value.validation.diagnostics
        if diagnostic.is_error
    )

    too_few = SASE_1YX_LEGEND_PLAN.replace("    size: xlarge\n", "    size: large\n")
    reviewed.write_text(too_few, encoding="utf-8")
    with pytest.raises(PlanApprovalValidationError) as few:
        validate_plan_edited_resource(kind="epic_plan", path=reviewed)
    assert any(
        diagnostic.code == "legend-too-few-xlarge-phases"
        for diagnostic in few.value.validation.diagnostics
        if diagnostic.is_error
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


def test_cli_list_show_search_and_stats_count_legend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import os
    import subprocess

    from sase.core.project_stats_facade import query_project_stats
    from sase.main.plan_inventory import build_plan_inventory, plan_inventory_to_json
    from sase.main.plan_list_handler import handle_plan_list_command
    from sase.main.plan_search_handler import handle_plan_search_command
    from sase.main.plan_show_handler import handle_plan_show_command
    from sase.plan_search import facade
    from sase.project_display_names import ProjectDisplaySnapshot
    from sase.stats.project import ProjectStatsQuery
    from sase.stats.project.view import build_project_stats_view
    from sase.stats.ranges import StatsRange
    from tests._plan_inventory_helpers import archived_plan, set_plan_tier
    from tests.main.parser_cli_helpers import parse_sase_args

    legend = archived_plan("sase_1yx.md", minutes_ago=2)
    legend.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    tale = archived_plan("single_tale.md", minutes_ago=3)
    set_plan_tier(tale, "tale")

    payload = plan_inventory_to_json(build_plan_inventory(tiers=("legend",)))
    assert payload["summary"]["tier_filter"] == ["legend"]
    assert payload["summary"]["by_tier"]["legend"] >= 1
    handle_plan_list_command(
        parse_sase_args(["plan", "list", "--tier", "legend", "--json"])
    )
    listed = json.loads(capsys.readouterr().out)
    assert listed["summary"]["tier_filter"] == ["legend"]

    show_path = tmp_path / "sase_1yx.md"
    show_path.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    exit_code = handle_plan_show_command(
        parse_sase_args(["plan", "show", str(show_path), "--color", "never"])
    )
    shown = capsys.readouterr().out
    assert exit_code == 0
    assert "legend" in shown.lower()
    assert SASE_1YX_LEGEND_RESEARCH in shown
    assert "4 epics" in shown
    assert "7 support" in shown

    repo = tmp_path / "repo"
    local = tmp_path / "local"
    repo.mkdir()
    (repo / "sdd" / "plans" / "202612").mkdir(parents=True)
    (repo / "sdd" / "plans" / "202612" / "sase_1yx.md").write_text(
        SASE_1YX_LEGEND_PLAN, encoding="utf-8"
    )
    (repo / "sdd" / "plans" / "202612" / "single_epic.md").write_text(
        "---\ntier: epic\ntitle: One epic\ngoal: G\nphases:\n"
        "  - id: a\n    title: A\n    depends_on: []\n    size: small\n---\n# Epic\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    bare = tmp_path / "repo.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", str(bare)],
        cwd=repo,
        check=True,
    )
    matches = facade.search(
        source=facade.SOURCE_REPO,
        kinds=["legend"],
        repo_root=repo / "sdd",
        local_dir=local,
    )
    assert [match.plan.name for match in matches] == ["sase_1yx"]
    monkeypatch.chdir(repo)
    monkeypatch.setenv("SASE_HOME", str(local))
    handle_plan_search_command(
        parse_sase_args(
            [
                "plan",
                "search",
                "--kind",
                "legend",
                "--source",
                "repo",
                "--format",
                "json",
                "--color",
                "never",
            ]
        )
    )
    searched = json.loads(capsys.readouterr().out)
    names = [result["plan"]["name"] for result in searched["results"]]
    assert names == ["sase_1yx"]

    stats_repo = tmp_path / "stats-repo"
    stats_repo.mkdir()
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(stats_repo), *args],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    (stats_repo / "sase_1yx.md").write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "feat: add a legend\n\nSASE_AGENT=test\nSASE_MODEL=openai/gpt")
    request = {
        "schema_version": 1,
        "start_ts": 0,
        "end_ts": 4_000_000_000,
        "now_ts": 4_000_000_000,
        "timezone": "UTC",
        "facets": ["output"],
        "cache_dir": str(tmp_path / "cache"),
        "projects": [
            {
                "key": "alpha",
                "label": "Alpha Project",
                "state": "enabled",
                "code_repos": [
                    {
                        "id": "primary",
                        "name": "alpha",
                        "kind": "primary",
                        "path": str(stats_repo),
                        "ref_candidates": ["HEAD"],
                    }
                ],
                "plan_store": {
                    "storage": "sidecar_repos",
                    "repo_path": str(stats_repo),
                    "plans_dir": ".",
                },
            }
        ],
    }
    cold = query_project_stats(request)
    view = build_project_stats_view(
        cold,
        ProjectStatsQuery(range=StatsRange(0, 4_000_000_000, "all", "All")),
        machine="test",
        generated_at="fixed",
        timezone="UTC",
        facets={"output"},
        display_snapshot=ProjectDisplaySnapshot(),
    )
    output = view.projects[0].output
    assert output is not None
    assert output.plans_legend == 1
    assert output.plans_committed == 1


def test_legend_escalation_adopt_and_cli_escalate_preserve_tier(
    tmp_path: Path,
) -> None:
    from sase.agent.escalation_adopt import _plan_draft_from_escalation_payload
    from sase.agents.cli_escalate import _plan_draft_payload

    plan_path = tmp_path / "legend_draft.md"
    plan_path.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()

    draft_payload = _plan_draft_payload(str(plan_path), str(artifacts_dir))
    assert draft_payload["tier"] == "legend"

    adopted = _plan_draft_from_escalation_payload(
        {
            "escalation": {
                "payload": {
                    "plan_draft": {
                        "draft_path": str(plan_path),
                        "tier": "legend",
                        "bead_association": {"agent_bead": "sase-99"},
                    }
                }
            }
        }
    )
    assert adopted is not None
    assert adopted["tier"] == "legend"
    assert adopted["draft_path"] == str(plan_path)


def test_legend_associations_artifact_ref_and_completions(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from sase.artifact_ref_entries import reference_for_entry_target
    from sase.artifact_ref_models import ArtifactRefContext
    from sase.association_agents import AgentAssociationRef
    from sase.completion.candidates.catalog_plans import _describe_row
    from sase.sdd.associations._normalization import PlanReferenceNormalizer
    from sase.sdd.associations._plans import roll_up_epics, scan_plan_tree
    from sase.sdd.store import SddStore

    plans_dir = tmp_path / "plans" / "202612"
    plans_dir.mkdir(parents=True)
    legend_file = plans_dir / "legend_prog.md"
    child_file = plans_dir / "child_epic.md"
    legend_file.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    child_file.write_text(
        "---\ntier: epic\ntitle: Child\ngoal: Deliver child\n"
        "phases:\n  - id: a\n    title: A\n    depends_on: []\n    size: small\n---\n"
        "- **PARENT:** [202612/legend_prog.md](legend_prog.md)\n\n# Plan\n",
        encoding="utf-8",
    )

    store = SddStore(storage="local", sdd_dir=tmp_path, repo_root=tmp_path)
    normalizer = PlanReferenceNormalizer(store, tmp_path)
    nodes = scan_plan_tree(normalizer)
    assert "plan:202612/legend_prog.md" in nodes
    assert nodes["plan:202612/legend_prog.md"].tier == "legend"
    assert nodes["plan:202612/child_epic.md"].parent == "plan:202612/legend_prog.md"

    agents: dict[str, dict[str, AgentAssociationRef]] = {
        "plan:202612/child_epic.md": {"worker": AgentAssociationRef(label="worker")}
    }
    commits: dict[str, dict[str, Any]] = {}
    roll_up_epics(agents, commits, nodes)
    assert "worker" in agents["plan:202612/legend_prog.md"]

    archive_row = SimpleNamespace(
        kind="archive",
        archive=SimpleNamespace(
            plan=SimpleNamespace(kind="legend", relpath="202612/legend_prog.md")
        ),
        match=None,
        archive_role=None,
        role=None,
    )
    assert (
        reference_for_entry_target(
            "plans",
            ("plan", "alpha", "archive", "202612/legend_prog.md"),
            context=ArtifactRefContext(
                document_roots=(),
                chats_root=tmp_path,
                artifact_index_path=tmp_path / "index.db",
                repositories=(),
                projects=(),
            ),
            row=archive_row,
        )
        == "plan:202612/legend_prog.md"
    )

    described = _describe_row(
        {
            "action": "EpicApproval",
            "action_data": {"plan_tier": "legend", "agent_name": "planner"},
            "timestamp": "",
        },
        str(legend_file),
    )
    assert described.startswith("legend · ")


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


def test_legend_display_model_row_task_parent_and_status_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from sase.ace.tui.models._agent_associated_plan_summary import _effective_tier
    from sase.ace.tui.models._loaders._meta_enrichment_status import (
        plan_enrichment_status,
    )
    from sase.core.agent_scan_wire import AgentMetaWire
    from sase.integrations._agent_list_entry_status import _plan_status
    from sase.main._plan_propose_archive import archive_plan_draft
    from sase.sdd._plan_display_loading import load_plan_display
    from sase.sdd._plan_display_rendering import PLAN_MODEL_ROW_LABEL, plan_field_rows

    plan_text = SASE_1YX_LEGEND_PLAN.replace(
        "research: ",
        'model: "@xlarge"\nresearch: ',
        1,
    )
    plan_file = tmp_path / "legend_model.md"
    plan_file.write_text(plan_text, encoding="utf-8")

    display = load_plan_display(plan_file)
    labels = {label: value.plain for label, value in plan_field_rows(display)}
    assert labels.get(PLAN_MODEL_ROW_LABEL) == "@xlarge"

    assert (
        _effective_tier(
            SimpleNamespace(plan_action="epic", plan_committed=True),  # type: ignore[arg-type]
            "legend",
        )
        == "legend"
    )
    assert (
        plan_enrichment_status(
            plan_approved=True,
            plan_action="epic",
            plan_submitted=True,
            auto_approved=False,
            plan_tier="legend",
        )
        == "LEGEND APPROVED"
    )
    assert (
        plan_enrichment_status(
            plan_approved=False,
            plan_action="epic_failed",
            plan_submitted=True,
            auto_approved=False,
            plan_tier="legend",
        )
        == "LEGEND FAILED"
    )
    assert (
        _plan_status(
            AgentMetaWire(
                plan_approved=True,
                plan_action="epic",
                plan_path=str(plan_file),
            )
        )
        == "LEGEND APPROVED"
    )
    assert (
        _plan_status(
            AgentMetaWire(
                plan_approved=False,
                plan_action="epic_failed",
                plan_path=str(plan_file),
            )
        )
        == "LEGEND FAILED"
    )

    draft = tmp_path / "sase_plan_task_legend.md"
    draft.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    archived_target = tmp_path / "archived" / "sase_plan_task_legend.md"
    archived_target.parent.mkdir()
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda text: text)
    monkeypatch.setattr("sase.bead.attribution.acting_agent_name", lambda: "planner")
    monkeypatch.setattr(
        "sase.agent.identity.resolve_turn_model_label", lambda _d: "claude/opus"
    )
    monkeypatch.setattr(
        "sase.sdd.plan_project.plan_project_for_artifacts_dir", lambda _d: "sase"
    )
    monkeypatch.setattr(
        "sase.workflows.commit.bead_hooks.bead_status_fact",
        lambda _bead, _cwd: "in_progress",
    )
    monkeypatch.setattr(
        "sase.main._plan_propose_archive.formatted_plan_failure",
        lambda *_a, **_kw: None,
    )

    def _move(src: str) -> Path:
        archived_target.write_text(
            Path(src).read_text(encoding="utf-8"), encoding="utf-8"
        )
        return archived_target

    monkeypatch.setattr("sase.llm_provider._plan_utils.move_plan_to_sase", _move)

    validation = validate_plan(SASE_1YX_LEGEND_PLAN, "legend")
    result_path = archive_plan_draft(
        draft_path=draft,
        content_text=SASE_1YX_LEGEND_PLAN,
        restore_text=SASE_1YX_LEGEND_PLAN,
        target_tier="legend",
        artifacts_dir=str(tmp_path),
        authored_validation=validation,
        agent_bead="sase-task-1",
    )
    assert "parent_bead: sase-task-1" in result_path.read_text(encoding="utf-8")
