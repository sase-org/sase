"""Changes to a bead reach the agent working on it, with every process real.

Each test drives a detached runner, the agent's own ``sase`` commands, a
person's commands from another checkout and, where one is involved, a monitor
supervisor and the follow-up runner it starts. Only the model is scripted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
import json
import os
from pathlib import Path
import signal as signals
import sys

import pytest

from sase.bead.changes import bead_event_origin
from sase.bead.sync import push_bead_work_launch
from sase.running_field import get_claimed_workspaces
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.ace.tui._artifacts_beads_note_host import add_interrupting_note
from tests.fakey._agent_hijack_canary_support import WORKSPACE_NUM
from tests.fakey._bead_change_harness import (
    NEXT,
    BeadChangeHarness,
    git,
    open_store,
    run,
    signal,
    wait_for,
)
from tests.fakey.harness import _wait_for_condition

HEADING = "◈ BEAD CHANGED"
NOTE = "Keep the JSON shape."
#: Any command will do. The path shows that it is this checkout's ``sase``.
LOOK = run("command -v sase && sase bead blocked")

MakeWorld = Callable[..., BeadChangeHarness]


@pytest.fixture
def make_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[MakeWorld]:
    made: list[BeadChangeHarness] = []

    def make(**options: object) -> BeadChangeHarness:
        made.append(BeadChangeHarness(tmp_path, monkeypatch, **options))  # type: ignore[arg-type]
        return made[0]

    yield make
    for world in made:
        world.close()


def _delivery(world: BeadChangeHarness) -> str:
    """Return the heading the person sees above their note."""
    lines = world.shown().splitlines()
    return lines[next(i for i, line in enumerate(lines) if NOTE in line) - 1]


def test_a_note_reaches_the_agent_and_its_own_changes_do_not(
    make_world: MakeWorld,
) -> None:
    world = make_world()
    world.turn(
        1,
        run(f"sase bead note {world.bead} 'My own note.'"),
        run(f"sase bead return {world.bead} -o partial -s Did -v Checked -n none"),
        LOOK,
        signal("ready"),
        wait_for("go"),
        LOOK,
        LOOK,
        run(f"sase bead close {world.bead}"),
        world.read_bead(),
        run(f"sase bead close {world.bead}"),
        LOOK,
    )
    world.launch()
    world.wait_signal("ready")
    reply = world.note(NOTE)
    world.release("go")
    world.wait_for_all(1)

    noted, returned, before, first, second, refused, read, closed, after = world.ran(1)
    assert "Its agent will see this after its next sase command." in reply.stdout
    assert before.stdout.startswith(str(Path(sys.executable).parent))
    for own in (noted, returned, before, closed, after):
        assert (own.code, "BEAD CHANGED" in own.stderr) == (0, False), own
    assert first.stderr.startswith(HEADING) and "note from the user" in first.stderr
    assert second.stderr.count("\n") == 1 and "1 unread change" in second.stderr
    assert refused.code != 0 and "nothing was changed" in refused.stderr
    assert "Changed since your last read" in read.stdout and NOTE in read.stdout
    assert " · Read " in _delivery(world)
    assert world.status() == "closed"


def test_a_change_merged_in_late_with_an_old_timestamp_is_still_unread(
    make_world: MakeWorld,
) -> None:
    world = make_world()
    clone = world.clone_store()
    with bead_event_origin("human"), open_store(clone) as project:
        # Written before the agent starts, on a machine that is offline.
        project.append_note(world.bead, NOTE, author="someone")
    git(clone, "add", ".")
    git(clone, "commit", "-m", "note")
    world.turn(1, signal("ready"), wait_for("go"), LOOK, world.read_bead(), LOOK)
    world.launch()
    world.wait_signal("ready")

    # Its sync merges the agent's claim with the older note.
    push_bead_work_launch(clone)
    world.person("bead", "sync")
    world.release("go")
    world.wait_for_all(1)

    noticed, read, after = world.ran(1)
    assert noticed.stderr.startswith(HEADING)
    assert NOTE in read.stdout
    assert after.stderr == ""


def test_a_change_during_a_monitor_leads_the_follow_up(make_world: MakeWorld) -> None:
    world = make_world()
    world.turn(1, world.monitor(world.hold("checking", "checked")))
    world.turn(2, LOOK, world.read_bead(), run(f"sase bead close {world.bead}"), LOOK)
    world.launch()
    world.wait_running()
    reply = world.note(NOTE)
    world.release("checked")
    world.wait_for_all(2)

    assert "is waiting on a monitor (" in reply.stdout
    assert "will see this when that finishes" in reply.stdout
    assert reply.stdout.splitlines()[-1] == "To stop the monitor now, add -i to a note."
    prompt = world.prompt(2)
    assert prompt.index(HEADING) < prompt.index(NEXT)
    assert NOTE not in prompt
    reminded, read, closed, after = world.ran(2)
    # The prompt already showed it in full.
    assert reminded.stderr.count("\n") == 1 and HEADING in reminded.stderr
    assert NOTE in read.stdout
    assert (closed.code, after.stderr) == (0, "")
    assert world.status() == "closed"


def test_a_change_during_a_prepared_completion_goes_to_an_agent_first(
    make_world: MakeWorld,
) -> None:
    world = make_world(commits=True)
    world.turn(1, world.edit(), world.prepare("close"))
    world.turn(2, world.read_bead(), world.declare("close"))
    world.launch()
    world.wait_signal("checking")
    world.note(NOTE)
    world.release("checked")
    world.wait_for_all(2)

    [_, prepared] = world.ran(1)
    assert prepared.code == 0, prepared
    assert HEADING in world.prompt(2)
    read, declared = world.ran(2)
    assert NOTE in read.stdout
    assert declared.code == 0, declared
    # The host committed nothing until the agent had read the change.
    assert world.monitor_run()["monitor_host_completion_reason"] == (
        "unread_bead_changes"
    )
    assert (world.commits(), world.status()) == (1, "closed")


def test_a_change_after_finishing_starts_is_too_late(make_world: MakeWorld) -> None:
    world = make_world(holds=True, enforcement="enforce")
    world.turn(1, LOOK)
    launch = world.launch()
    world.wait_signal("finalizing")
    reply = world.note(NOTE)
    world.release("finalized")
    world.wait_for_all(1)

    assert "has already finished and will not see this" in reply.stdout
    assert _delivery(world).endswith(" · Too late")
    assert world.wait_done(launch)["outcome"] == "completed"


@pytest.mark.parametrize("enforcement", [None, "enforce"])
def test_an_agent_that_ignores_everything_gets_one_more_turn(
    make_world: MakeWorld, enforcement: str | None
) -> None:
    world = make_world(commits=True, enforcement=enforcement)
    world.turn(1, world.edit(), world.declare("close"), signal("ready"), wait_for("go"))
    launch = world.launch()
    world.wait_signal("ready")
    world.note(NOTE)
    world.release("go")
    done = world.wait_done(launch)
    world.wait_for_all(2)

    assert "This is the single bead-change recovery turn" in world.prompt(2)
    assert " · Shown" in _delivery(world)
    log = world.home / "logs" / "bead_changes.jsonl"
    if enforcement is None:
        assert done["outcome"] == "completed"
        [entry] = [json.loads(line) for line in log.read_text("utf-8").splitlines()]
        assert (entry["event"], entry["bead_id"]) == ("would_fail", world.bead)
        assert NOTE not in log.read_text("utf-8")
        assert (world.commits(), world.status()) == (1, "closed")
    else:
        assert done["outcome"] == "failed"
        assert "nothing was committed" in done["error"]
        assert not log.exists()
        assert (world.commits(), world.status()) == (0, "in_progress")
        # The work is held where the agent left it.
        assert (world.workspace / "work.txt").read_text() == "done\n"
        assert _claimed(world)


@pytest.mark.parametrize("finishes", ["never", "when noted", "when requested"])
def test_an_interrupt_starts_one_follow_up_however_the_command_ends(
    make_world: MakeWorld, finishes: str
) -> None:
    world = make_world()
    world.turn(1, world.monitor(world.hold("checking", "checked")))
    world.turn(2, world.read_bead(), run(f"sase bead close {world.bead}"))
    world.launch()
    world.wait_running()
    world.wait_signal("checking")

    interrupting = world.person_starts("bead", "note", "-i", world.bead, NOTE)
    if finishes != "never":
        request = world.monitor_run()["_dir"] / "monitor_interrupt.json"
        _wait_for_condition(
            (lambda: world.note_is_saved(NOTE))
            if finishes == "when noted"
            else request.exists,
            LOAD_TOLERANT_TIMEOUT,
            "the interrupt to get going",
        )
        world.release("checked")
    out, err = interrupting.communicate(timeout=2 * LOAD_TOLERANT_TIMEOUT)
    world.wait_for_all(2)

    assert interrupting.returncode == 0, out + err
    assert world.follow_ups() == 1
    prompt = world.prompt(2)
    assert prompt.index(HEADING) < prompt.index(NEXT)
    if finishes == "never":
        assert "Stopped " in out
        assert "The agent is starting again with your note." in out
        assert "partial output proves nothing" in prompt
        assert world.monitor_run()["monitor_stop_status"] == "INTERRUPTED"
    read, closed = world.ran(2)
    assert NOTE in read.stdout and closed.code == 0
    assert world.status() == "closed"


def test_the_add_note_dialog_restarts_the_agent_too(make_world: MakeWorld) -> None:
    world = make_world()
    world.turn(1, world.monitor(world.hold("checking", "checked")))
    world.turn(2, world.read_bead())
    world.launch()
    world.wait_running()
    # The dialog offers the stop once the person's own store knows the agent.
    git(world.primary / "sase" / "repos" / "beads", "pull")
    host = add_interrupting_note(world.primary, world.bead, NOTE)
    world.wait_for_all(2)

    message, severity = host.toasts()[-1]
    assert "Stopped " in message and severity == "information"
    assert "The agent is starting again with your note." in message
    assert HEADING in world.prompt(2)
    assert NOTE in world.ran(2)[0].stdout
    assert world.follow_ups() == 1


def test_an_interrupt_skips_a_command_that_has_not_started(
    make_world: MakeWorld,
) -> None:
    world = make_world()
    ran = world.turns / "command-ran"
    world.turn(1, world.monitor(f"touch {ran}"), signal("staged"), wait_for("go"))
    world.turn(2, world.read_bead())
    world.launch()
    world.wait_signal("staged")
    reply = world.note(NOTE, "-i")
    world.release("go")
    world.wait_for_all(2)

    assert "has not started yet, so it will be skipped" in reply.stdout
    assert not ran.exists()
    assert HEADING in world.prompt(2)
    assert world.follow_ups() == 1


def test_a_process_that_survives_is_not_reported_as_stopped(
    make_world: MakeWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = make_world()
    _spare_from_sigkill(tmp_path, monkeypatch)
    survivor = world.turns / "survivor"
    stubborn = (
        "import os, pathlib, signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path('{survivor}').write_text(str(os.getpid())); time.sleep(300)"
    )
    world.turn(1, world.monitor(f'{sys.executable} -c "{stubborn}" & wait'))
    world.launch()
    world.wait_running()
    _wait_for_condition(survivor.exists, LOAD_TOLERANT_TIMEOUT, "the survivor")
    try:
        reply = world.note(NOTE, "-i", check=False)
        world.wait_for_all(1)

        os.kill(int(survivor.read_text()), 0)
        assert reply.code == 1
        assert "Could not confirm that" in reply.stdout
        assert "Its workspace stays claimed and no agent was started." in reply.stdout
        assert "Stopped " not in reply.stdout
        assert world.monitor_run()["monitor_stop_status"] == "TESTED"
        assert world.follow_ups() == 0
        assert _claimed(world)
    finally:
        os.kill(int(survivor.read_text()), signals.SIGKILL)


def test_an_ordinary_stop_still_starts_no_agent(make_world: MakeWorld) -> None:
    world = make_world()
    world.turn(1, world.monitor(world.hold("checking", "checked")))
    world.launch()
    world.wait_running()
    world.note(NOTE)
    world.person("monitor", "stop", world.monitor_run()["monitor_id"])
    world.wait_for_all(1)

    monitor = world.monitor_run()
    assert monitor["monitor_state"] == "stopped"
    assert monitor["monitor_followup_outcome"] == "suppressed"
    assert monitor["monitor_stop_status"] == "TESTED"
    assert "monitor_interrupt" not in monitor
    assert world.follow_ups() == 0
    assert _delivery(world).endswith(" · Saved")


def _claimed(world: BeadChangeHarness) -> bool:
    return any(
        claim.workspace_num == WORKSPACE_NUM
        for claim in get_claimed_workspaces(str(world.project_file))
    )


def _spare_from_sigkill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the monitor supervisor from killing a process group for good.

    Nothing survives a real SIGKILL on demand, so the supervisor's is dropped.
    What it then finds in the group is a process that really is running.
    """
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "import os, signal, sys\n"
        "if any(a.endswith('supervisor_bootstrap.py') for a in sys.orig_argv):\n"
        "    killpg = os.killpg\n"
        "    os.killpg = lambda pgid, signum: (\n"
        "        None if signum == signal.SIGKILL else killpg(pgid, signum))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(hooks))
