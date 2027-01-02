"""``%queue(..., role=...)`` lines from a planner to every agent of its epic."""

from __future__ import annotations

import json
import logging
import shlex
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.bead._cli_work_handler_shared import resume_command
from sase.bead._recovery_submit_rearm import _rearm_proc_request
from sase.bead._recovery_submit_zombie import _recovery_proc_request
from sase.bead.cli_work_from_plan_helpers import error_with_resume
from sase.bead.epic_launch import build_epic_launch_argv
from sase.bead.model import BeadTier, IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.work_queue_flags import (
    epic_prompt_queue_roles,
    parse_queue_role_specs,
    planner_queue_settings,
    saved_epic_queue,
)
from sase.macro.directives import extract_prompt_directives
from sase.macro.queue_directive import QueueCapacityMultiplier
from sase.main.parser import create_parser
from tests._queue_role_weight_helpers import (
    PHASE,
    attach_plan,
    boot_turn,
    direct_phase_request,
    planner,
    read_turn,
)

from .cli_work_helpers import make_args, seed_diamond, seed_task

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")

SPEC = "0.5x, p=20, w=3, role=worker"
LINE = "%queue(capacity=0.5x, priority=20, weight=3, role=worker)"
SAVED = {"worker": {"queue_capacity_multiplier": 0.5, "priority": 20, "weight": 3.0}}


@pytest.fixture(autouse=True)
def machine_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.bead.work_queue_capacity.get_max_running_agents", lambda: 32
    )


def _queue_lines(segment: str) -> list[str]:
    return [line for line in segment.splitlines() if line.startswith("%queue(")]


def _preview(
    capsys: pytest.CaptureFixture[str], epic_id: str, *flags: str
) -> tuple[str, list[str]]:
    """Return the summary and the segments of one dry run."""
    args = create_parser().parse_args(["bead", "work", epic_id, *flags, "--dry-run"])
    bead_cli.handle_bead_work(args)
    summary, query = capsys.readouterr().out.split(
        "--- Multi-prompt (dry run) ---\n", 1
    )
    return summary, query.rstrip().split("\n---\n")


# -- what the option accepts ---------------------------------------------------


def test_specs_combine_by_role() -> None:
    assert parse_queue_role_specs(["0.5x, role=worker", "p=20, w=3, role=worker"]) == (
        SAVED
    )
    assert set(parse_queue_role_specs(["6, role=worker", "p=3, role=planner"])) == {
        "worker",
        "planner",
    }


@pytest.mark.parametrize(
    ("specs", "message"),
    [
        (["0.5x"], "names no role"),
        (["role=worker"], "sets nothing"),
        (["20, role=worker", "30, role=worker"], "Duplicate %queue capacity"),
        (["20, role=worker) %model:opus ("], "is not valid"),
        (["lots, role=worker"], "capacity"),
        ([""], "requires capacity"),
    ],
)
def test_a_bad_spec_is_refused(specs: list[str], message: str) -> None:
    with pytest.raises(ValueError) as caught:
        parse_queue_role_specs(specs)
    assert message in str(caught.value)


def test_the_command_refuses_a_bad_spec_before_it_reads_a_bead(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    del project_dir
    with pytest.raises(SystemExit) as caught:
        bead_cli.handle_bead_work(make_args("no-such-bead", queue=["12"]))
    assert caught.value.code == 2
    error = capsys.readouterr().err
    assert "--capacity or --weight" in error


def test_an_unknown_role_is_refused_before_a_bead_is_reserved(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    with pytest.raises(SystemExit):
        bead_cli.handle_bead_work(make_args(epic_id, yes=True, queue=["6, role=wrkr"]))
    error = capsys.readouterr().err
    assert "%queue(role=wrkr) is not a role of" in error
    assert "worker" in error
    with BeadProject(project_dir) as project:
        assert not project.show(epic_id).is_ready_to_work
        assert {project.show(bead).status for bead in phase_ids} == {Status.OPEN}


def test_a_task_bead_refuses_the_option(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task_id = seed_task(project_dir)
    with pytest.raises(SystemExit):
        bead_cli.handle_bead_work(make_args(task_id, yes=True, queue=[SPEC]))
    assert "--queue only applies to epic plan bead" in capsys.readouterr().err


# -- what every prompt gets ----------------------------------------------------


def test_every_phase_and_the_lander_get_the_line(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    summary, segments = _preview(capsys, epic_id, "-q", SPEC)
    assert [_queue_lines(segment) for segment in segments] == [[LINE]] * (
        len(phase_ids) + 1
    )
    assert (
        "  Queue for role worker: capacity 0.5x of this machine's limit (32) = "
        "16 units now · priority 20 · weight 3\n"
    ) in summary


def test_no_option_leaves_the_prompts_and_the_summary_alone(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    summary, segments = _preview(capsys, epic_id)
    assert not any(_queue_lines(segment) for segment in segments)
    assert "Queue for role" not in summary


def test_a_raised_limit_uses_the_weight_of_the_line(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    summary, _segments = _preview(
        capsys, epic_id, "-c", "2", "-q", "w=5, p=20, role=worker"
    )
    assert summary.count("raised to 5 (queue weight 5.0)") == len(phase_ids) + 1


def test_json_reports_the_lines(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    monkeypatch.setattr(
        "sase.agent.launcher.launch_agent_from_cwd",
        lambda *_args, **_kwargs: SimpleNamespace(workspace_num=3),
    )
    bead_cli.handle_bead_work(
        make_args(epic_id, dry_run=True, json_output=True, queue=[SPEC])
    )
    assert json.loads(capsys.readouterr().out)["queue_roles"] == SAVED


@pytest.mark.parametrize(
    ("capacity", "weight", "roles", "worker"),
    [
        (12, None, SAVED, {"queue_capacity": 12, "priority": 20, "weight": 3.0}),
        (
            QueueCapacityMultiplier(0.75),
            None,
            {"worker": {"queue_capacity": 6}},
            {"queue_capacity_multiplier": 0.75},
        ),
        (None, 0.0, SAVED, {**SAVED["worker"], "weight": 0.0}),
        (12, None, None, {"queue_capacity": 12}),
    ],
)
def test_a_typed_value_replaces_only_that_value_of_the_worker_line(
    capacity: Any, weight: float | None, roles: Any, worker: dict[str, Any]
) -> None:
    other = {"planner": {"priority": 3}}
    merged = epic_prompt_queue_roles(capacity, weight, {**(roles or {}), **other})
    assert merged == {"worker": worker, **other}


# -- who follows the line ------------------------------------------------------


def _seed_mixed_epic(project_dir: Path) -> str:
    """Return an epic with one phase that builds and one that plans first."""
    with BeadProject(project_dir) as project:
        epic = project.create("Mixed", IssueType.PLAN, tier=BeadTier.EPIC)
        for size in (PhaseSize.SMALL, PhaseSize.LARGE):
            project.create(size.value, IssueType.PHASE, parent_id=epic.id, size=size)
        return epic.id


def _resolved(path: Path) -> Any:
    """Return the limits that admission looks up for the turn in *path*."""
    from sase.core.runner_slots import resolve_turn_queue_weight

    meta = read_turn(path)
    return resolve_turn_queue_weight(
        predecessor=None,
        turn_role=meta["agent_role"],
        project="proj",
        queue_roles=meta.get("queue_roles"),
    )


@pytest.mark.parametrize(
    ("flags", "phase_capacity", "line_capacity"),
    [((), None, 0.5), (("-c", "12"), 12, 12)],
)
def test_each_agent_of_the_epic_follows_the_line_in_its_own_role(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    phase_capacity: int | None,
    line_capacity: float,
) -> None:
    home = tmp_path / "turns"
    monkeypatch.setenv("SASE_HOME", str(home))
    monkeypatch.setattr(
        "sase.core.runner_slots._queue_weight._role_config", lambda _project: {}
    )

    def launched(segment: str, timestamp: str, *, builds: bool) -> Path:
        lines = "\n".join(_queue_lines(segment))
        role = "" if builds else "%role:planner\n"
        return boot_turn(
            home,
            timestamp,
            prompt=f"{role}{lines}\nGo",
            epic_work=PHASE,
            commit_request=direct_phase_request() if builds else None,
        )

    def follows(turn: Path) -> None:
        found = _resolved(turn)
        assert read_turn(turn)["agent_role"] == "worker"
        assert (found.capacity or found.capacity_multiplier) == line_capacity
        assert found.priority == 20
        assert found.capacity_source == "role_line"

    epic_id = _seed_mixed_epic(project_dir)
    _summary, (small, large, lander) = _preview(capsys, epic_id, *flags, "-q", SPEC)
    for index, segment in enumerate((small, lander)):
        turn = launched(segment, f"2026122912000{index}", builds=True)
        follows(turn)
        assert read_turn(turn).get("queue_capacity") == phase_capacity

    # The large phase plans at its own limits. Its coder is a worker.
    plans = launched(large, "20261229120100", builds=False)
    assert read_turn(plans)["agent_role"] == "planner"
    assert _resolved(plans).capacity_source != "role_line"
    coder = boot_turn(
        home, "20261229120200", plan=attach_plan(plans, role="code"), prompt="Go"
    )
    follows(coder)
    assert "queue_capacity" not in read_turn(coder)

    # If its plan is an epic instead, the line goes on to that epic's agents.
    argv = build_epic_launch_argv(
        "child.md", queue_roles=planner_queue_settings(plans, "proj").queue_roles
    )
    handed_on = argv[argv.index("--queue") + 1]
    nested_id = _seed_mixed_epic(project_dir)
    _summary, nested = _preview(capsys, nested_id, "-q", handed_on)
    follows(launched(nested[0], "20261229120300", builds=True))


# -- commands that are saved or printed ----------------------------------------


def _parsed(argv: list[str]) -> Any:
    """Parse a command as the CLI does, and return its queue settings."""
    args = create_parser().parse_args(argv[1:])
    return args.capacity, args.weight, parse_queue_role_specs(args.queue or [])


def test_every_command_repeats_the_settings() -> None:
    expected = (QueueCapacityMultiplier(0.75), 2.0, SAVED)
    capacity, weight, roles = expected
    settings: dict[str, Any] = {
        "capacity": capacity,
        "weight": weight,
        "queue_roles": roles,
    }
    saved = build_epic_launch_argv("plan.md", **settings)
    resume = resume_command("sase-1", **settings)
    failed = error_with_resume("x", Path("/tmp/a plan.md"), no_push=True, **settings)
    assert failed.resume_command is not None
    for argv in (saved, shlex.split(resume), shlex.split(failed.resume_command)):
        assert _parsed(argv) == expected
    found = saved_epic_queue(saved)
    assert (found.capacity, found.weight, found.queue_roles) == expected


def test_a_fallback_command_reads_the_planners_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.bead.epic_launch_handoff_model import (
        CompletionNotificationPayload,
        DeferredCompletion,
    )
    from sase.bead.epic_launch_handoff_payload import unknown_outcome_payload
    from sase.core.wait_dependency_resolution._epic_follow import _resume_command

    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    turn = planner(tmp_path, queue_roles=SAVED)
    (turn / "plan_path.json").write_text('{"plan_path": "/p/x.md"}', encoding="utf-8")
    followed = _resume_command(turn, None)
    assert followed is not None
    assert _parsed(shlex.split(followed)) == (None, None, SAVED)

    typed = build_epic_launch_argv("/p/x.md", capacity=12, queue_roles=SAVED)
    followed = _resume_command(turn, typed)
    assert followed is not None
    assert _parsed(shlex.split(followed)) == (12, None, SAVED)

    payload = CompletionNotificationPayload(
        sender="user-agent",
        cl_name="demo",
        success=True,
        notes=[],
        action=None,
        action_data={},
        extra_files=[],
        silent=False,
        tags=None,
    )
    unknown = unknown_outcome_payload(
        DeferredCompletion(
            key="k",
            artifacts_dir=str(turn),
            created_at="2026-12-29T12:00:00+00:00",
            plan_file="/p/x.md",
            payload=payload,
        )
    )
    command = unknown.notes[-1].removeprefix("Resume with: ")
    assert _parsed(shlex.split(command)) == (None, None, SAVED)


def test_a_role_that_is_gone_is_not_handed_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    turn = planner(tmp_path, queue_roles={**SAVED, "retired": {"priority": 1}})
    assert planner_queue_settings(turn).queue_roles == SAVED


# -- recovery ------------------------------------------------------------------


@pytest.fixture
def stranded(
    project_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, Path, dict[str, Path]]:
    """Return an epic, its creator's turn, and the agents found by name."""
    home = tmp_path / "recovery-home"
    monkeypatch.setenv("SASE_HOME", str(home))
    with BeadProject(project_dir) as project:
        epic = project.create(
            "Stranded",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            design="plan:202612/x.md",
            created_by="me.box.maker",
        )
        project.create("One", IssueType.PHASE, parent_id=epic.id)
        beads_dir = project.beads_dir
    maker = planner(
        home,
        name="maker",
        created_epics=[{"bead_id": epic.id}],
        queue_roles=SAVED,
    )
    agents = {"me.box.maker": maker}
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        lambda _project: beads_dir,
    )

    def find(names: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            name: SimpleNamespace(artifacts_dir=str(agents[name]))
            if name in agents
            else None
            for name in names
        }

    monkeypatch.setattr("sase.agent.names.find_named_agents", find)
    monkeypatch.setattr(
        "sase.agent.names.find_named_agent", lambda name, **_kw: find([name])[name]
    )
    return epic.id, maker, agents


def _save_command(turn: Path, argv: list[str]) -> None:
    (turn / "epic_launch_argv.json").write_text(
        json.dumps({"argv": argv}), encoding="utf-8"
    )


def _add_epic_agent(
    home: Path, agents: dict[str, Path], epic_id: str, name: str, stamp: str, line: Any
) -> None:
    agents[name] = planner(
        home, stamp, name=name, epic_bead_id=epic_id, queue_roles=line
    )


@pytest.mark.parametrize(
    "request_for",
    [
        lambda epic: _rearm_proc_request(
            project="proj",
            epic_id=epic,
            boot_id="b",
            proc_id="p",
            request_fingerprint="f",
        ),
        lambda epic: _recovery_proc_request(
            project="proj",
            epic_id=epic,
            close_token="t",
            proc_id="p",
            request_fingerprint="f",
        ),
    ],
    ids=["rearm", "zombie"],
)
def test_a_recovery_repeats_the_saved_command(
    stranded: tuple[str, Path, dict[str, Path]], request_for: Callable[[str], Any]
) -> None:
    epic_id, maker, _agents = stranded
    _save_command(
        maker,
        build_epic_launch_argv("/p/x.md", capacity=12, weight=2, queue_roles=SAVED),
    )
    argv = request_for(epic_id).command
    assert argv[:5] == ["sase", "bead", "work", epic_id, "--yes-to-all"]
    assert _parsed(argv) == (12, 2.0, SAVED)


def test_a_saved_command_without_flags_is_an_answer(
    stranded: tuple[str, Path, dict[str, Path]],
) -> None:
    from sase.bead.recovery_queue import recovery_work_argv

    epic_id, maker, agents = stranded
    _save_command(maker, build_epic_launch_argv("/p/x.md"))
    _add_epic_agent(
        maker.parents[5], agents, epic_id, f"{epic_id}.1", "20261229130000", SAVED
    )
    assert recovery_work_argv("proj", epic_id) == [
        "sase",
        "bead",
        "work",
        epic_id,
        "--yes-to-all",
    ]


@pytest.mark.parametrize("problem", ["missing", "broken", "another_plan"])
def test_a_recovery_falls_back_to_the_newest_agent(
    stranded: tuple[str, Path, dict[str, Path]], problem: str
) -> None:
    from sase.bead.recovery_queue import recovery_work_argv

    epic_id, maker, agents = stranded
    if problem == "broken":
        _save_command(maker, ["sase", "bead", "work", "/p/x.md", "--capacity", "no"])
    elif problem == "another_plan":
        meta = read_turn(maker)
        meta["created_epics"].append({"bead_id": "other-1"})
        (maker / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
        _save_command(maker, build_epic_launch_argv("/p/other.md", capacity=3))
    home = maker.parents[5]
    older = {"worker": {"queue_capacity": 6}}
    _add_epic_agent(home, agents, epic_id, f"{epic_id}.1", "20261229130000", older)
    _add_epic_agent(home, agents, epic_id, f"{epic_id}.land", "20261229140000", SAVED)
    assert _parsed(recovery_work_argv("proj", epic_id)) == (None, None, SAVED)


def test_a_recovery_without_any_record_logs_it_and_goes_on(
    stranded: tuple[str, Path, dict[str, Path]], caplog: pytest.LogCaptureFixture
) -> None:
    from sase.bead.recovery_queue import recovery_work_argv

    epic_id, _maker, agents = stranded
    agents.clear()
    with caplog.at_level(logging.WARNING):
        argv = recovery_work_argv("proj", epic_id)
    assert argv[-1] == "--yes-to-all"
    assert "could not read the queue settings of epic" in caplog.text


def test_queue_lines_in_prompts_stay_valid(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A typed value and a line never set the same value twice."""
    epic_id, _phase_ids = seed_diamond(project_dir)
    _summary, segments = _preview(
        capsys, epic_id, "-c", "12", "-W", "2", "-q", SPEC, "-q", "p=3, role=planner"
    )
    for segment in segments:
        own = extract_prompt_directives("\n".join(_queue_lines(segment)))[1]
        assert (own.queue_capacity, own.queue_weight) == (12, 2.0)
        assert {role: dict(fields) for role, fields in own.queue_roles.items()} == {
            "worker": {"queue_capacity": 12, "priority": 20, "weight": 2.0},
            "planner": {"priority": 3},
        }
