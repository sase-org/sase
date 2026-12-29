"""Authenticate once, then wait for the foreground caller's reboot order.

The engine takes a factory returning a RebootHelper. Only start_reboot_helper
starts sudo. The caller owns the helper and must close it in a finally block,
before rolling back any pauses.
"""

from __future__ import annotations

import io
import logging
import os
import select
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Callable
from typing import Protocol

from sase.agent.identity import agent_marker_present
from sase.core.state_write_guard import (
    PYTEST_SANDBOX_DIR_ENV_VAR,
    pytest_context_detected,
)

_log = logging.getLogger(__name__)

# This entire program runs under isolated system Python, without site initialization.
# Read one byte beyond the frame. Only EOF after exactly three bytes grants permission.
_WAIT_FOR_GO = r"""
import os, stat, sys
if not stat.S_ISFIFO(os.fstat(0).st_mode):
    sys.exit(1)
os.set_blocking(0, True)
os.write(1, b"ready\n")
if sys.stdin.buffer.read(4) != b"go\n":
    sys.exit(1)
"""
_PROGRAM = (
    'import os, sys\nreboot = "/sbin/reboot"\n'
    "if os.geteuid() != 0 or not os.access(reboot, os.X_OK): sys.exit(1)\n"
    + _WAIT_FOR_GO
    + "os.execve(reboot, [reboot], {})\n"
)
_READY = b"ready\n"
_GO = b"go\n"
_AUTH_SECONDS = 120.0
# Sudo 1.9.16 crashes before it asks for a password if it has no environment at all.
# Nothing of the caller gets in, and the program behind sudo starts isolated anyway.
_SUDO_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}


class RebootHelperError(RuntimeError):
    """The helper could not start, authenticate or accept the order."""


class RebootHelper(Protocol):
    """One attempt. A failed helper must never be replaced during a restart."""

    def wait_ready(self, cancelled: Callable[[], bool] | None = None) -> None:
        """Return after authentication, or raise RebootHelperError."""
        ...

    def is_alive(self) -> bool:
        """Between ready and order, check the process, both pipes and terminal."""
        ...

    def order(self) -> None:
        """Send the order once and close the pipe, even on failure."""
        ...

    def poll(self) -> int | None:
        """After the order, return the exit status or None while running."""
        ...

    def close(self) -> None:
        """Disarm before waiting for the child and reap it. Safe to repeat."""
        ...


def _sudo_argv(*, interactive: bool) -> tuple[str, ...]:
    sudo = ("/usr/bin/sudo",) if interactive else ("/usr/bin/sudo", "-n")
    return (*sudo, "--", "/usr/bin/python3", "-I", "-S", "-c", _PROGRAM)


def start_reboot_helper() -> RebootHelper:
    """Start the one local helper. Sudo alone reads the controlling terminal."""
    if agent_marker_present():
        raise RebootHelperError("Agents and monitors must ask through /sase_gate.")
    if (
        pytest_context_detected()
        or "pytest" in sys.modules
        or PYTEST_SANDBOX_DIR_ENV_VAR in os.environ
        or "PYTEST_XDIST_WORKER" in os.environ
    ):
        raise RebootHelperError("Refusing to run the reboot helper under pytest.")
    if sys.platform != "linux":
        raise RebootHelperError("Planned reboots require Linux.")

    try:
        terminal = io.FileIO("/dev/tty", "rb")
    except OSError:
        terminal = None

    process = None
    try:
        with _fork_lock:
            process = subprocess.Popen(
                _sudo_argv(interactive=terminal is not None),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                bufsize=0,
                close_fds=True,
                cwd="/",
                env=_SUDO_ENV,
            )
            return _PipeHelper(process, terminal)
    except BaseException as exc:
        if terminal is not None:
            terminal.close()
        if process is not None:
            _disarm_and_reap(process)
        if isinstance(exc, OSError):
            raise RebootHelperError("Could not start sudo for the reboot.") from exc
        raise


class _PipeHelper:
    def __init__(
        self, process: subprocess.Popen[bytes], terminal: io.FileIO | None = None
    ) -> None:
        assert process.stdin is not None and process.stdout is not None
        self._process = process
        self._owner = os.getpid()
        self._writer = process.stdin
        self._reader = process.stdout
        self._terminal = terminal
        self._ready = False
        self._events = select.poll()
        self._events.register(self._reader, select.POLLIN)
        # Even with an empty event mask poll reports hangups and broken pipes.
        self._events.register(self._writer, 0)
        if terminal is not None:
            self._events.register(terminal, 0)
        _helpers.add(self)

    def wait_ready(self, cancelled: Callable[[], bool] | None = None) -> None:
        try:
            self._wait_for_ack(cancelled)
        except BaseException as exc:
            self.close()
            if isinstance(exc, OSError):
                raise RebootHelperError("Could not read the reboot handshake.") from exc
            raise

    def _wait_for_ack(self, cancelled: Callable[[], bool] | None) -> None:
        deadline = time.monotonic() + _AUTH_SECONDS
        reply = b""
        while not self._ready:
            if cancelled is not None and cancelled():
                raise RebootHelperError("Reboot authentication canceled.")
            if self._writer.closed or self.poll() is not None:
                raise RebootHelperError("Reboot authentication failed.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RebootHelperError("Reboot authentication timed out.")
            for fd, event in self._events.poll(min(100, remaining * 1000)):
                if fd != self._reader.fileno() or event != select.POLLIN:
                    raise RebootHelperError("Reboot authentication failed.")
                part = os.read(fd, len(_READY) + 1 - len(reply))
                reply += part
                if not part or not _READY.startswith(reply):
                    raise RebootHelperError("Invalid reboot helper acknowledgment.")
                self._ready = reply == _READY
        if not self.is_alive():
            raise RebootHelperError("Lost the reboot helper after authentication.")

    def is_alive(self) -> bool:
        return (
            not self._writer.closed and self.poll() is None and not self._events.poll(0)
        )

    def order(self) -> None:
        with _fork_lock:
            try:
                if not self._ready or not self.is_alive():
                    raise RebootHelperError("The reboot helper is not ready.")
                if self._writer.write(_GO) != len(_GO):
                    raise RebootHelperError("Incomplete reboot order.")
            except OSError as exc:
                raise RebootHelperError("Could not send the reboot order.") from exc
            finally:
                self._writer.close()

    def poll(self) -> int | None:
        return self._process.poll()

    def close(self) -> None:
        if self._owner != os.getpid():
            return
        try:
            _disarm_and_reap(self._process)
        finally:
            if self._terminal is not None:
                self._terminal.close()


def _disarm_and_reap(process: subprocess.Popen[bytes]) -> None:
    assert process.stdin is not None and process.stdout is not None
    with _fork_lock:
        process.stdin.close()
    process.stdout.close()
    # EOF ends the authenticated program. Sudo may still be asking for a
    # password, in which case closing stdin alone cannot wake it.
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        except PermissionError:
            # A prompt that runs as root ignores us. Whoever still answers it
            # gets a program that finds its pipe closed, and ends.
            _log.warning("Sudo is still asking for a password")


# Popen pipes are close-on-exec. A fork-only worker must lose its copy too,
# including one forked by a different thread during helper creation.
_fork_lock = threading.Lock()
_helpers: weakref.WeakSet[_PipeHelper] = weakref.WeakSet()


def _after_fork() -> None:
    try:
        for helper in _helpers:
            helper._writer.close()
            helper._reader.close()
            if helper._terminal is not None:
                helper._terminal.close()
    finally:
        _fork_lock.release()


os.register_at_fork(
    before=_fork_lock.acquire,
    after_in_parent=_fork_lock.release,
    after_in_child=_after_fork,
)


__all__ = ["RebootHelper", "RebootHelperError", "start_reboot_helper"]
