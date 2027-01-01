"""Confirmed launch contract tests for epic ``sase bead work``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.bead.cli_work_handler import (
    BeadWorkError,
    EpicGraphPublicationConflictError,
    launch_epic_bead_work,
)
from sase.bead.model import Status
from sase.bead.project import BeadProject
from sase.macro.models import Macro
from sase.agent.launch_bead import SASE_LAUNCH_BEAD_ID_ENV
from sase.agent.launch_validation import INTERNAL_AGENT_NAME_BYPASS_ENV
from sase.axe.commit_expectation_stamp import SASE_COMMIT_EXPECTATION_ENV
from sase.bead.work import (
    EPIC_CLAN_SUMMARY_SCRIPT,
    SASE_BEAD_ID_ENV,
    SASE_EPIC_BEAD_ID_ENV,
    SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV,
    SASE_EPIC_CLAN_TRIBE_ENV,
    SASE_EPIC_PLAN_REF_ENV,
    SASE_EPIC_PLAN_SNAPSHOT_ENV,
    SASE_PHASE_BEAD_ID_ENV,
)
from sase.macro.directives import extract_prompt_directives

from .conftest import cli_work_macro_catalog
from .cli_work_helpers import (
    FakeLaunchResult,
    bead_wait_lines,
    epic_clan_declaration,
    make_args,
    seed_diamond,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def test_prelaunch_visibility_failure_never_reaches_agent_launcher(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    launcher_reached = False
    barrier_observations: list[bool] = []

    def unexpected_launch(*_args: object, **_kwargs: object) -> object:
        nonlocal launcher_reached
        launcher_reached = True
        raise AssertionError("agent launcher crossed a failed visibility barrier")

    def fail_visibility(project: BeadProject, active_epic_id: str) -> None:
        barrier_observations.append(project.show(active_epic_id).is_ready_to_work)
        raise BeadWorkError(
            "graph publication failed",
            preserve_epic_state=True,
        )

    monkeypatch.setattr(
        "sase.bead.cli_work_handler_publish.launch_bead_work_agents",
        unexpected_launch,
    )

    with BeadProject(project_dir) as project:
        with pytest.raises(BeadWorkError, match="graph publication failed") as excinfo:
            launch_epic_bead_work(
                project,
                epic_id,
                dry_run=False,
                yes=True,
                no_push=False,
                before_agent_launch=fail_visibility,
            )
        assert excinfo.value.agents_spawned is False
        assert project.show(epic_id).is_ready_to_work is True

    assert barrier_observations == [True]
    assert launcher_reached is False


def test_work_launches_and_passes_rendered_multi_prompt(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    plan_ref = "sdd/plans/202607/diamond.md"
    with BeadProject(project_dir) as project:
        project.update(epic_id, design=plan_ref)
    captured: dict[str, Any] = {}
    events: list[str] = []

    def fake_launch(
        query: str,
        extra_env: Any = None,
        segment_extra_env: Any = None,
        origin: Any = None,
    ) -> FakeLaunchResult:
        captured["query"] = query
        captured["extra_env"] = extra_env
        captured["segment_extra_env"] = segment_extra_env
        with BeadProject(project_dir) as project:
            for phase_id in phase_ids:
                phase = project.show(phase_id)
                assert (phase.status, phase.assignee) == (
                    Status.IN_PROGRESS,
                    phase_id,
                )
            epic = project.show(epic_id)
            assert (epic.status, epic.assignee) == (
                Status.IN_PROGRESS,
                f"{epic_id}.land",
            )
        events.append("launch")
        return FakeLaunchResult()

    def fake_commit(
        beads_dir: Path,
        bead_id: str,
    ) -> bool:
        assert (beads_dir, bead_id) == (project_dir / "sdd/beads", epic_id)
        events.append("commit")
        return True

    monkeypatch.setattr("sase.agent.launcher.launch_agent_from_cwd", fake_launch)
    monkeypatch.setattr("sase.bead.sync.commit_epic_graph_checkpoint", fake_commit)
    monkeypatch.setattr("sase.bead.sync.bead_state_is_clean", lambda _path: True)

    bead_cli.handle_bead_work(make_args(epic_id, yes=True))

    # Launcher was called exactly once with a multi-prompt referencing every phase.
    query = captured["query"]
    assert "---" in query
    membership = epic_clan_declaration(epic_id)
    assert query.count(membership) == 1
    assert "%family" not in query
    assert "%group:" not in query
    for index, pid in enumerate(phase_ids):
        assert f"#bd/work_phase_bead:{pid}" in query
        if index == 0:
            assert f"%id({pid}, bead={pid})\n{membership}" in query
        else:
            suffix = pid.removeprefix(f"{epic_id}.")
            assert f"%id({suffix}, clan={epic_id}, bead={pid})" in query
    land_segment = query.split("\n---\n")[-1]
    assert f"%id(land, clan={epic_id}, bead={epic_id})" in land_segment
    assert membership not in land_segment
    assert f"#bd/land_epic:{epic_id}" in query
    assert bead_wait_lines(land_segment) == [
        f"%w(bead={phase_id})" for phase_id in phase_ids
    ]
    assert captured["extra_env"] is None
    assert captured["segment_extra_env"] == tuple(
        [
            {
                SASE_BEAD_ID_ENV: phase_id,
                SASE_LAUNCH_BEAD_ID_ENV: phase_id,
                SASE_EPIC_BEAD_ID_ENV: epic_id,
                SASE_EPIC_CLAN_TRIBE_ENV: "epic",
                SASE_EPIC_PLAN_REF_ENV: plan_ref,
                SASE_PHASE_BEAD_ID_ENV: phase_id,
                INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
                SASE_COMMIT_EXPECTATION_ENV: '{"mode":"required","source":"tag:work_phase_bead"}',
                **(
                    {SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV: EPIC_CLAN_SUMMARY_SCRIPT}
                    if index == 0
                    else {}
                ),
            }
            for index, phase_id in enumerate(phase_ids)
        ]
        + [
            {
                SASE_BEAD_ID_ENV: epic_id,
                SASE_LAUNCH_BEAD_ID_ENV: epic_id,
                SASE_EPIC_BEAD_ID_ENV: epic_id,
                SASE_EPIC_CLAN_TRIBE_ENV: "epic",
                SASE_EPIC_PLAN_REF_ENV: plan_ref,
                INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
            }
        ]
    )
    for segment, env in zip(
        query.split("\n---\n"), captured["segment_extra_env"], strict=True
    ):
        _, directives = extract_prompt_directives(segment)
        assert directives.bead_id == env[SASE_BEAD_ID_ENV]
    assert events == ["commit", "launch"]

    # Launch approval owns readiness and every exact rendered assignment.
    with BeadProject(project_dir) as proj:
        epic = proj.show(epic_id)
        assert epic.is_ready_to_work is True
        assert epic.status == Status.IN_PROGRESS
        assert epic.assignee == f"{epic_id}.land"
        for pid in phase_ids:
            phase = proj.show(pid)
            assert phase.status == Status.IN_PROGRESS
            assert phase.assignee == pid

    out = capsys.readouterr().out
    assert "Launched" in out


def test_work_launch_threads_capacity_into_rendered_multi_prompt(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    captured: dict[str, str] = {}

    def fake_launch(
        query: str,
        extra_env: Any = None,
        segment_extra_env: Any = None,
        origin: Any = None,
    ) -> FakeLaunchResult:
        del extra_env, segment_extra_env
        captured["query"] = query
        return FakeLaunchResult()

    monkeypatch.setattr("sase.agent.launcher.launch_agent_from_cwd", fake_launch)

    bead_cli.handle_bead_work(make_args(epic_id, yes=True, capacity=3))

    segments = captured["query"].split("\n---\n")
    assert len(segments) == len(phase_ids) + 1
    assert all(segment.count("%queue(capacity=3)") == 1 for segment in segments)


@pytest.mark.parametrize(
    ("capacity", "weight", "expected"),
    [
        (1, None, "capacity=1"),
        (None, 0, "weight=0"),
        (1, 4, "capacity=4, weight=4"),
        (1, 0.25, "capacity=1, weight=0.25"),
        ("0.6x", None, "capacity=0.6x"),
        ("0.6x", 4, "capacity=0.6x, weight=4"),
        ("0.6x", 0.25, "capacity=0.6x, weight=0.25"),
    ],
)
def test_work_launch_stamps_every_segment(
    capacity: int | str | None,
    weight: float | None,
    expected: str,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    captured: dict[str, str] = {}

    def fake_launch(
        query: str,
        extra_env: Any = None,
        segment_extra_env: Any = None,
        origin: Any = None,
    ) -> FakeLaunchResult:
        del extra_env, segment_extra_env
        captured["query"] = query
        return FakeLaunchResult()

    monkeypatch.setattr("sase.agent.launcher.launch_agent_from_cwd", fake_launch)

    bead_cli.handle_bead_work(
        make_args(epic_id, yes=True, json_output=True, capacity=capacity, weight=weight)
    )

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    if capacity == "0.6x":
        assert payload["capacity_multiplier"] == 0.6
        assert "capacity" not in payload
    else:
        assert payload.get("capacity") == capacity
        assert "capacity_multiplier" not in payload
    assert payload.get("weight") == weight
    segments = captured["query"].split("\n---\n")
    assert len(segments) == len(phase_ids) + 1
    # The worker line repeats what was typed. Admission raises it to the weight.
    line = expected.replace("capacity=4", "capacity=1")
    for segment in segments:
        assert [row for row in segment.splitlines() if row.startswith("%queue")] == [
            f"%queue({expected})",
            f"%queue({line}, role=worker)",
        ]


def _patch_land_macro(monkeypatch: pytest.MonkeyPatch, content: str) -> None:
    from sase.macro.processor import process_macro_references
    from sase.macro.loader import get_all_macros

    original = get_all_macros
    catalog = cli_work_macro_catalog(land_content=content)

    def patched(project: str | None = None) -> dict[str, Macro]:
        catalog = dict(original(project=project))
        catalog.update(cli_work_macro_catalog(land_content=content))
        return catalog

    def process_with_patched_land(
        prompt: str,
        *args: Any,
        extra_macros: dict[str, Macro] | None = None,
        **kwargs: Any,
    ) -> str:
        extras = dict(catalog)
        if extra_macros:
            extras.update(extra_macros)
        return process_macro_references(
            prompt,
            *args,
            extra_macros=extras,
            **kwargs,
        )

    monkeypatch.setattr("sase.macro.processor.get_all_macros", patched)
    monkeypatch.setattr(
        "sase.bead.work_queue_capacity.process_macro_references",
        process_with_patched_land,
    )


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    ("authored", "override", "message"),
    [
        ("%q:4", {"capacity": 2}, "capacity=4"),
        ("%q:1.5x", {"capacity": 2}, "capacity=1.5x"),
        ("%q(w=0)", {"weight": 0}, "weight=0"),
        ("%q(w=1)", {"weight": 0.25, "capacity": 1}, "weight=1"),
    ],
)
def test_preflight_conflict_raises_before_side_effects(
    authored: str,
    override: dict[str, Any],
    message: str,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    dry_run: bool,
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    _patch_land_macro(monkeypatch, f"{authored}\nLand the epic.")
    invoked: list[str] = []

    def track(name: str) -> Any:
        def _inner(*_args: object, **_kwargs: object) -> Any:
            invoked.append(name)
            raise AssertionError(f"{name} should not run after a pre-flight conflict")

        return _inner

    monkeypatch.setattr(BeadProject, "mark_ready_to_work", track("mark_ready_to_work"))
    monkeypatch.setattr(BeadProject, "preclaim_epic_work", track("preclaim_epic_work"))
    monkeypatch.setattr(
        "sase.bead.cli_work_handler_publish.checkpoint_epic_work_launch",
        track("graph_publication"),
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_handler_publish.launch_bead_work_agents",
        track("launch_bead_work_agents"),
    )

    with BeadProject(project_dir) as project:
        with pytest.raises(BeadWorkError, match=message) as error:
            launch_epic_bead_work(
                project,
                epic_id,
                dry_run=dry_run,
                yes=True,
                no_push=False,
                **override,
            )
        assert f"{epic_id}.land" in str(error.value)
        assert "bd/land_epic" in str(error.value)
        assert project.show(epic_id).is_ready_to_work is False
    assert invoked == []


def test_launch_snapshots_authoritative_plan_and_overwrites_on_relaunch(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    plan_ref = "sdd/plans/202607/diamond.md"
    source = project_dir / plan_ref
    source.parent.mkdir(parents=True)
    source.write_text("approved plan v1", encoding="utf-8")
    with BeadProject(project_dir) as project:
        project.update(epic_id, design=plan_ref)

    state_home = project_dir / "state"
    monkeypatch.setenv("SASE_HOME", str(state_home))
    monkeypatch.setattr(
        "sase.bead.project_name.infer_project_name_from_cwd",
        lambda: "project",
    )
    launched_envs: list[tuple[dict[str, str], ...]] = []

    def fake_launch(
        _query: str,
        extra_env: Any = None,
        segment_extra_env: Any = None,
        origin: Any = None,
    ) -> FakeLaunchResult:
        del extra_env
        launched_envs.append(segment_extra_env)
        return FakeLaunchResult()

    monkeypatch.setattr("sase.agent.launcher.launch_agent_from_cwd", fake_launch)

    bead_cli.handle_bead_work(make_args(epic_id, yes=True))

    snapshot = (
        state_home / "projects/project/artifacts/epic-plans" / f"{epic_id}.md"
    ).resolve()
    assert snapshot.read_text(encoding="utf-8") == "approved plan v1"
    assert all(
        env[SASE_EPIC_PLAN_SNAPSHOT_ENV] == str(snapshot) for env in launched_envs[-1]
    )

    source.write_text("approved plan v2", encoding="utf-8")
    bead_cli.handle_bead_work(make_args(epic_id, yes=True))

    assert snapshot.read_text(encoding="utf-8") == "approved plan v2"
    assert all(
        env[SASE_EPIC_PLAN_SNAPSHOT_ENV] == str(snapshot) for env in launched_envs[-1]
    )


def test_dry_run_does_not_snapshot_epic_plan(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    with BeadProject(project_dir) as project:
        project.update(epic_id, design="sdd/plans/202607/diamond.md")
    monkeypatch.setattr(
        "sase.bead.cli_work_handler_launch.snapshot_epic_plan",
        lambda *args, **kwargs: pytest.fail("dry run attempted to write a snapshot"),
    )

    bead_cli.handle_bead_work(make_args(epic_id, dry_run=True))


def test_snapshot_failure_warns_and_launches_without_snapshot_metadata(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    plan_ref = "sdd/plans/202607/diamond.md"
    source = project_dir / plan_ref
    source.parent.mkdir(parents=True)
    source.write_text("private approved plan contents", encoding="utf-8")
    with BeadProject(project_dir) as project:
        project.update(epic_id, design=plan_ref)
    monkeypatch.setattr(
        "sase.bead.project_name.infer_project_name_from_cwd",
        lambda: "project",
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_handler_launch.atomic_copy_epic_plan",
        lambda *_args: (_ for _ in ()).throw(PermissionError("snapshot denied")),
    )
    launched: dict[str, Any] = {}

    def fake_launch(
        _query: str,
        extra_env: Any = None,
        segment_extra_env: Any = None,
        origin: Any = None,
    ) -> FakeLaunchResult:
        del extra_env
        launched["envs"] = segment_extra_env
        return FakeLaunchResult()

    monkeypatch.setattr("sase.agent.launcher.launch_agent_from_cwd", fake_launch)

    bead_cli.handle_bead_work(make_args(epic_id, yes=True))

    assert all(SASE_EPIC_PLAN_SNAPSHOT_ENV not in env for env in launched["envs"])
    warning = capsys.readouterr().err
    assert "could not snapshot approved plan" in warning
    assert plan_ref in warning
    assert "project" in warning
    assert "PermissionError" in warning
    assert "private approved plan contents" not in warning


@pytest.mark.parametrize(
    ("layout", "plan_ref", "source_relative"),
    [
        (
            "local",
            ".sase/sdd/plans/202607/epic.md",
            "plans/202607/epic.md",
        ),
        (
            "sidecar",
            "sase/repos/plans/202607/epic.md",
            "202607/epic.md",
        ),
    ],
)
def test_snapshot_source_resolution_uses_non_vc_bead_store_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    layout: str,
    plan_ref: str,
    source_relative: str,
) -> None:
    from sase.bead.cli_work_plan_snapshot import epic_plan_source_path

    root = tmp_path / (".sase/sdd" if layout == "local" else "plans-sidecar")
    with BeadProject.init(root, beads_dirname="beads"):
        pass
    source = root / source_relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("approved", encoding="utf-8")
    plan_root = root / "plans" if layout == "local" else root
    monkeypatch.setattr(
        "sase.sdd.plan_refs.resolve_plan_roots",
        lambda *_args: (plan_root,),
    )

    with BeadProject(root, beads_dirname="beads") as project:
        assert epic_plan_source_path(project, plan_ref) == source.resolve()


def test_publication_conflict_error_propagates_typed_without_spawning(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unmergeable graph publication stays typed and spawns nothing."""
    epic_id, _phase_ids = seed_diamond(project_dir)
    launcher_reached = False

    def unexpected_launch(*_args: object, **_kwargs: object) -> object:
        nonlocal launcher_reached
        launcher_reached = True
        raise AssertionError("agent launcher crossed a failed visibility barrier")

    def fail_publication(project: BeadProject, active_epic_id: str) -> None:
        raise EpicGraphPublicationConflictError(
            "epic graph publication conflicted with concurrently published "
            "history and could not be merged: bead-ID collision with "
            "concurrently published history could not be merged: duplicate "
            "issue_created event for sase-1",
            semantic_cause=(
                "bead-ID collision with concurrently published history "
                "could not be merged: duplicate issue_created event for sase-1"
            ),
            log_path=project_dir / "sync.log",
        )

    monkeypatch.setattr(
        "sase.bead.cli_work_handler_publish.launch_bead_work_agents",
        unexpected_launch,
    )

    with BeadProject(project_dir) as project:
        with pytest.raises(
            EpicGraphPublicationConflictError,
            match="could not be merged",
        ) as excinfo:
            launch_epic_bead_work(
                project,
                epic_id,
                dry_run=False,
                yes=True,
                no_push=False,
                before_agent_launch=fail_publication,
            )

    assert excinfo.value.publication_conflict is True
    assert excinfo.value.agents_spawned is False
    assert excinfo.value.semantic_cause is not None
    assert "duplicate issue_created event for sase-1" in excinfo.value.semantic_cause
    assert launcher_reached is False
