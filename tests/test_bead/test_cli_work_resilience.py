"""One earlier agent that is in the way does not stop the whole epic."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.bead import cli as bead_cli

from sase.bead.cli_work_handler import BeadWorkError, launch_epic_bead_work
from sase.bead.project import BeadProject
from sase.bead.work import VCSLaunchContext

from ._stuck_epic_helpers import WORKSPACE, StuckEpic, git, stuck_epic
from .cli_work_helpers import FakeLaunchResult, make_args, seed_task

__all__ = ["stuck_epic"]

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def test_the_incident_launches_everything_that_is_missing(
    epic: StuckEpic, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))

    phases = epic.phases
    waiting = {phases[key] for key in "cdef"}
    assert epic.launched_names() == {*waiting, epic.land}
    assert epic.claims == []
    assert not epic.monitor.exists() and not epic.starter.exists()
    assert epic.is_running("a") and epic.is_running("b")
    assert not any(epic.is_running(key) for key in ("d", "e", "f", "land"))

    output = capsys.readouterr()
    saved = f"Saved the unfinished work of {epic.monitor_name} (workspace #10)."
    assert saved in output.out
    assert f"  Noted on {phases['c']}: ~/.sase/" in output.out
    assert "✓ Launched 5 agents" in output.out and "preserved 2 existing" in output.out

    # The note is part of the commit that published the launch.
    assert git(epic.project_dir, "status", "--porcelain") == ""
    assert "SAVED WORK" in git(epic.project_dir, "log", "-1", "-p")
    assert "checkpoint approved epic graph" in git(epic.project_dir, "log", "-1")

    # The commands in the note bring the files back, also on newer code.
    other = epic.origin.clone("other")
    (other / "later.txt").write_text("later\n", encoding="utf-8")
    epic.origin.commit(other, "later", push=True)
    note = epic.notes(phases["c"])
    assert "In a clean checkout of bob-cli on " in note
    commands = "\n".join(re.findall(r"^ {4}(git .*)$", note, re.MULTILINE))
    fresh = epic.origin.clone("fresh")
    subprocess.run(["bash", "-ec", commands], cwd=fresh, check=True)
    assert (fresh / "tracked.txt").read_text(encoding="utf-8") == "edited\n"
    assert (fresh / "new.txt").read_text(encoding="utf-8") == "untracked\n"
    assert (fresh / "committed.txt").read_text(encoding="utf-8") == "not pushed\n"
    assert (fresh / "image.bin").read_bytes() == bytes(reversed(range(256)))
    assert (fresh / "later.txt").exists()


def test_a_stuck_phase_is_left_out_with_everybody_behind_it(
    epic: StuckEpic, capsys: pytest.CaptureFixture[str]
) -> None:
    epic.cannot_be_saved()
    # ``b`` died, so one phase can start whatever happens to ``c``.
    epic.processes["b"].kill()
    epic.processes["b"].wait()
    before = epic.assignees()

    with pytest.raises(SystemExit) as stopped:
        bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))

    assert stopped.value.code == 1
    phases = epic.phases
    assert epic.launched_names() == {phases["b"]}
    [env] = epic.launches[0]["env"]
    assert phases["b"] in env.values()
    # Nobody was stopped for an agent that does not start.
    assert all(epic.is_running(key) for key in ("a", "d", "e", "f", "land"))
    assert epic.monitor.exists() and epic.starter.exists()
    [claim] = epic.claims
    assert claim.pinned
    assert epic.assignees() == before

    err = capsys.readouterr().err
    assert "Error: 5 agents were not started." in err
    assert (
        f"  {phases['c']}: workspace #{WORKSPACE} holds unfinished work of "
        f"{epic.monitor_name} that could not be saved: "
    ) in err
    for name in (phases["d"], phases["e"], phases["f"], epic.land):
        assert f"  {name}: waits for {phases['c']}\n" in err
    assert f"Fix the first one, then run: sase bead work {epic.epic_id}" in err


def test_a_rerun_after_the_repair_starts_the_rest(
    epic: StuckEpic, capsys: pytest.CaptureFixture[str]
) -> None:
    epic.cannot_be_saved()
    with pytest.raises(SystemExit):
        bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))
    assert epic.launches == []
    assert "5 agents were not started" in capsys.readouterr().err

    epic.can_be_saved_again()
    bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))

    assert len(epic.launched_names()) == 5
    assert epic.claims == []


def test_json_tells_a_blocked_launch_from_a_running_one(
    epic: StuckEpic, capsys: pytest.CaptureFixture[str]
) -> None:
    epic.cannot_be_saved()
    with pytest.raises(SystemExit) as stopped:
        bead_cli.handle_bead_work(make_args(epic.epic_id, json_output=True))
    assert stopped.value.code == 1

    payload = json.loads(capsys.readouterr().out)
    assert (payload["ok"], payload["launched"]) == (False, False)
    assert payload["launch_state"] == "blocked"
    assert payload["launched_agent_names"] == []
    assert payload["preserved_agent_names"] == [epic.phases["a"], epic.phases["b"]]
    assert [item["agent_name"] for item in payload["not_started"]] == [
        *(epic.phases[key] for key in "cdef"),
        epic.land,
    ]
    assert payload["not_started"][0]["bead_id"] == epic.phases["c"]
    assert "5 agents were not started" in payload["error"]


def test_a_stuck_land_agent_leaves_the_phases_alone(
    epic: StuckEpic, capsys: pytest.CaptureFixture[str]
) -> None:
    epic.amend(epic.dirs["land"], bead_id="other-1", epic_bead_id="other-1")

    dry = make_args(epic.epic_id, dry_run=True)
    bead_cli.handle_bead_work(dry)
    preview = capsys.readouterr()
    assert "BLOCKED" in preview.err
    assert "A real launch would not start 1 agent." in preview.err
    assert f"  {epic.land}: " in preview.err
    assert epic.land not in preview.out.partition("--- Multi-prompt")[2]
    assert epic.claims and epic.is_running("d")

    with pytest.raises(SystemExit) as stopped:
        bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))
    assert stopped.value.code == 1
    assert epic.launched_names() == {epic.phases[key] for key in "cdef"}
    assert epic.is_running("land")
    err = capsys.readouterr().err
    assert "Error: 1 agent was not started." in err and "Fix this, then run" in err


# --- Trying again -------------------------------------------------------------


def test_a_problem_that_goes_away_leaves_nobody_out(
    epic: StuckEpic, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic.cannot_be_saved()
    monkeypatch.setattr(
        "sase.bead.cli_work_cleanup_loop._wait_before_retry", epic.can_be_saved_again
    )
    bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))
    assert len(epic.launched_names()) == 5


def _change_before_the_cleanup(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]
) -> None:
    """Call *change* between the preview and the first look after it."""
    from sase.bead import cli_work_handler_launch as launch

    real, pending = launch.revalidate_bead_work_launch_selection, [change]

    def revalidate(*args: Any, **kwargs: Any) -> Any:
        while pending:
            pending.pop()()
        return real(*args, **kwargs)

    monkeypatch.setattr(launch, "revalidate_bead_work_launch_selection", revalidate)


def _new_run_of_e(epic: StuckEpic) -> None:
    """Replace the waiting ``e`` with a newer turn that nobody has seen."""
    from sase.agent.names import rebuild_name_registry

    epic.processes["e"].kill()
    epic.processes["e"].wait()
    shutil.rmtree(epic.dirs["e"])
    epic.agent("e", waits=True, timestamp="20260906110000")
    rebuild_name_registry()


def test_a_changed_agent_gets_a_new_preview(
    epic: StuckEpic, monkeypatch: pytest.MonkeyPatch
) -> None:
    _change_before_the_cleanup(monkeypatch, lambda: _new_run_of_e(epic))
    bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))
    assert len(epic.launched_names()) == 5
    assert not epic.dirs["e"].exists()


@pytest.mark.parametrize("answer", [True, False, None])
def test_a_changed_agent_is_confirmed_again(
    epic: StuckEpic,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: bool | None,
) -> None:
    """``--yes`` starts agents. It never agrees to remove any."""
    answers = [True, answer]
    monkeypatch.setattr(
        "sase.bead.cli_work_handler_launch.confirm_cleanup", lambda: answers.pop(0)
    )
    _change_before_the_cleanup(monkeypatch, lambda: _new_run_of_e(epic))
    args = make_args(epic.epic_id, yes=True)
    if answer is None:
        with pytest.raises(SystemExit):
            bead_cli.handle_bead_work(args)
        assert "re-run with --yes-to-all" in capsys.readouterr().err
    else:
        bead_cli.handle_bead_work(args)
    assert answers == []
    assert len(epic.launches) == (1 if answer else 0)
    assert epic.dirs["e"].exists() is not answer or answer is None


def test_a_waiter_that_starts_during_the_cleanup_goes_on(
    epic: StuckEpic, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.names import _wipe_monitors

    real, started = _wipe_monitors.discover_monitors, []

    def discover(plan: Any) -> Any:
        if not started:
            started.append("d")
            (epic.dirs["d"] / "waiting.json").unlink()
            epic.amend(epic.dirs["d"], run_started_at="2026-09-06T12:30:00Z")
        return real(plan)

    monkeypatch.setattr(_wipe_monitors, "discover_monitors", discover)
    bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))
    assert epic.is_running("d")
    assert epic.launched_names() == {
        *(epic.phases[key] for key in "cef"),
        epic.land,
    }


# --- Limits -------------------------------------------------------------------


def test_a_link_never_pulls_in_an_agent_that_was_left_out(
    epic: StuckEpic, capsys: pytest.CaptureFixture[str]
) -> None:
    epic.cannot_be_saved()
    epic.processes["b"].kill()
    epic.processes["b"].wait()
    epic.amend(epic.dirs["e"], retry_of_timestamp=epic.dirs["b"].name)

    with pytest.raises(SystemExit):
        bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))

    assert epic.launches == []
    assert epic.is_running("e") and epic.dirs["b"].exists()
    err = capsys.readouterr().err
    assert f"it works on bead {epic.phases['e']}" in err
    assert "Fix the first 2, then run" in err


def test_a_failure_during_the_removal_ends_the_launch(
    epic: StuckEpic,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.agent.names import _wipe_execute

    real, calls = _wipe_execute._remove_artifact_dirs, []

    def remove(paths: set[Path], errors: list[str]) -> set[Path]:
        calls.append(len(paths))
        errors.append("failed removing one of them")
        return real({epic.monitor}, errors)

    monkeypatch.setattr(_wipe_execute, "_remove_artifact_dirs", remove)
    with pytest.raises(SystemExit):
        bead_cli.handle_bead_work(make_args(epic.epic_id, yes_to_all=True))

    assert len(calls) == 1 and epic.launches == []
    err = capsys.readouterr().err
    assert "failed removing one of them" in err and "not started" not in err
    # The turn is gone, but its bead still says where the work is.
    assert "SAVED WORK" in epic.notes(epic.phases["c"])
    assert git(epic.project_dir, "status", "--porcelain") == ""
    assert "note saved work on" in git(epic.project_dir, "log", "-1")


def test_a_note_that_cannot_be_written_does_not_stop_the_launch(
    epic: StuckEpic,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise ValueError("the note is refused")

    monkeypatch.setattr(BeadProject, "append_note", fail)
    bead_cli.handle_bead_work(make_args(epic.epic_id, json_output=True))

    output = capsys.readouterr()
    assert json.loads(output.out)["ok"] is True
    assert "the note is refused" in output.err
    assert "manifest.json" in output.err
    assert len(epic.launched_names()) == 5


def test_other_callers_still_get_all_or_nothing(epic: StuckEpic) -> None:
    """A guarded recovery and a plan file rely on a complete launch."""
    epic.cannot_be_saved()
    epic.processes["b"].kill()
    epic.processes["b"].wait()
    with BeadProject(epic.project_dir) as proj:
        with pytest.raises(BeadWorkError, match="could not be saved"):
            launch_epic_bead_work(
                proj,
                epic.epic_id,
                dry_run=False,
                yes=True,
                no_push=False,
                yes_to_all=True,
            )
    assert epic.launches == []
    assert all(epic.is_running(key) for key in ("d", "e", "f", "land"))


@pytest.mark.parametrize("can_be_saved", [True, False])
def test_a_task_keeps_the_work_of_its_earlier_worker(
    epic: StuckEpic,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    can_be_saved: bool,
) -> None:
    """A task has one worker, so there is nothing to go on with without it."""
    from sase.agent.names import rebuild_name_registry

    task_id = seed_task(epic.project_dir)
    git(epic.project_dir, "add", "-A")
    git(epic.project_dir, "commit", "-q", "-m", "task")
    epic.amend(
        epic.starter,
        name=task_id,
        agent_session=None,
        agent_session_role=None,
        agent_clan=None,
        agent_clan_generation=None,
        launch_bead_id=task_id,
        bead_id=task_id,
        epic_bead_id=None,
        phase_bead_id=None,
    )
    shutil.rmtree(epic.monitor)
    epic.claim(pinned=True, turn=epic.starter, workflow="ace(run)")
    rebuild_name_registry()
    launched: list[str] = []
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda query, **_kwargs: launched.append(query) or [FakeLaunchResult()],
    )
    if can_be_saved:
        bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))
        assert len(launched) == 1 and epic.claims == []
        assert "SAVED WORK" in epic.notes(task_id)
        assert git(epic.project_dir, "status", "--porcelain") == ""
        return
    epic.cannot_be_saved()
    with pytest.raises(SystemExit) as stopped:
        bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))
    assert stopped.value.code == 1
    assert f"unfinished work of {task_id} that could not be saved" in (
        capsys.readouterr().err
    )
    assert launched == [] and epic.starter.exists()
    [claim] = epic.claims
    assert claim.pinned
