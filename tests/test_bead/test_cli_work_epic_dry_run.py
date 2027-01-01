"""Dry-run rendering tests for epic ``sase bead work``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.bead.model import IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.main.parser import create_parser

from .cli_work_helpers import (
    FakeLaunchResult,
    bead_wait_lines,
    epic_clan_declaration,
    make_args,
    seed_diamond,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def test_work_dry_run_never_mutates_or_launches(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    launch_calls: list[str] = []

    def fake_launch(
        query: str,
        extra_env: Any = None,
        segment_extra_env: Any = None,
        origin: Any = None,
    ) -> FakeLaunchResult:
        launch_calls.append(query)
        return FakeLaunchResult()

    monkeypatch.setattr("sase.agent.launcher.launch_agent_from_cwd", fake_launch)
    monkeypatch.setattr(
        "sase.bead.sync.commit_epic_graph_checkpoint",
        lambda *args, **kwargs: pytest.fail("dry run must not commit"),
    )

    bead_cli.handle_bead_work(make_args(epic_id, dry_run=True, yes=True))

    assert launch_calls == []
    with BeadProject(project_dir) as proj:
        epic = proj.show(epic_id)
        assert epic.is_ready_to_work is False
        for pid in phase_ids:
            phase = proj.show(pid)
            assert phase.status == Status.OPEN
            assert phase.assignee == ""

    out = capsys.readouterr().out
    assert "Multi-prompt (dry run)" in out
    assert f"land agent ({epic_id}.land)" in out
    assert f"Clan: {epic_id} · Tribe: @epic" in out
    assert f"#bd/work_phase_bead:{phase_ids[0]}" in out
    assert out.count(epic_clan_declaration(epic_id)) == 1
    assert "%family" not in out
    assert "%group:" not in out


def test_work_dry_run_does_not_create_reservations(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)

    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("dry-run must not reserve agent names")

    monkeypatch.setattr("sase.agent.names.reserve_registered_names", fail)
    monkeypatch.setattr("sase.agent.names.mutate_registered_name_reservations", fail)
    monkeypatch.setattr("sase.agent.launcher.launch_agent_from_cwd", fail)
    monkeypatch.setattr(
        "sase.bead.sync.commit_epic_graph_checkpoint",
        lambda *args, **kwargs: pytest.fail("dry run must not commit"),
    )

    bead_cli.handle_bead_work(make_args(epic_id, dry_run=True, yes=True))


def test_work_dry_run_matches_confirmed_launch_before_force_reuse_rewrite(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.agent.launch_validation import rewrite_force_reuse_name_directives
    from sase.agent.names import AgentNameWipeResult

    epic_id, _ = seed_diamond(project_dir)

    bead_cli.handle_bead_work(make_args(epic_id, dry_run=True, yes=True))
    dry_output = capsys.readouterr().out
    dry_query = dry_output.split("--- Multi-prompt (dry run) ---\n", 1)[1].rstrip()

    monkeypatch.setattr(
        "sase.agent.names.wipe_agent_name_for_reuse",
        lambda name: AgentNameWipeResult(target_name=name, found=False),
    )
    launched_queries: list[str] = []
    monkeypatch.setattr(
        "sase.agent.launcher.launch_agent_from_cwd",
        lambda query, extra_env=None, segment_extra_env=None, origin=None: (
            launched_queries.append(query) or FakeLaunchResult()
        ),
    )

    bead_cli.handle_bead_work(make_args(epic_id, yes=True))

    assert launched_queries == [rewrite_force_reuse_name_directives(dry_query)]
    assert bead_wait_lines(launched_queries[0]) == bead_wait_lines(dry_query)


def test_work_dry_run_renders_run_alone_capacity_on_selected_segments(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)

    bead_cli.handle_bead_work(make_args(epic_id, dry_run=True, yes=True, capacity=1))

    out = capsys.readouterr().out
    dry_query = out.split("--- Multi-prompt (dry run) ---\n", 1)[1].rstrip()
    segments = dry_query.split("\n---\n")
    assert len(segments) == len(phase_ids) + 1
    *phases, land = segments
    assert all(segment.count("%queue(capacity=1)") == 1 for segment in phases)
    assert land.count("%queue(capacity=1)") == 1
    # Each agent still needs its two units, and the summary says so.
    assert out.count("raised to 2 (queue weight 2.0)") == len(segments)


def test_work_dry_run_summarizes_a_multiplier_capacity(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    monkeypatch.setattr(
        "sase.bead.work_queue_capacity.get_max_running_agents", lambda: 32
    )

    def preview(weight: int) -> tuple[str, str]:
        bead_cli.handle_bead_work(
            make_args(epic_id, dry_run=True, yes=True, capacity="0.1x", weight=weight)
        )
        summary, dry_query = capsys.readouterr().out.split(
            "--- Multi-prompt (dry run) ---\n", 1
        )
        return summary, dry_query

    units_line = "  Capacity: 0.1x of this machine's limit (32) = 4 units now\n"

    summary, dry_query = preview(4)
    assert units_line in summary
    assert "raised to" not in summary
    assert dry_query.count("%queue(capacity=0.1x, weight=4)") == len(phase_ids) + 1

    summary, dry_query = preview(5)
    assert summary.index(units_line) < summary.index("  Capacity: requested 0.1x · ")
    assert summary.count("raised to 5 (queue weight 5.0)") == len(phase_ids) + 1
    assert dry_query.count("%queue(capacity=0.1x, weight=5)") == len(phase_ids) + 1


def test_work_dry_run_resolves_fraction_capacity(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    monkeypatch.setattr(
        "sase.bead.work_queue_capacity.get_max_running_agents", lambda: 32
    )
    parser = create_parser()

    def preview(raw: str) -> tuple[str, list[str]]:
        args = parser.parse_args(["bead", "work", epic_id, "-c", raw, "--dry-run"])
        bead_cli.handle_bead_work(args)
        summary, query = capsys.readouterr().out.split(
            "--- Multi-prompt (dry run) ---\n", 1
        )
        line = next(
            line.strip() for line in summary.splitlines() if "Capacity:" in line
        )
        return line, [line for line in query.splitlines() if "%queue(" in line]

    line, directives = preview("20/32")
    assert line == "Capacity: 5/8 of this machine's limit (32) = 20 units now"
    # The workers that start inside the epic get the typed share as well.
    assert directives == [
        "%queue(capacity=5/8)",
        "%queue(capacity=5/8, role=worker)",
    ] * (len(phase_ids) + 1)
    assert preview("3/4") == preview("0.75x")


def test_work_dry_run_renders_model_directives(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with BeadProject(project_dir) as proj:
        epic = proj.create("Models epic", IssueType.PLAN, model="claude/opus")
        p1 = proj.create(
            "P1",
            IssueType.PHASE,
            parent_id=epic.id,
            model="codex/gpt-6.2-sol",
        )
        p2 = proj.create("P2", IssueType.PHASE, parent_id=epic.id)
    epic_id, p1_id, p2_id = epic.id, p1.id, p2.id

    monkeypatch.setattr(
        "sase.agent.launcher.launch_agent_from_cwd",
        lambda query, extra_env=None, segment_extra_env=None, origin=None: (
            FakeLaunchResult()
        ),
    )

    bead_cli.handle_bead_work(make_args(epic_id, dry_run=True, yes=True))

    out = capsys.readouterr().out
    membership = epic_clan_declaration(epic_id)
    assert (
        f"%id(!{p1_id}, bead={p1_id})\n{membership}\n"
        "%model:codex/gpt-6.2-sol\n%auto\n" in out
    )
    # Phase without size metadata defaults to the small size alias.
    p2_suffix = p2_id.removeprefix(f"{epic_id}.")
    assert (
        f"%id(!{p2_suffix}, clan={epic_id}, bead={p2_id})\n"
        "%model:@small\n%auto\n" in out
    )
    # The epic's explicit land model still wins over the scalar lander default.
    assert (
        f"%id(!land, clan={epic_id}, bead={epic_id})\n"
        "%model:claude/opus\n%auto\n" in out
    )
    assert out.count(epic_clan_declaration(epic_id)) == 1
    assert "%family" not in out
    assert "%group:" not in out
    # Three %model directives: explicit phase, phase-worker phase, and land.
    assert out.count("%model:") == 3
    assert out.count("\n%auto\n") == 3
    assert "\n%auto:tale\n" not in out


def test_work_dry_run_relaunches_from_stored_phase_sizes(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with BeadProject(project_dir) as project:
        epic = project.create("Sized epic", IssueType.PLAN)
        small = project.create(
            "Small",
            IssueType.PHASE,
            parent_id=epic.id,
            size=PhaseSize.SMALL,
            model="claude/sonnet",
        )
        medium = project.create(
            "Medium",
            IssueType.PHASE,
            parent_id=epic.id,
            size=PhaseSize.MEDIUM,
            model="@medium",
        )
        large = project.create(
            "Large",
            IssueType.PHASE,
            parent_id=epic.id,
            size=PhaseSize.LARGE,
            model="codex/gpt-6.2-sol",
        )

    bead_cli.handle_bead_work(make_args(epic.id, dry_run=True, yes=True))

    prompt = capsys.readouterr().out.split("--- Multi-prompt (dry run) ---\n", 1)[1]
    segments = prompt.split("\n---\n")
    by_bead = {
        bead.id: next(
            segment
            for segment in segments
            if f"#bd/work_phase_bead:{bead.id}" in segment
        )
        for bead in (small, medium, large)
    }
    assert "%model:claude/sonnet" in by_bead[small.id]
    assert "#plan" not in by_bead[small.id].splitlines()
    assert "%model:@medium" in by_bead[medium.id]
    assert "#plan" not in by_bead[medium.id].splitlines()
    assert "%model:codex/gpt-6.2-sol" in by_bead[large.id]
    assert by_bead[large.id].rstrip().endswith(f"#bd/work_phase_bead:{large.id}\n#plan")


def test_work_dry_run_uses_custom_big_epic_threshold(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sase.bead.config.load_merged_config",
        lambda: {"bead": {"big_epic_phase_threshold": 3}},
    )
    with BeadProject(project_dir) as project:
        epic = project.create("Custom threshold epic", IssueType.PLAN)
        for index in range(3):
            project.create(f"P{index}", IssueType.PHASE, parent_id=epic.id)

    bead_cli.handle_bead_work(make_args(epic.id, dry_run=True, yes=True))

    out = capsys.readouterr().out
    land_segment = out.split("\n---\n")[-1]
    assert f"%id(!land, clan={epic.id}, bead={epic.id})" in land_segment
    assert "%model:@xlarge" in land_segment
