"""``sase reboot`` with every process real: the order, and every way out of it.

See :mod:`tests.fakey._reboot_command_harness` for what stands in for the reboot.
``tests/test_reboot_operation*.py`` and ``tests/test_reboot_rollback.py`` cover each
step alone, with every case.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import subprocess
import sys

import pytest

from sase.agent.hijack import ledger
from tests.fakey._bead_change_harness import git
from tests.fakey._reboot_command_harness import PlannedRebootHarness, RebootCommand

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/environ").exists(), reason="finds its processes in /proc"
)

_ARM = "sase.reboot.launch_hold:LaunchHold.arm"
_WAIT = "sase.reboot.operation:_Operation._sleep"
_BEGIN_PAUSING = "sase.reboot.operation:_Operation._begin_pausing"
_SETTLE = "sase.reboot._pause_stop:ensure_hijacked_settlement"
_ORDER = "sase.reboot.operation:_Operation._order"
_SEND = "sase.reboot.helper:_PipeHelper.order"
_CONTINUE = "sase.reboot.rollback:_continue_agents"
_CALLED_OFF = "Restart called off; all paused work is accounted for."


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[PlannedRebootHarness]:
    world = PlannedRebootHarness(tmp_path, monkeypatch)
    yield world
    world.close()


def _launch_working(world: PlannedRebootHarness, *names: str, **beads: str) -> None:
    """Start agents that work, as will whoever continues them."""
    # One after the other, because launches share the git config of the project.
    for name in names:
        world.keep_busy(name)
        world.keep_busy(f"{name}--1")
        options = f"{name}, bead={beads[name]}" if name in beads else name
        world.launch_prompts(f"%id({options})\nDo the work of {name}.")
        world.wait_until_working(name)


def _launch_waiting(world: PlannedRebootHarness, name: str) -> None:
    world.launch_prompts(f"%id:{name}\n%wait:anchor\nGo second.")
    world.wait_until_waiting(name)


def _edit(world: PlannedRebootHarness, name: str) -> Path:
    """Leave staged, unstaged and untracked work in the workspace of an agent."""
    root = Path(world.meta(name)["workspace_dir"])
    (root / "work").write_text("index")
    git(root, "add", "work")
    (root / "work").write_text("unstaged")
    (root / "notes").write_text("untracked")
    return root


def _assert_edited(root: Path) -> None:
    assert git(root, "show", ":work") == "index"
    assert (root / "work").read_text() == "unstaged"
    assert (root / "notes").read_text() == "untracked"


def _wait_until_saved(world: PlannedRebootHarness, name: str) -> None:
    world.wait_until(
        lambda: world.outcomes()[name][0] == "paused", f"{name} to be saved"
    )


def _assert_continued_once(world: PlannedRebootHarness, *names: str) -> None:
    """Check that each agent went on in its place, however often the job runs."""
    for name in names:
        world.wait_until_working(f"{name}--1")
    world.jobs("reboot_recovery", "reboot_recovery")
    for name in names:
        # The first turn gets a number of its own once there is a second one.
        original = f"{name}--0"
        before, after = world.meta(original), world.meta(f"{name}--1")
        for key in ("workspace_num", "workspace_dir", "model"):
            assert after[key] == before[key]
        assert world.outcomes()[name][0] == "back"
        assert world.model_turns().count(f"{name}--1") == 1
        assert world.alive_runners(original) == []
        assert len(world.runners(f"{name}--1")) == 1
        assert f"{name}--2" not in world.agents()


def test_a_planned_reboot_brings_everybody_back_once(
    world: PlannedRebootHarness,
) -> None:
    world.configure(limit=2)
    world.start_host()
    world.script(
        "builder",
        world.watches("echo half way; sleep 600", next_step="Report the build."),
    )
    world.launch_prompts("%id:builder\nBuild it.")
    world.wait_until_watching("builder")
    _launch_working(world, "writer")
    _launch_waiting(world, "waiter")
    world.keep_busy("queued")
    world.launch_prompts("%id:queued\nTake your turn.")
    world.wait_until_waiting("queued")
    waiting = {name: world.identity(name) for name in ("waiter", "queued")}
    place = world.wait_marker("queued")["slot_requested_at"]
    root = _edit(world, "writer")
    writer = world.meta("writer")["pid"]
    others = [world.meta(n)["pid"] for n in ("waiter", "queued", "builder--mon")]
    turns = world.model_turns()

    command = world.reboot()
    command.wait_for("[y/N]")
    assert world.restart_state() is None and world.helpers() == []
    command.press(b"y\n")
    command.wait_until(world.orders, "the order")

    # The helper is another process. This is what it found on the disk.
    (order,) = world.orders()
    record = order["record"]
    assert (record["kind"], record["state"]) == ("planned", "rebooting")
    row = record["agents"][str(world.turn_dir("writer"))]
    assert row["state"] == "paused" and row["hold"]["work_saved"]
    held = ledger.load_record(row["hold"]["hijack_id"])
    assert held and held["save_result"]["state"] == "verified"
    assert writer not in order["pids"] and set(others) <= set(order["pids"])
    assert writer in world.signaled_pids()
    assert not set(others) & world.signaled_pids()

    world.restart()
    command.process.wait()
    assert world.model_turns() == turns
    # Two others take the only slots before anybody is back.
    for name in ("first", "next"):
        world.keep_busy(name)
        world.launch_prompts(f"%id:{name}\nGo first.")
        world.wait_until_working(name)
    for _ in range(2):
        world.busy_tick()
    for name, before in waiting.items():
        world.assert_is_back(before)
        assert len(world.runners(name)) == 2
    assert world.wait_marker("queued")["slot_requested_at"] == place
    assert world.model_turns() == [*turns, "first", "next"]
    for name in ("first", "next", "queued"):
        world.let_finish(name)
    world.wait_until_done("first", "next", "queued", "builder--1")

    _assert_continued_once(world, "writer")
    _assert_edited(root)
    assert "A restart of this machine interrupted" in world.prompt_of("writer--1")
    prompt = world.prompt_of("builder--1")
    assert "The machine restarted while this command was running" in prompt
    assert world.outcomes()["builder--mon"] == ("back", "command_cut_off")
    new = world.model_turns()[len(turns) :]
    assert sorted(new) == ["builder--1", "first", "next", "queued", "writer--1"]
    assert world.outcomes()["waiter"][0] == "back" and not world.is_done("waiter")
    assert len(world.summaries()) == 1
    assert len(world.orders()) == 1
    world.assert_nothing_is_left()


def test_nothing_changes_before_authentication(world: PlannedRebootHarness) -> None:
    world.start_host()
    _launch_working(world, "writer")
    before, saved = world.identity("writer"), world.saved_restart()
    helper = "sase.reboot.helper:_PipeHelper"

    def refuse(command: RebootCommand) -> None:
        command.wait_for("[y/N]")
        command.press(b"n\n")
        command.ends_with(130)

    def hang_up(command: RebootCommand) -> None:
        command.wait_for("[y/N]")
        command.hang_up()
        command.process.wait()

    def kill(command: RebootCommand) -> None:
        command.wait_until_at(f"{helper}.wait_ready")
        assert len(world.helpers()) == 1
        command.kill()

    def fail(command: RebootCommand) -> None:
        command.ends_with(1)

    for start, end in (
        (lambda: world.reboot(), refuse),
        (lambda: world.reboot(), hang_up),
        (lambda: world.reboot("-y", stops=[f"{helper}.wait_ready"]), kill),
        (lambda: world.reboot("-y", status="denied"), fail),
        (lambda: world.reboot("-y", status="denied", terminal=False), fail),
        (lambda: world.reboot("-n"), lambda command: command.ends_with(0)),
    ):
        end(start())
        world.wait_until(lambda: not world.helpers(), "the helper to end")
        assert world.saved_restart() == saved
        assert world.launch_holds() == [] and world.signaled_pids() == set()
    world.tick()
    assert world.identity("writer") == before
    assert len(world.alive_runners("writer")) == 1
    assert world.model_turns() == ["writer"] and world.orders() == []
    world.assert_nothing_is_left()


def test_an_attempt_to_get_root_is_noticed(world: PlannedRebootHarness) -> None:
    """The other tests rely on that to say that there was none."""
    attempt = "import subprocess; subprocess.run(['/nonexistent/sudo', 'true'])"
    done = subprocess.run(
        [sys.executable, "-c", attempt], env=world.person_env(), capture_output=True
    )
    assert b"FileNotFoundError" in done.stderr
    (command,) = world.privileged_commands()
    assert command.endswith("/nonexistent/sudo true")


def _assert_is_owned(world: PlannedRebootHarness) -> None:
    """Check that neither the job nor another command takes a restart over."""
    saved = world.saved_restart()
    world.jobs("reboot_recovery", "reboot_recovery")
    assert "already active" in world.reboot("-y").ends_with(1)
    assert world.saved_restart() == saved


@pytest.mark.parametrize(
    "point", [_ARM, _WAIT, _BEGIN_PAUSING], ids=["unheld", "waiting", "held"]
)
def test_a_command_killed_before_any_pause_leaves_everybody_alone(
    world: PlannedRebootHarness, point: str
) -> None:
    world.start_host()
    _launch_working(world, "writer")
    _launch_waiting(world, "waiter")
    before = [world.identity(name) for name in ("writer", "waiter")]
    options = ("-w", "1h") if point == _WAIT else ()
    command = world.reboot("-y", *options, stops=[point])
    command.wait_until_at(point)
    assert world.restart_state() == "preparing"
    assert len(world.launch_holds()) == (point != _ARM)
    _assert_is_owned(world)

    command.kill()
    world.jobs("reboot_recovery", "reboot_recovery")
    world.tick()

    assert world.restart_state() == "canceled"
    assert [world.identity(name) for name in ("writer", "waiter")] == before
    assert world.signaled_pids() == set() and world.model_turns() == ["writer"]
    for name in ("writer", "waiter"):
        assert len(world.runners(name)) == len(world.alive_runners(name)) == 1
    assert world.orders() == []
    world.assert_nothing_is_left()


@pytest.mark.parametrize(
    "point",
    [_SETTLE, _ORDER, _SEND, _CONTINUE],
    ids=["pause", "saved", "order", "undo"],
)
def test_a_killed_command_is_undone_by_the_job(
    world: PlannedRebootHarness, point: str
) -> None:
    world.start_host()
    _launch_working(world, "writer", "second")
    _launch_waiting(world, "waiter")
    waiter = world.identity("waiter")
    root = _edit(world, "writer")
    command = world.reboot(
        "-y",
        stops={_ORDER: None, _CONTINUE: None}
        if point == _CONTINUE
        else {point: "second" if point == _SETTLE else None},
    )
    if point == _CONTINUE:
        command.wait_until_at(_ORDER)
        command.press(b"\x03")
        command.go_on(_ORDER)
    command.wait_until_at(point)
    _wait_until_saved(world, "writer")
    states = {_SETTLE: "pausing", _ORDER: "pausing", _SEND: "rebooting"}
    assert world.restart_state() == states.get(point, "canceling")
    expected = "pausing" if point == _SETTLE else "paused"
    assert world.outcomes()["second"][0] == expected
    _assert_is_owned(world)

    command.kill()
    world.wait_until(lambda: not world.helpers(), "the helper to end")
    if point == _SEND:
        # As far as anybody can tell, the machine may be going down.
        world.jobs("reboot_recovery", "reboot_recovery")
        assert world.restart_state() == "rebooting"
        assert world.model_turns() == ["writer", "second"]
        world.let_hours_pass(1)
    world.jobs("reboot_recovery", "reboot_recovery")

    _assert_continued_once(world, "writer", "second")
    _assert_edited(root)
    assert "has not restarted" in world.prompt_of("writer--1")
    assert world.restart_state() == "canceled"
    assert world.identity("waiter") == waiter
    assert len(world.alive_runners("waiter")) == len(world.runners("waiter")) == 1
    assert world.meta("waiter")["pid"] not in world.signaled_pids()
    assert world.orders() == []
    world.assert_nothing_is_left()


@pytest.mark.parametrize("hang_up", [False, True], ids=["escape", "hang-up"])
def test_a_person_calls_it_off_while_agents_are_paused(
    world: PlannedRebootHarness, hang_up: bool
) -> None:
    world.start_host()
    _launch_working(world, "writer")
    command = world.reboot("-y", stops={_ARM: None, _SETTLE: "late"})
    command.wait_until_at(_ARM)
    # It has looked around already, and nothing holds this one back yet.
    _launch_working(world, "late")
    command.go_on(_ARM)
    command.wait_until_at(_SETTLE)
    _wait_until_saved(world, "writer")
    assert "Local work changed since preview:\n  late" in command.shown()
    world.launch_prompts("%id:later\nDo it later.")
    world.wait_until_waiting("later")

    if hang_up:
        command.hang_up()
    else:
        command.press(b"\x1b")
    job = world.start_job("reboot_recovery")
    command.go_on(_SETTLE)
    if hang_up:
        command.process.wait()
    else:
        assert _CALLED_OFF in command.ends_with(130)
    job.communicate()

    world.jobs("reboot_recovery", "reboot_recovery")
    _assert_continued_once(world, "writer", "late")
    world.wait_until_done("later")
    assert sorted(world.model_turns()) == sorted(
        ["writer", "late", "writer--1", "late--1", "later"]
    )
    assert world.restart_state() == "canceled" and world.orders() == []
    world.assert_nothing_is_left()


@pytest.mark.parametrize("way", ["refused", "ignored", "helper-lost"])
def test_a_reboot_that_does_not_happen_continues_everybody(
    world: PlannedRebootHarness, way: str
) -> None:
    world.start_host()
    _launch_working(world, "writer")
    root = _edit(world, "writer")
    if way == "helper-lost":
        command = world.reboot("-y", stops=[_ORDER])
        command.wait_until_at(_ORDER)
        world.kill_helper()
        command.go_on(_ORDER)
        reason = "The reboot helper ended early."
    elif way == "refused":
        command = world.reboot("-y", status=1)
        reason = "The reboot was refused."
    else:
        command = world.reboot("-y", shutdown_seconds=1)
        reason = "The machine did not restart."
    shown = command.ends_with(1)

    assert f"Reboot failed: {reason}" in shown and _CALLED_OFF in shown
    _assert_continued_once(world, "writer")
    _assert_edited(root)
    assert len(world.orders()) == (way != "helper-lost")
    assert world.state()["record"]["note"] == reason
    world.assert_nothing_is_left()


def test_whoever_is_stopped_or_held_stays_down(world: PlannedRebootHarness) -> None:
    world.start_host()
    _launch_working(world, "earlier")
    world.restart(power_cut=True)
    world.tick()
    assert world.outcomes() == {"earlier": ("held", "working")}
    (earlier,) = ledger.list_active_records()
    claim = world.claims()[world.turn_dir("earlier").name]
    world.person("agent", "hold", "create", "-n", "nobody", "-T", "1h")
    holds = world.launch_holds()
    assert len(holds) == 1
    _launch_working(world, "writer", "canceled", "stopped", canceled=world.bead)

    command = world.reboot("-y", stops=[_ORDER])
    command.wait_until_at(_ORDER)
    world.cancel_elsewhere(world.bead)
    world.person("agent", "recover", "stopped", "--action", "dismiss")
    command.press(b"\x1b")
    command.go_on(_ORDER)
    command.process.wait()
    for _ in range(2):
        world.busy_tick()

    _assert_continued_once(world, "writer")
    assert world.outcomes()["canceled"] == ("left_alone", "bead_canceled")
    assert world.outcomes()["stopped"] == ("left_alone", "hold_dismissed")
    assert sorted(world.model_turns()) == sorted(
        ["earlier", "writer", "canceled", "stopped", "writer--1"]
    )
    assert world.launch_holds() == holds
    assert ledger.load_record(earlier["hijack_id"]) == earlier
    assert world.claims()[world.turn_dir("earlier").name] == claim
    world.assert_nothing_is_left()
    # Its hold is as good as before.
    world.person("reboot", "resume", "earlier")
    world.wait_until_working("earlier--1")


@pytest.mark.parametrize("proceed", [False, True], ids=["canceled", "accepted"])
def test_a_failed_save_waits_for_a_person(
    world: PlannedRebootHarness, proceed: bool
) -> None:
    world.configure(opt_in=True)
    world.start_host()
    _launch_working(world, "writer")
    root = _edit(world, "writer")
    # Nobody can answer without a terminal, and -y is not an answer.
    command = world.reboot("-y", terminal=proceed, cannot_save=True)
    if proceed:
        command.wait_for("[p] proceed")
        assert world.orders() == []
        command.press(b"p\n")
        command.wait_until(world.orders, "the order")
        (order,) = world.orders()
        (row,) = order["record"]["agents"].values()
        assert row["state"] == "paused" and not row["hold"]["work_saved"]
        world.restart()
        command.process.wait()
    else:
        shown = command.ends_with(130)
        assert "writer — could not be saved" in shown
        assert world.orders() == []
    for _ in range(2):
        world.busy_tick()

    assert world.model_turns() == ["writer"]
    (agent,) = json.loads(world.person("reboot", "status", "-j").stdout)["agents"]
    assert agent["save_state"] == "failed" and "disk is full" in agent["save_reason"]
    assert agent["command"] == "sase reboot resume writer"
    assert world.claims()[world.turn_dir("writer").name].pinned
    world.assert_nothing_is_left()

    world.person("reboot", "resume", "writer")
    _assert_continued_once(world, "writer")
    _assert_edited(root)


def test_a_commit_ends_before_the_reboot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = PlannedRebootHarness(tmp_path, monkeypatch, commits=True)
    try:
        world.start_host()
        world.script(
            "finisher",
            "echo draft > work.txt",
            "cat > .git/hooks/pre-push <<'EOF'",
            "#!/bin/sh",
            world.hold("pushing", "pushed"),
            "EOF",
            "chmod +x .git/hooks/pre-push",
            world.declare()["run"],
        )
        world.launch_prompts("%id:finisher\nSave the draft.")
        world.wait_until((world.turns / "pushing").exists, "the push")
        finisher = world.meta("finisher")["pid"]
        command = world.reboot("-y")
        command.wait_for("finishing agent (committing: finisher)")
        world.tick()
        assert world.restart_state() == "preparing" and world.orders() == []
        assert world.alive_runners("finisher") == [finisher]
        world.release("pushed")
        command.wait_until(world.orders, "the order")

        (order,) = world.orders()
        assert str(world.turn_dir("finisher")) in order["done"]
        assert finisher not in order["pids"]
        assert any(
            notice.get("sender") == "user-agent"
            and notice.get("action_data", {}).get("agent_name") == "finisher"
            for notice in order["notices"]
        ), order["notices"]
        assert world.commits() == 1
        assert finisher not in world.signaled_pids()
        world.restart()
        command.process.wait()
        world.busy_tick()
        assert world.model_turns() == ["finisher"] and world.commits() == 1
        assert ledger.list_active_records() == []
        world.assert_nothing_is_left()
    finally:
        world.close()


def test_a_monitor_commit_ends_before_the_reboot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = PlannedRebootHarness(tmp_path, monkeypatch, commits=True)
    try:
        world.start_host()
        world.script(
            "verifier",
            "echo draft > work.txt",
            "cat > .git/hooks/pre-push <<'EOF'",
            "#!/bin/sh",
            world.hold("pushing", "pushed"),
            "EOF",
            "chmod +x .git/hooks/pre-push",
            world.prepare("keep")["run"],
        )
        world.launch_prompts("%id:verifier\nVerify and save the draft.")
        world.wait_until((world.turns / "checking").exists, "the check")
        world.release("checked")
        world.wait_until((world.turns / "pushing").exists, "the push")
        monitor = world.meta("verifier--mon")["pid"]

        command = world.reboot("-y")
        command.wait_for("finishing agent (committing: verifier--mon)")
        world.tick()
        assert world.restart_state() == "preparing" and world.orders() == []

        world.release("pushed")
        command.wait_until(world.orders, "the order")

        (order,) = world.orders()
        assert str(world.turn_dir("verifier--mon")) in order["done"]
        assert monitor not in order["pids"]
        assert world.commits() == 1
        assert monitor not in world.signaled_pids()

        world.restart()
        command.process.wait()
        world.busy_tick()
        assert world.model_turns() == ["verifier"] and world.commits() == 1
        assert ledger.list_active_records() == []
        world.assert_nothing_is_left()
    finally:
        world.close()
