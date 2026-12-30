"""Terminal interaction, cancellation, exit codes, and no-bypass tests for sase reboot."""

from __future__ import annotations

import io
import os
import pty
import select
import signal
import subprocess
import sys
import termios
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent.hijack import ledger
from sase.main._reboot_terminal import TerminalRebootUI
from sase.main.parser import create_parser
from sase.main.reboot_handler import handle_reboot_command
from sase.reboot import operation, recovery, successor
from sase.reboot.helper import RebootHelperError
from sase.reboot.operation import _RebootDeps
from sase.reboot.operation_models import (
    Choice,
    Outcome,
    Question,
    RebootResult,
    Topic,
)
from sase.reboot.preview_models import PreviewRow
from sase.reboot.readiness import Readiness
from sase.reboot.returns import ReturnResult
from sase.reboot.rollback import Rollback
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests._reboot_helpers import Machine, write_json
from tests._reboot_operation_helpers import Helper, World, other
from tests.test_reboot_preview import Service
from tests.test_reboot_successor import Paused, _same_boot
from tests.workspace_provider.test_rescue._helpers import redirect_state


_CONFIRM = b"Restart athena? [y/N] "


@contextmanager
def _pty_pair() -> Iterator[tuple[int, int, str]]:
    master, slave = pty.openpty()
    try:
        yield master, slave, os.ttyname(slave)
    finally:
        for fd in (slave, master):
            try:
                os.close(fd)
            except OSError:
                pass


def _read_available(fd: int, *, timeout: float = 1.0) -> bytes:
    buf = b""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        ready, _, _ = select.select([fd], [], [], min(remaining, 0.05))
        if not ready:
            if buf:
                break
            continue
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
    return buf


def _read_until(
    fd: int, needle: bytes, *, ended: Callable[[], bool] = lambda: False
) -> bytes:
    buf = b""
    deadline = time.monotonic() + LOAD_TOLERANT_TIMEOUT
    while time.monotonic() < deadline:
        is_last = ended()
        ready, _, _ = select.select([fd], [], [], 0.05)
        if not ready:
            if is_last:
                break
            continue
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        if needle in buf:
            return buf
    raise AssertionError(f"{needle!r} never came; got {buf!r}")


class _Person:
    """Whoever sits at the terminal while a command runs."""

    def __init__(self, master: int) -> None:
        self._master = master
        self._has_ended = threading.Event()
        self.seen: list[bytes] = []

    def wait_for(self, prompt: bytes) -> None:
        self.seen.append(
            _read_until(self._master, prompt, ended=self._has_ended.is_set)
        )

    def press(self, keys: bytes) -> None:
        os.write(self._master, keys)

    def hang_up(self) -> None:
        """Close the terminal, but keep its number, so nothing else gets that."""
        null = os.open(os.devnull, os.O_RDWR)
        os.dup2(null, self._master)
        os.close(null)


@contextmanager
def _person(master: int, act: Callable[[_Person], object]) -> Iterator[_Person]:
    """Let a person *act* in a thread while the block runs.

    A prompt waits for its answer forever. If the person fails, the terminal
    hangs up, so that the prompt ends, and the test fails with the reason.
    """
    person = _Person(master)
    problems: list[BaseException] = []

    def run() -> None:
        try:
            act(person)
        except BaseException as problem:  # noqa: BLE001 - raised in the test below.
            problems.append(problem)
            person.hang_up()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield person
    finally:
        person._has_ended.set()
        thread.join(timeout=LOAD_TOLERANT_TIMEOUT)
        if problems:
            raise AssertionError("the person at the terminal failed") from problems[0]
        assert not thread.is_alive(), "the person at the terminal never got done"


def _answers(prompt: bytes, keys: bytes) -> Callable[[_Person], None]:
    def act(person: _Person) -> None:
        person.wait_for(prompt)
        person.press(keys)

    return act


def _deps_for(world: World) -> _RebootDeps:
    return _RebootDeps(
        start_helper=world.helpers,
        preview=world.preview,
        check=world.check,
        inventory=world.inventory,
        monotonic=world.monotonic,
        sleep=world.sleep,
    )


def _cli(
    *args: str,
    world: World | None = None,
    tty_path: str = "/nonexistent/tty",
    full: bool = False,
) -> int:
    parser = create_parser(only=None if full else "reboot")
    parsed = parser.parse_args(["reboot", *args])
    if world is None:
        return handle_reboot_command(parsed, tty_path=tty_path)
    return handle_reboot_command(
        parsed,
        store=world.machine.store,
        deps=_deps_for(world),
        tty_path=tty_path,
    )


def _signal_snapshot() -> dict[int, Any]:
    sigs = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGHUP"):
        sigs.append(signal.SIGHUP)
    return {sig: signal.getsignal(sig) for sig in sigs}


@pytest.fixture
def empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    redirect_state(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.restart("a")
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    return World(machine)


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paused:
    paused = _same_boot(tmp_path, monkeypatch)
    monkeypatch.setattr(
        successor, "RecoveryDeps", lambda: replace(paused.txn.deps(), load_subject=None)
    )
    create = ledger.create_record

    def note_id(record: dict[str, Any]) -> dict[str, Any]:
        paused.txn.hijack_id = record["hijack_id"]
        return create(record)

    monkeypatch.setattr(ledger, "create_record", note_id)
    return paused


@pytest.fixture
def world(work: Paused) -> World:
    return World(work.machine)


def _reboots(world: World) -> None:
    world.on_order = lambda: world.machine.boot("b", after=30)


# --- Confirmation & terminal isolation --------------------------------------


@pytest.mark.parametrize("reply", [b"y\n", b"Y\n", b"x\x7fy\n"])
def test_affirmative_y_confirms_and_renders_progress(
    work: Paused,
    world: World,
    reply: bytes,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _reboots(world)
    signals_before = _signal_snapshot()
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        with _person(master, _answers(_CONFIRM, reply)):
            code = _cli(world=world, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert _signal_snapshot() == signals_before
    assert code == 0
    out = capsys.readouterr().out
    assert "Restart preview for athena" in out
    assert "Authenticating with sudo" in out
    assert "Pausing 1 working agent" in out
    assert "Saved 1/1: acme--3" in out
    assert "Reboot ordered" in out
    assert world.helper.orders == 1


@pytest.mark.parametrize("reply", [b"\n", b"n\n", b"no\n", b"yes\n", b"ok\n", b"\x04"])
def test_non_y_replies_decline_without_effects(
    work: Paused,
    world: World,
    reply: bytes,
) -> None:
    before = work.machine.store.path.read_bytes()
    signals_before = _signal_snapshot()
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        with _person(master, _answers(_CONFIRM, reply)):
            code = _cli(world=world, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert _signal_snapshot() == signals_before
    assert code == 130
    assert work.machine.store.path.read_bytes() == before
    assert "helper" not in world.log and world.helper.orders == 0


@pytest.mark.parametrize("cancel_key", [b"\x1b", b"\x03"])
def test_esc_and_ctrl_c_cancel_at_confirmation(
    work: Paused,
    world: World,
    cancel_key: bytes,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = work.machine.store.path.read_bytes()
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        with _person(master, _answers(_CONFIRM, cancel_key)):
            code = _cli(world=world, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert code == 130
    assert "canceled" in capsys.readouterr().err.lower()
    assert work.machine.store.path.read_bytes() == before
    assert "helper" not in world.log


def test_piped_stdin_is_never_consumed_as_confirmation(
    work: Paused,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_stdin = io.StringIO("y\n")
    monkeypatch.setattr(sys, "stdin", fake_stdin)
    # Without a controlling terminal, piped "y\n" must not confirm.
    assert _cli(world=world, tty_path="/nonexistent/tty") == 130
    assert fake_stdin.tell() == 0
    assert "helper" not in world.log

    # Even with a controlling terminal, piped stdin is ignored and /dev/tty decides.
    with _pty_pair() as (master, _slave, slave_name):
        with _person(master, _answers(_CONFIRM, b"n\n")):
            code = _cli(world=world, tty_path=slave_name)
    assert code == 130
    assert fake_stdin.tell() == 0
    assert "helper" not in world.log


def test_noninteractive_requires_deliberate_yes_and_still_cancels_on_questions(
    empty: World,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Bare reboot without terminal declines cleanly.
    assert _cli(world=empty, tty_path="/nonexistent/tty") == 130
    assert "-y/--yes" in capsys.readouterr().err
    assert "helper" not in empty.log

    # Deliberate -y reaches authentication and succeeds when nothing asks.
    _reboots(empty)
    assert _cli("-y", world=empty, tty_path="/nonexistent/tty") == 0
    assert empty.helper.orders == 1

    # With -y and no terminal, a late risk after auth cannot be answered and cancels.
    empty.machine.store.observe_boot()
    recovery.recover(empty.machine.store, seconds=5)
    second = World(empty.machine)
    second.on_authentication = lambda: second.others.append(other("late-risk", "risk"))
    assert _cli("-y", world=second, tty_path="/nonexistent/tty") == 130
    assert "late-risk" in capsys.readouterr().err
    assert second.helper.orders == 0
    record = second.machine.state().record
    assert second.record_state() == "canceled"
    assert record and second.machine.store.has_seen(record["restart_id"])


def test_dry_run_with_action_flags_never_invokes_operation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    Service(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.boot("test")
    monkeypatch.setattr(
        "sase.main.reboot_handler.run_reboot",
        lambda *a, **kw: pytest.fail("dry-run must not call run_reboot"),
    )
    assert _cli("-n", "-y", "-w", "30m") == 0
    assert "Restart preview for athena" in capsys.readouterr().out
    assert not machine.store.path.exists()


# --- Exclusive sudo handoff & aborted authentication ------------------------


def test_authentication_gives_sudo_exclusive_terminal_and_restores_termios(
    empty: World,
) -> None:
    _reboots(empty)
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        password_seen: list[bytes] = []

        class _SudoLikeHelper(Helper):
            def wait_ready(self, cancelled: Callable[[], bool] | None = None) -> None:
                # Terminal must be back in original canonical/echo mode for sudo.
                assert termios.tcgetattr(slave) == termios_before
                os.write(master, b"hunter2\n")
                # Polling canceled() during authentication must NOT steal sudo's input.
                assert cancelled is not None
                assert not cancelled()
                assert not cancelled()
                password_seen.append(os.read(slave, 64))

        empty.helper = _SudoLikeHelper(empty)
        code = _cli("-y", world=empty, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert code == 0
    assert password_seen == [b"hunter2\n"]


def test_aborted_sudo_restores_echo_and_honors_sigint_as_cancel(
    work: Paused,
    world: World,
) -> None:
    before = work.machine.store.path.read_bytes()
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)

        def fail_with_echo_off() -> None:
            # Simulate sudo turning ECHO off before dying on bad password.
            attrs = termios.tcgetattr(slave)
            attrs[3] &= ~termios.ECHO
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
            raise RebootHelperError("Reboot authentication failed.")

        world.on_authentication = fail_with_echo_off
        assert _cli("-y", world=world, tty_path=slave_name) == 1
        assert termios.tcgetattr(slave) == termios_before
        assert work.machine.store.path.read_bytes() == before

        # Ctrl-C during sudo turns aborted authentication into Outcome.CANCELED (130).
        def sigint_during_sudo() -> None:
            attrs = termios.tcgetattr(slave)
            attrs[3] &= ~termios.ECHO
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
            os.kill(os.getpid(), signal.SIGINT)
            raise RebootHelperError("Reboot authentication failed.")

        world.on_authentication = sigint_during_sudo
        assert _cli("-y", world=world, tty_path=slave_name) == 130
        assert termios.tcgetattr(slave) == termios_before
        assert work.machine.store.path.read_bytes() == before


# --- Keypress & signal cancellation during waits, pauses, and after order ---


def test_esc_cancels_during_wait_and_arrow_key_does_not(
    empty: World,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty.others = [other("worker", "working")]
    empty.at[40] = empty.others.clear
    _reboots(empty)
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        # Send an arrow-key escape sequence during the wait: must NOT cancel.
        empty.at[5] = lambda: os.write(master, b"\x1b[A")
        code = _cli("-y", "-w", "5m", world=empty, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert code == 0
    assert "Waiting for 1 working agent" in capsys.readouterr().out

    # Now press standalone Esc during the wait: must cancel and roll back.
    empty.machine.store.observe_boot()
    recovery.recover(empty.machine.store, seconds=5)
    second = World(empty.machine)
    second.others = [other("worker", "working")]
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        second.at[5] = lambda: os.write(master, b"\x1b")
        code = _cli("-y", "-w", "5m", world=second, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert code == 130
    assert second.record_state() == "canceled"
    assert second.helper.orders == 0


def test_esc_cancels_during_parallel_pause_and_continues_work(
    work: Paused,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered, release = threading.Event(), threading.Event()
    real_pause = operation.pause_turn

    def slow_pause(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(timeout=10)
        return real_pause(*args, **kwargs)

    monkeypatch.setattr(operation, "pause_turn", slow_pause)
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)

        def send_esc(person: _Person) -> None:
            assert entered.wait(timeout=10)
            person.press(b"\x1b")
            # Release after giving the main loop a tick to observe Esc and disarm.
            threading.Timer(0.25, release.set).start()

        with _person(master, send_esc):
            code = _cli("-y", world=world, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert code == 130
    assert world.record_state() == "canceled"
    assert world.helper.orders == 0
    assert work.row()["state"] == "back" and len(work.txn.provider_calls) == 1


def test_sigint_and_sighup_after_order_do_not_cancel(
    work: Paused,
    world: World,
) -> None:
    signals_before = _signal_snapshot()
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        termios_after_order: list[Any] = []

        def during_shutdown() -> None:
            termios_after_order.append(termios.tcgetattr(slave))
            os.kill(os.getpid(), signal.SIGINT)
            if hasattr(signal, "SIGHUP"):
                os.kill(os.getpid(), signal.SIGHUP)
            world.machine.boot("b", after=1)

        world.on_order = lambda: world.at.update({world.clock + 1: during_shutdown})
        code = _cli("-y", world=world, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert _signal_snapshot() == signals_before
    assert code == 0
    assert termios_after_order == [termios_before]
    assert world.record_state() == "rebooting" and not work.txn.provider_calls


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_termination_signals_before_order_roll_back_and_restore_handlers(
    work: Paused,
    world: World,
    sig: signal.Signals,
) -> None:
    signals_before = _signal_snapshot()
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        world.at[2] = lambda: os.kill(os.getpid(), sig)
        with pytest.raises(SystemExit) as exited:
            _cli("-y", "-w", "1m", world=world, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert _signal_snapshot() == signals_before
    assert exited.value.code == 128 + int(sig)
    assert world.record_state() == "canceled"
    assert not world.helper.alive and world.helper.orders == 0


def test_sigterm_after_order_leaves_record_rebooting_and_restores_handlers(
    work: Paused,
    world: World,
) -> None:
    signals_before = _signal_snapshot()
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        world.on_order = lambda: world.at.update(
            {world.clock + 1: lambda: os.kill(os.getpid(), signal.SIGTERM)}
        )
        with pytest.raises(SystemExit) as exited:
            _cli("-y", world=world, tty_path=slave_name)
        assert termios.tcgetattr(slave) == termios_before
    assert _signal_snapshot() == signals_before
    assert exited.value.code == 128 + int(signal.SIGTERM)
    assert world.record_state() == "rebooting" and world.helper.alive


# --- Interactive exception questions (choose) -------------------------------


@pytest.mark.parametrize(
    ("topic", "choices", "typed", "expected"),
    [
        (
            Topic.FINISHERS,
            (Choice.RETRY, Choice.PROCEED, Choice.CANCEL),
            b"w\n",
            Choice.RETRY,
        ),
        (
            Topic.FINISHERS,
            (Choice.RETRY, Choice.PROCEED, Choice.CANCEL),
            b"z\np\n",
            Choice.PROCEED,
        ),
        (Topic.RISKS, (Choice.PROCEED, Choice.CANCEL), b"r\np\n", Choice.PROCEED),
        (Topic.RISKS, (Choice.PROCEED, Choice.CANCEL), b"\n", Choice.CANCEL),
        (
            Topic.FAILURES,
            (Choice.RETRY, Choice.PROCEED, Choice.CANCEL),
            b"r\n",
            Choice.RETRY,
        ),
        (Topic.CHURN, (Choice.RETRY, Choice.CANCEL), b"p\nr\n", Choice.RETRY),
        (Topic.CHURN, (Choice.RETRY, Choice.CANCEL), b"\x1b", Choice.CANCEL),
    ],
)
def test_choose_handles_all_topics_invalid_inputs_and_cancel(
    topic: Topic,
    choices: tuple[Choice, ...],
    typed: bytes,
    expected: Choice,
) -> None:
    question = Question(
        topic=topic,
        rows=(PreviewRow("poet", "needs_user", "snapshot failed"),),
        choices=choices,
    )
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        with TerminalRebootUI(tty_path=slave_name) as ui:
            with _person(master, _answers(b"Choice (", typed)) as person:
                # The operation asks this all the time, and it must not take the keys.
                got = ui.choose(question, ui.canceled)
            person.seen.append(_read_available(master, timeout=0.2))
        assert termios.tcgetattr(slave) == termios_before
    assert got is expected
    rendered = b"".join(person.seen)
    assert b"poet" in rendered and b"snapshot failed" in rendered


def test_choose_returns_cancel_promptly_when_ended_turns_true() -> None:
    question = Question(
        topic=Topic.RISKS,
        rows=(PreviewRow("late", "needs_user", "no workspace"),),
        choices=(Choice.PROCEED, Choice.CANCEL),
    )
    stop = threading.Event()

    def end_soon(person: _Person) -> None:
        person.wait_for(b"Choice (")
        stop.set()

    with _pty_pair() as (master, _slave, slave_name):
        with TerminalRebootUI(tty_path=slave_name) as ui, _person(master, end_soon):
            got = ui.choose(question, stop.is_set)
    assert got is Choice.CANCEL


def test_a_prompt_nobody_answers_ends_and_fails_its_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "LOAD_TOLERANT_TIMEOUT", 0.3)
    question = Question(Topic.CHURN, (), (Choice.RETRY, Choice.CANCEL))
    got: list[Choice] = []
    with _pty_pair() as (master, _slave, slave_name):
        with TerminalRebootUI(tty_path=slave_name) as ui:
            with pytest.raises(AssertionError, match="person") as failed:
                with _person(master, _answers(b"Another prompt", b"r\n")):
                    got.append(ui.choose(question, ui.canceled))
    assert "never came" in str(failed.value.__cause__)
    assert got == [Choice.CANCEL]


# --- Partial recovery and privacy -------------------------------------------


def test_partial_recovery_exits_3_and_never_leaks_private_paths(
    work: Paused,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Make provider offline during rollback so cancellation stays unsettled.
    with _pty_pair() as (master, slave, slave_name):
        entered, release = threading.Event(), threading.Event()
        real_pause = operation.pause_turn

        def slow_pause(*args: Any, **kwargs: Any) -> Any:
            result = real_pause(*args, **kwargs)
            entered.set()
            assert release.wait(timeout=10)
            return result

        monkeypatch.setattr(operation, "pause_turn", slow_pause)
        monkeypatch.setattr(Readiness, "of_provider", lambda *a: "claude is offline")

        def send_esc(person: _Person) -> None:
            assert entered.wait(timeout=10)
            person.press(b"\x1b")
            threading.Timer(0.25, release.set).start()

        with _person(master, send_esc):
            code = _cli("-y", world=world, tty_path=slave_name)
    assert code == 3
    err = capsys.readouterr().err
    assert not world.machine.store.seen_path.exists()
    assert "Recovery is incomplete" in err
    assert "claude is offline" in err
    assert "sase reboot status" in err
    assert work.key not in err

    # Direct render_result with warnings containing a private path never leaks it.
    with TerminalRebootUI(tty_path="/nonexistent/tty") as ui:
        ui.render_result(
            RebootResult(
                Outcome.FAILED,
                "The machine did not restart.",
                started=True,
                rollback=Rollback(
                    finished=False,
                    results=[ReturnResult("/secret/turn/dir", "deferred", "offline")],
                    waiting={"/secret/turn/dir": "offline"},
                    warnings=["cannot continue /secret/turn/dir: secret_token=abc"],
                ),
            )
        )
    err = capsys.readouterr().err
    assert "sase reboot status" in err
    assert "/secret/turn/dir" not in err and "secret_token" not in err


# --- No bypass inside agents or monitors ------------------------------------


@pytest.mark.parametrize(
    "marker", ["SASE_AGENT", "SASE_AGENT_NAME", "SASE_MONITOR_ID", "SASE_ARTIFACTS_DIR"]
)
def test_agent_and_monitor_refusal_has_no_bypass_even_with_yes(
    marker: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    service = Service(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.boot("test")
    write_json(tmp_path / "agent_meta.json", {"name": "private"})
    monkeypatch.setenv(marker, str(tmp_path))
    monkeypatch.setenv("SASE_SERVICE_ALLOW_LIFECYCLE_IN_TESTS", "1")
    monkeypatch.setattr(
        "sase.reboot.helper.start_reboot_helper",
        lambda: pytest.fail("sudo must never start"),
    )
    assert _cli("-y", "-w", "5m") == 1
    out = capsys.readouterr().out
    assert "/sase_gate" in out and "private" not in out
    assert not service.calls
    assert not machine.store.path.exists()
    # status stays independent.
    assert _cli("status") == 0


# --- Real subprocess PTY & detached-session proofs --------------------------


def test_real_subprocess_pty_ignores_piped_stdin_and_restores_termios() -> None:
    script = """
import fcntl, os, sys, termios
from sase.main.parser import create_parser
from sase.main.reboot_handler import handle_reboot_command
from sase.reboot.operation import _RebootDeps
from sase.reboot.preview_models import RebootPreview

tty_slave = os.environ.get("TEST_CTTY_SLAVE")
if tty_slave:
    fd = os.open(tty_slave, os.O_RDWR)
    fcntl.ioctl(fd, termios.TIOCSCTTY, 0)
    os.close(fd)

def fake_preview(store):
    return RebootPreview("box", "boot1", (), True, (), (), True)

def fail_helper():
    raise AssertionError("helper must not run")

deps = _RebootDeps(preview=fake_preview, start_helper=fail_helper)
parser = create_parser(only="reboot")
code = handle_reboot_command(parser.parse_args(["reboot"]), deps=deps)
sys.exit(code)
"""
    # 1. Detached subprocess (no /dev/tty) with piped "y\n": declines with 130.
    detached = subprocess.run(
        [sys.executable, "-c", script],
        input="y\n",
        text=True,
        capture_output=True,
        start_new_session=True,
        check=False,
    )
    assert detached.returncode == 130, detached.stderr
    assert "No controlling terminal" in detached.stderr

    # 2. Subprocess with a real controlling /dev/tty AND piped stdin="y\n":
    #    piped stdin must NOT confirm; typing "n\n" on the PTY declines (130)
    #    and leaves termios restored.
    with _pty_pair() as (master, slave, slave_name):
        termios_before = termios.tcgetattr(slave)
        env = {**os.environ, "TEST_CTTY_SLAVE": slave_name}
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=subprocess.PIPE,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            env=env,
        )
        assert proc.stdin is not None
        proc.stdin.write(b"y\n")
        proc.stdin.close()
        try:
            _read_until(master, b"Restart box? [y/N] ")
            os.write(master, b"n\n")
            _read_available(master, timeout=1.0)
            assert proc.wait(timeout=15.0) == 130
            assert termios.tcgetattr(slave)[3] == termios_before[3]
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)
