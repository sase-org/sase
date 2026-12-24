"""``sase bead close`` stops the agents of a bead that a person cancels."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sase.agent import user_kill
from sase.agent.bead_stop import BeadAgent, BeadAgentsReport
from sase.bead import cancel_agents
from sase.bead._task_gate_actions import close_task_triage
from sase.bead._task_gate_response import TaskTriageResponse
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from sase.config import load_merged_config
from sase.core.paths import sase_projects_dir
from sase.core.process_identity import process_identity_token
from tests.monitor._fixtures import make_starter_agent
from tests.test_bead.bead_changes_test_helpers import (
    AGENT,
    BeadChangesWorld,
    make_bead_changes_world,
)

PROJECT = "proj"
NEXT_COMMAND = "Its agent will see this after its next sase command."
CANCEL = ("-R", "canceled", "-r", "Not needed")

#: Ends as soon as it is told to, like a runner between two steps.
_AGENT = "import signal, time; signal.signal(15, lambda *_: exit()); time.sleep(300)"


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> BeadChangesWorld:
    """A bead in progress for an agent, in a project with a readable store."""
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    world.as_person()
    world.run("update", world.bead_id, "--status", "in_progress", "--assignee", AGENT)
    world.start_turn()
    world.as_person()
    monkeypatch.setattr(user_kill, "DEFAULT_TERMINATE_GRACE_SECONDS", 1.0)
    monkeypatch.setattr(
        "sase.bead.project_name.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: PROJECT,
    )
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        lambda _project: world.person_store,
    )
    _pulse().parent.mkdir(parents=True)
    return world


@pytest.fixture(name="agent")
def working_agent(
    world: BeadChangesWorld,
) -> Iterator[subprocess.Popen[bytes]]:
    """A live process at work on the bead."""
    child = subprocess.Popen([sys.executable, "-c", _AGENT])
    make_starter_agent(
        PROJECT,
        "20261223120000",
        AGENT,
        bead_id=world.bead_id,
        launch_bead_id=world.bead_id,
        pid=child.pid,
        process_identity=process_identity_token(child.pid),
        run_started_at="2026-12-23T12:00:00Z",
        lifecycle_phase="provider_running",
    )
    yield child
    child.kill()
    child.wait()


def _pulse() -> Path:
    return sase_projects_dir() / PROJECT / "artifacts" / ".ace_refresh_pulse"


def _close(world: BeadChangesWorld, *options: str) -> list[str]:
    out, _err = world.run("close", world.bead_id, *options)
    first, *rest = out.splitlines()
    assert first.startswith("✓ Closed") and world.bead_id in first
    return rest


def test_it_ships_turned_on() -> None:
    assert load_merged_config()["bead"]["cancel"]["stops_agents"] is True


def test_canceling_stops_the_agent_and_says_so(
    world: BeadChangesWorld, agent: subprocess.Popen[bytes]
) -> None:
    assert _close(world, *CANCEL) == [f"  Stopped {AGENT}."]
    assert agent.wait(timeout=5) is not None
    assert _pulse().exists()


def test_a_bead_without_agents_says_that(world: BeadChangesWorld) -> None:
    assert _close(world, *CANCEL) == ["  No agent was running on this bead."]


def test_a_store_outside_of_any_project_has_no_agents(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.bead.project_name.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: None,
    )
    assert not any("agents" in line for line in _close(world, *CANCEL))


def test_any_other_close_keeps_its_reply(
    world: BeadChangesWorld, agent: subprocess.Popen[bytes]
) -> None:
    rest = _close(world, "-R", "superseded", "-r", "Moved")
    assert not any("Stopped" in line for line in rest)
    assert agent.poll() is None


def test_keeping_the_agents_is_saved_with_the_close(
    world: BeadChangesWorld, agent: subprocess.Popen[bytes]
) -> None:
    rest = _close(world, *CANCEL, "--keep-agents")

    assert not any("Stopped" in line for line in rest)
    assert agent.poll() is None
    [closed] = [
        event
        for event in world.events(world.person_store)
        if "keep_agents" in json.dumps(event)
    ]
    assert '"keep_agents": true' in json.dumps(closed)


def test_only_a_cancel_has_agents_to_keep(world: BeadChangesWorld) -> None:
    before = world.events(world.person_store)
    with pytest.raises(SystemExit):
        world.run("close", world.bead_id, "-k")
    assert "--keep-agents needs --resolution canceled" in world.capsys.readouterr().err
    assert world.events(world.person_store) == before


def test_keeping_agents_of_a_closed_bead_does_not_look_done(
    world: BeadChangesWorld,
) -> None:
    _close(world, *CANCEL)
    out, _err = world.run("close", world.bead_id, *CANCEL, "-k")
    assert "so --keep-agents changed nothing there" in out


def test_an_agent_that_cancels_a_bead_stops_nobody(
    world: BeadChangesWorld, agent: subprocess.Popen[bytes]
) -> None:
    world.as_agent("somebody-else", bead_id="other-1")
    world.active_store = world.person_store

    assert _close(world, *CANCEL) == []

    assert agent.poll() is None and not _pulse().exists()


def test_the_setting_restores_the_old_reply(
    world: BeadChangesWorld,
    agent: subprocess.Popen[bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    rest = _close(world, *CANCEL)
    assert not any("Stopped" in line for line in rest)
    assert agent.poll() is None


def test_a_stop_that_fails_leaves_the_bead_closed(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_options: object) -> BeadAgentsReport:
        raise OSError("no process table")

    monkeypatch.setattr("sase.agent.bead_stop.stop_bead_agents", broken)
    assert _close(world, *CANCEL) == [
        "  Its agents could not be stopped yet: no process table. "
        "SASE finishes that in the background."
    ]
    with BeadProject(world.person_store, beads_dirname=BEADS_DIRNAME_ROOT) as store:
        assert store.show(world.bead_id).status.value == "closed"


def test_the_command_waits_only_so_long(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: dict[str, Any] = {}

    def stop(project: str, bead_ids: Any, **options: Any) -> BeadAgentsReport:
        asked.update(options, project=project, bead_ids=tuple(bead_ids))
        return BeadAgentsReport(project, tuple(bead_ids))

    monkeypatch.setattr("sase.agent.bead_stop.stop_bead_agents", stop)
    monkeypatch.setattr(cancel_agents.time, "monotonic", lambda: 100.0)
    _close(world, *CANCEL)

    assert asked["deadline"] == 100.0 + cancel_agents.STOP_WAIT_SECONDS
    assert asked["beads_dir"] == world.person_store
    assert (asked["project"], asked["bead_ids"]) == (PROJECT, (world.bead_id,))


def test_interrupting_the_wait_does_not_undo_the_close(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*_args: object, **_options: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("sase.agent.bead_stop.stop_bead_agents", interrupted)
    assert _close(world, *CANCEL) == [
        "  Stopped waiting. SASE stops the agents in the background."
    ]


def test_a_gate_that_cancels_a_bead_wakes_the_job(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.bead._task_gate_actions._resolve_task_triage_project_cwd",
        lambda _project: world.person_store,
    )
    # A gate runs in the scheduler or in an agent, but a person answered it.
    monkeypatch.setenv("SASE_AGENT_NAME", "somebody")
    close_task_triage(
        TaskTriageResponse(
            bead_id=world.bead_id,
            project=PROJECT,
            title="Worked bead",
            action="close",
            feedback="Not needed",
            source="tui",
        )
    )
    assert _pulse().exists()


def test_other_writes_do_not_wake_the_job(world: BeadChangesWorld) -> None:
    world.run("note", world.bead_id, "Keep the JSON shape.")
    assert not _pulse().exists()


def test_two_who_stop_the_same_agents_count_them_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def agent(name: str) -> BeadAgent:
        directory = tmp_path / name
        directory.mkdir()
        (directory / "done.json").write_text("{}", encoding="utf-8")
        return BeadAgent(str(directory), name, PROJECT, "ended", "stopped")

    earlier = agent("earlier")
    os.utime(Path(earlier.key) / "done.json", (1_000, 1_000))

    def stop(project: str, bead_ids: Any, **_options: Any) -> BeadAgentsReport:
        return BeadAgentsReport(project, bead_ids, agents=(earlier, agent("job")))

    monkeypatch.setattr("sase.agent.bead_stop.stop_bead_agents", stop)
    monkeypatch.setattr(cancel_agents.time, "time", lambda: 2_000.0)
    lines = cancel_agents.stop_agents_of_canceled(PROJECT, ("x-1",), tmp_path)
    assert lines == ["Stopped job."]
