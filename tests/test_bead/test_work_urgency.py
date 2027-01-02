"""``sase bead work -u`` and the level that an epic gets from its planner."""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.bead._cli_work_handler_shared import resume_command
from sase.bead._cli_work_task_prompt import TaskPrompt, _with_urgency
from sase.bead.cli_work_from_plan_helpers import error_with_resume
from sase.bead.epic_launch import build_epic_launch_argv
from sase.bead.model import BeadTier, IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.recovery_queue import recovery_work_argv
from sase.bead.work_queue_flags import planner_queue_settings, saved_epic_queue
from sase.macro.directives import extract_prompt_directives
from sase.main.parser import create_parser
from tests._plan_coder_helpers import (
    coder_world,  # noqa: F401 (registers the coders fixture)
    takeover_world,  # noqa: F401 (registers the world fixture)
)
from tests._queue_role_weight_helpers import (
    attach_plan,
    boot_turn,
    planner,
    read_turn,
)
from tests._tale_work_helpers import (
    TaleWorld,
    tale_world,  # noqa: F401 (registers the tales fixture)
)
from tests._urgency_helpers import LEVELS, UrgentMachine, levels_with, worker

from ._cli_work_task_helpers import (
    task_vcs_context,  # noqa: F401 (registers the autouse fixture)
)
from .cli_work_helpers import FakeLaunchResult, make_args, seed_diamond, seed_task

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")

SPEC = "p=3, role=worker"
ROLES = {"worker": {"priority": 3}}
TYPED = {"urgency_level": 2, "urgency_source": "typed"}
SUMMARY = "  Urgency: U2 · Next up · 28 units\n"


@pytest.fixture(autouse=True)
def urgent(monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    monkeypatch.setattr(
        "sase.bead.work_queue_capacity.get_max_running_agents", lambda: 32
    )
    return UrgentMachine(monkeypatch)


def _levels(segments: list[str]) -> list[int | None]:
    return [
        next(
            (
                int(line.removeprefix("%urgency:"))
                for line in segment.splitlines()
                if line.startswith("%urgency")
            ),
            None,
        )
        for segment in segments
    ]


def _preview(
    capsys: pytest.CaptureFixture[str], target: str, *flags: str
) -> tuple[str, list[str]]:
    """Return the summary and the segments of one dry run."""
    args = create_parser().parse_args(["bead", "work", target, *flags, "--dry-run"])
    bead_cli.handle_bead_work(args)
    summary, query = capsys.readouterr().out.split("prompt (dry run) ---\n", 1)
    return summary, query.rstrip().split("\n---\n")


def _job_lines(segment: str) -> str:
    """Return the level and the role lines of *segment*."""
    return "\n".join(
        line
        for line in segment.splitlines()
        if line.startswith(("%urgency", "%queue("))
    )


# -- epics ---------------------------------------------------------------------


def test_every_phase_and_the_lander_get_the_level(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    summary, segments = _preview(capsys, epic_id, "-u", "2", "-q", SPEC)
    assert _levels(segments) == [2] * (len(phase_ids) + 1)
    assert all("role=worker" in segment for segment in segments)
    assert SUMMARY in summary


def test_without_the_option_nothing_changes(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    summary, segments = _preview(capsys, epic_id)
    assert set(_levels(segments)) == {None}
    assert "Urgency" not in summary


@pytest.mark.parametrize(
    ("levels", "message"),
    [(LEVELS, "is not an urgency level of this machine"), (None, "has none")],
)
def test_an_unknown_level_is_refused_before_a_bead_is_read(
    project_dir: Path,
    urgent: UrgentMachine,
    capsys: pytest.CaptureFixture[str],
    levels: Any,
    message: str,
) -> None:
    del project_dir
    urgent.write(levels)
    with pytest.raises(SystemExit) as caught:
        bead_cli.handle_bead_work(make_args("no-such-bead", urgency=9))
    assert caught.value.code == 2
    assert message in capsys.readouterr().err


def test_json_reports_the_level(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    bead_cli.handle_bead_work(
        make_args(epic_id, dry_run=True, json_output=True, urgency=2)
    )
    assert json.loads(capsys.readouterr().out)["urgency"] == 2


def test_every_command_repeats_the_level() -> None:
    settings: dict[str, Any] = {"capacity": 12, "queue_roles": ROLES, "urgency": 2}
    saved = build_epic_launch_argv("plan.md", **settings)
    resume = resume_command("sase-1", **settings)
    failed = error_with_resume("x", Path("/tmp/a plan.md"), no_push=True, **settings)
    assert failed.resume_command is not None
    for argv in (saved, shlex.split(resume), shlex.split(failed.resume_command)):
        assert create_parser().parse_args(argv[1:]).urgency == 2
        found = saved_epic_queue(argv)
        assert (found.urgency, found.queue_roles) == (2, ROLES)
    assert "--urgency" not in build_epic_launch_argv("plan.md", queue_roles=ROLES)


def test_a_level_that_is_gone_is_not_handed_on(
    tmp_path: Path, urgent: UrgentMachine
) -> None:
    turn = planner(tmp_path, **TYPED)
    assert planner_queue_settings(turn).urgency == 2
    fewer = {key: value for key, value in LEVELS["levels"].items() if key != "u2"}
    urgent.write(levels_with(levels=fewer))
    assert planner_queue_settings(turn).urgency is None


def _seed_epic(project_dir: Path, size: PhaseSize) -> str:
    with BeadProject(project_dir) as project:
        epic = project.create("Nested", IssueType.PLAN, tier=BeadTier.EPIC)
        project.create("One", IssueType.PHASE, parent_id=epic.id, size=size)
        return epic.id


def test_one_level_reaches_the_coder_and_the_lander_of_a_nested_epic(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``%u:2`` on a planner covers its coder, its epic, and that epic's epic."""
    home = tmp_path / "turns"
    monkeypatch.setenv("SASE_HOME", str(home))

    def settings(turn: Path) -> tuple[Any, Any, Any]:
        meta = read_turn(turn)
        return meta["agent_role"], meta["urgency_level"], meta["queue_roles"]

    def epic_of(planning_turn: Path, size: PhaseSize) -> tuple[str, str]:
        """Return the phase and the lander of the epic that a planner starts."""
        argv = build_epic_launch_argv(
            "child.md",
            queue_roles=planner_queue_settings(planning_turn, "proj").queue_roles,
            urgency=planner_queue_settings(planning_turn, "proj").urgency,
        )
        flags = argv[argv.index("--queue") :]
        phase, lander = _preview(capsys, _seed_epic(project_dir, size), *flags)[1]
        return _job_lines(phase), _job_lines(lander)

    root = boot_turn(
        home, "20261229120000", prompt=f"%role:planner %u:2 %q({SPEC})\nPlan"
    )
    coder = boot_turn(home, "20261229120100", plan=attach_plan(root, role="code"))
    assert settings(coder) == ("worker", 2, ROLES)

    phase, _lander = epic_of(root, PhaseSize.LARGE)
    nested_root = boot_turn(
        home, "20261229120200", prompt=f"%role:planner\n{phase}\nPlan"
    )
    _phase, lander = epic_of(nested_root, PhaseSize.SMALL)
    landed = worker(home, f"{lander}\nLand", timestamp="20261229120300")
    assert settings(landed) == ("worker", 2, ROLES)


# -- recovery ------------------------------------------------------------------


@pytest.mark.parametrize("saved", [True, False], ids=["saved-command", "newest-agent"])
def test_a_recovery_keeps_the_level(
    project_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: bool
) -> None:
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
    record = {"queue_roles": ROLES, **TYPED}
    agents = {
        "me.box.maker": planner(
            home, name="maker", created_epics=[{"bead_id": epic.id}]
        ),
        f"{epic.id}.land": planner(
            home, "20261229130000", epic_bead_id=epic.id, **({} if saved else record)
        ),
    }
    if saved:
        argv = build_epic_launch_argv("/p/x.md", queue_roles=ROLES, urgency=2)
        (agents["me.box.maker"] / "epic_launch_argv.json").write_text(
            json.dumps({"argv": argv}), encoding="utf-8"
        )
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
    again = saved_epic_queue(recovery_work_argv("proj", epic.id))
    assert (again.urgency, again.queue_roles) == (2, ROLES)


# -- tasks ---------------------------------------------------------------------


def test_a_task_gets_the_level_below_its_project_line(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task_id = seed_task(project_dir)
    _summary, [plain] = _preview(capsys, task_id)
    summary, [prompt] = _preview(capsys, task_id, "-u", "2")
    project, *rest = plain.splitlines()
    assert prompt.splitlines() == [project, "%urgency:2", *rest]
    assert SUMMARY in summary


def test_a_task_launch_passes_and_reports_the_level(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir)
    queries: list[str] = []
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda query, **_kwargs: queries.append(query) or [FakeLaunchResult()],
    )
    bead_cli.handle_bead_work(make_args(task_id, json_output=True, urgency=2))
    assert json.loads(capsys.readouterr().out)["urgency"] == 2
    assert _levels(queries) == [2]


def test_an_unknown_level_leaves_a_task_alone(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task_id = seed_task(project_dir)
    with pytest.raises(SystemExit) as caught:
        bead_cli.handle_bead_work(make_args(task_id, yes=True, urgency=9))
    assert caught.value.code == 2
    assert "%u:9 is not an urgency level" in capsys.readouterr().err
    with BeadProject(project_dir) as project:
        assert project.show(task_id).status is Status.READY


def test_a_typed_level_replaces_the_recipes_and_skips_a_proc() -> None:
    segment = "+proj\n%id:a %u:4 %q(p=3, role=worker)\nDo it"
    directives = extract_prompt_directives(_with_urgency(segment, 2))[1]
    assert directives.urgency_level == 2
    assert dict(directives.queue_roles) == ROLES
    proc = '+proj\n%proc("true")\n'
    assert _with_urgency(proc, 2) == proc


def test_a_tasks_resume_command_keeps_the_level() -> None:
    prompt: Callable[..., TaskPrompt] = lambda **kwargs: TaskPrompt(  # noqa: E731
        query="",
        model="",
        vcs_context=SimpleNamespace(),  # type: ignore[arg-type]
        swarm=None,
        research_plan=None,
        is_planner=None,
        **kwargs,
    )
    assert prompt(urgency=2).resume_command("t-1") == "sase bead work t-1 --urgency 2"
    assert prompt().resume_command("t-1") == "sase bead work t-1"


# -- tales ---------------------------------------------------------------------


def test_a_tales_coder_gets_the_level(tales: TaleWorld) -> None:
    _bead, ref = tales.approved_tale()
    ran = tales.run(ref, "-y", "-u", "2")
    assert ran.code == 0, ran.text
    assert "level   U2 · Next up" in ran.out
    assert _levels(ran.prompts) == [2]

    _bead, other = tales.approved_tale(name="other")
    assert tales.run(other, "-n", "--json", "-u", "2").json["urgency"] == 2


def test_a_tale_keeps_the_level_in_the_command_to_try_again(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bead, ref = tales.approved_tale()

    def fail(*_args: Any, **_options: Any) -> Any:
        raise RuntimeError("no workspace")

    monkeypatch.setattr("sase.agent.launch_cwd.launch_agents_from_cwd", fail)
    ran = tales.run(ref, "-y", "-u", "2")
    assert ran.code == 1
    assert f"sase bead work {ref} --urgency 2" in ran.text
