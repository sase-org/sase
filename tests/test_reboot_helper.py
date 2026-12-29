"""Exercise the control pipes with an unprivileged child and a file recorder."""

from __future__ import annotations

import inspect
import io
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NoReturn

import pytest

from sase.agent.identity import agent_marker_present
from sase.reboot import helper
from sase.reboot.helper import RebootHelperError, start_reboot_helper

# Only the protocol runs in test children. No sudo, reboot executable or
# production command line ever goes to Popen.
_RECORDER = (
    helper._WAIT_FOR_GO
    + """
with open(sys.argv[1], "ab") as record:
    record.write(b"ordered\\n")
"""
)


def _child(program: str, record: Path) -> list[str]:
    return [sys.executable, "-I", "-S", "-c", program, str(record)]


@contextmanager
def _peer(
    record: Path,
    program: str = _RECORDER,
    *,
    terminal: io.FileIO | None = None,
    pass_fds: tuple[int, ...] = (),
) -> Iterator[tuple[helper._PipeHelper, subprocess.Popen[bytes]]]:
    process = subprocess.Popen(
        _child(program, record),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        bufsize=0,
        pass_fds=pass_fds,
    )
    with closing(helper._PipeHelper(process, terminal)) as peer:
        yield peer, process
    assert process.returncode is not None


@pytest.mark.parametrize(
    "frame",
    [b"", b"g", b"go", b"go\r\n", b"GO\n", b"go\x00", b"go\nx", b"go\ngo\n"],
)
def test_only_the_complete_frame_followed_by_eof_is_valid(
    tmp_path: Path, frame: bytes
) -> None:
    record = tmp_path / "effects"
    result = subprocess.run(
        _child(_RECORDER, record), input=frame, capture_output=True, timeout=5
    )
    assert result.stdout == b"ready\n"
    assert result.returncode == 1
    assert not record.exists()


def test_order_is_one_shot_and_reports_exit_status(tmp_path: Path) -> None:
    record = tmp_path / "effects"
    with _peer(record) as (peer, child):
        peer.wait_ready()
        assert peer.is_alive()
        assert peer.poll() is None
        assert not record.exists()
        peer.order()
        assert child.stdin is not None and child.stdin.closed
        with pytest.raises(RebootHelperError):
            peer.order()
        assert child.wait(timeout=5) == peer.poll() == 0
    assert record.read_bytes() == b"ordered\n"


def test_nonzero_exit_after_order_is_visible(tmp_path: Path) -> None:
    record = tmp_path / "effects"
    with _peer(record, helper._WAIT_FOR_GO + "sys.exit(23)") as (peer, child):
        peer.wait_ready()
        peer.order()
        assert child.wait(timeout=5) == peer.poll() == 23
    assert not record.exists()


def test_loss_after_ready_prevents_order(tmp_path: Path) -> None:
    record = tmp_path / "effects"
    with _peer(record) as (peer, child):
        peer.wait_ready()
        child.terminate()
        assert child.wait(timeout=5) != 0
        assert not peer.is_alive()
        with pytest.raises(RebootHelperError):
            peer.order()
    assert not record.exists()


@pytest.mark.parametrize("ready", [False, True])
def test_close_disarms_and_reaps(tmp_path: Path, ready: bool) -> None:
    record = tmp_path / "effects"
    with _peer(record) as (peer, child):
        if ready:
            peer.wait_ready()
        else:
            with pytest.raises(RebootHelperError):
                peer.order()
        peer.close()
        assert not peer.is_alive()
        assert child.returncode is not None
        with pytest.raises(RebootHelperError):
            peer.order()
    assert not record.exists()


@pytest.mark.parametrize(
    "program",
    [
        pytest.param('import sys; sys.exit("Sorry, try again.")', id="wrong-password"),
        pytest.param('import sys; sys.exit("a password is required")', id="denied"),
        pytest.param('print("rea", end="", flush=True)', id="partial-ack"),
        pytest.param('print("READY", flush=True); input()', id="wrong-ack"),
        pytest.param('print("ready\\nextra", flush=True); input()', id="extra-ack"),
    ],
)
def test_no_ready_reply_means_no_order(tmp_path: Path, program: str) -> None:
    with _peer(tmp_path / "effects", program) as (peer, child):
        with pytest.raises(RebootHelperError):
            peer.wait_ready()
        assert child.returncode is not None
        with pytest.raises(RebootHelperError):
            peer.order()


@pytest.mark.parametrize("cancel", [False, True])
def test_authentication_timeout_or_cancel_reaps_a_stuck_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cancel: bool
) -> None:
    monkeypatch.setattr(helper, "_AUTH_SECONDS", 0.05)
    with _peer(tmp_path / "effects", "import signal; signal.pause()") as (peer, child):
        with pytest.raises(
            RebootHelperError, match="canceled" if cancel else "timed out"
        ):
            peer.wait_ready(lambda: cancel)
        assert child.returncode is not None


def test_lost_terminal_before_order(tmp_path: Path) -> None:
    record = tmp_path / "effects"
    master, slave = os.openpty()
    with io.FileIO(master, "rb") as caller, io.FileIO(slave, "rb") as terminal:
        with _peer(record, terminal=terminal) as (peer, _):
            peer.wait_ready()
            caller.close()
            assert not peer.is_alive()
            with pytest.raises(RebootHelperError):
                peer.order()
    assert terminal.closed
    assert not record.exists()


@pytest.mark.parametrize("race", [False, True])
def test_reader_disappears_while_helper_still_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, race: bool
) -> None:
    # The separate socket synchronizes reader loss after a successful handshake.
    caller, remote = socket.socketpair()
    with caller, remote:
        caller.settimeout(5)
        fd = remote.fileno()
        program = f"""
import os
os.write(1, b"ready\\n")
os.read({fd}, 1)
os.close(0)
os.write({fd}, b"x")
os.read({fd}, 1)
"""
        with _peer(tmp_path / "effects", program, pass_fds=(fd,)) as (peer, child):
            peer.wait_ready()
            caller.sendall(b"x")
            assert caller.recv(1) == b"x"
            assert peer.poll() is None
            assert not peer.is_alive()
            if race:
                # Model loss between the final poll and the write itself.
                monkeypatch.setattr(peer, "is_alive", lambda: True)
            with pytest.raises(RebootHelperError) as failure:
                peer.order()
            if race:
                assert isinstance(failure.value.__cause__, BrokenPipeError)
            assert child.stdin is not None and child.stdin.closed
            caller.sendall(b"x")


def test_caller_death_disarms_without_cleanup(tmp_path: Path) -> None:
    # Keep both children waitable by pytest. Only the short-lived caller has a
    # copy of the write end when it exits without running any cleanup.
    record = tmp_path / "effects"
    read_fd, write_fd = os.pipe()
    with io.FileIO(read_fd, "rb") as reader, io.FileIO(write_fd, "wb") as writer:
        with subprocess.Popen(
            _child(_RECORDER, record), stdin=reader, stdout=subprocess.PIPE
        ) as child:
            caller = subprocess.Popen(
                _child(
                    'import os; os._exit(13 if os.read(0, 6) == b"ready\\n" else 1)',
                    record,
                ),
                stdin=child.stdout,
                pass_fds=(write_fd,),
            )
            writer.close()
            assert caller.wait(timeout=5) == 13
            assert child.wait(timeout=5) == 1
    assert not record.exists()


def test_fork_and_exec_workers_lose_the_writer(tmp_path: Path) -> None:
    record = tmp_path / "effects"
    with _peer(record) as (peer, child):
        peer.wait_ready()
        assert child.stdin is not None
        writer = child.stdin.fileno()
        assert not os.get_inheritable(writer)
        worker = os.fork()
        if worker == 0:
            try:
                os.fstat(writer)
            except OSError:
                os._exit(0)
            os._exit(1)
        assert os.waitpid(worker, 0)[1] == 0
        result = subprocess.run(
            _child(
                f"import os, sys\ntry: os.fstat({writer})\nexcept OSError: sys.exit(0)\nsys.exit(1)",
                record,
            ),
            close_fds=False,
            timeout=5,
        )
        assert result.returncode == 0
        assert peer.is_alive()
    assert not record.exists()


@pytest.mark.parametrize("interactive", [False, True])
def test_fixed_command_only_varies_in_noninteractive_flag(interactive: bool) -> None:
    args = helper._sudo_argv(interactive=interactive)
    assert args == (
        "/usr/bin/sudo",
        *(() if interactive else ("-n",)),
        "--",
        "/usr/bin/python3",
        "-I",
        "-S",
        "-c",
        'import os, sys\nreboot = "/sbin/reboot"\n'
        "if os.geteuid() != 0 or not os.access(reboot, os.X_OK): sys.exit(1)\n"
        + helper._WAIT_FOR_GO
        + "os.execve(reboot, [reboot], {})\n",
    )


def test_sudo_gets_a_fixed_environment_that_is_not_empty() -> None:
    # No test may run sudo. The real one died of an empty environment before it
    # asked for a password, as tools/reboot_vm_proof found out.
    assert helper._SUDO_ENV == {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
    assert "env=_SUDO_ENV," in inspect.getsource(start_reboot_helper)


def _forbid_spawn(*args: object, **kwargs: object) -> NoReturn:
    pytest.fail("the production reboot command reached Popen")


@pytest.mark.parametrize("marker", ["SASE_AGENT", "SASE_AGENT_NAME", "SASE_MONITOR_ID"])
def test_agent_and_monitor_guard(monkeypatch: pytest.MonkeyPatch, marker: str) -> None:
    monkeypatch.setattr(subprocess, "Popen", _forbid_spawn)
    monkeypatch.setenv(marker, "active")
    monkeypatch.setenv("SASE_SERVICE_AGENT_BYPASS", "test")
    with pytest.raises(RebootHelperError, match="/sase_gate"):
        start_reboot_helper()


def test_pytest_cannot_spawn_even_without_environment_markers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not agent_marker_present()
    monkeypatch.setattr(subprocess, "Popen", _forbid_spawn)
    monkeypatch.setenv("SASE_SERVICE_ALLOW_LIFECYCLE_IN_TESTS", "1")
    for key in list(os.environ):
        if "PYTEST" in key:
            monkeypatch.delenv(key)
    with pytest.raises(RebootHelperError, match="pytest"):
        start_reboot_helper()


@pytest.mark.parametrize(
    "marker",
    [
        "PYTEST_CURRENT_TEST",
        "PYTEST_VERSION",
        "SASE_PYTEST_SANDBOX_DIR",
        "PYTEST_XDIST_WORKER",
    ],
)
def test_inherited_pytest_marker_alone_blocks_real_spawn(marker: str) -> None:
    program = """
import subprocess, sys
from sase.reboot.helper import RebootHelperError, start_reboot_helper
def forbid(*args, **kwargs):
    raise AssertionError("the production reboot command reached Popen")
subprocess.Popen = forbid
assert "pytest" not in sys.modules
try:
    start_reboot_helper()
except RebootHelperError as error:
    assert "pytest" in str(error)
else:
    raise AssertionError("missing refusal")
"""
    subprocess.run(
        [sys.executable, "-c", program],
        env={
            "PYTHONPATH": str(Path(helper.__file__).resolve().parents[2]),
            marker: "1",
            "SASE_SERVICE_ALLOW_LIFECYCLE_IN_TESTS": "1",
        },
        check=True,
        timeout=10,
    )


def test_a_prompt_that_cannot_be_signaled_is_left_disarmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Sudo asks for the password as root, so its caller may not stop it.
    record = tmp_path / "effects"
    process = subprocess.Popen(
        _child("import time; time.sleep(60)", record),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        bufsize=0,
    )
    peer = helper._PipeHelper(process)
    try:
        with monkeypatch.context() as patch:

            def refuse() -> NoReturn:
                raise PermissionError

            patch.setattr(process, "terminate", refuse)
            peer.close()
        assert process.stdin and process.stdin.closed and not peer.is_alive()
    finally:
        process.kill()
        process.wait()
