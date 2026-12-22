"""A refused code-swap writer names what blocks it."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from sase.dev_update import code_swap_blocker as blocker_mod
from sase.dev_update import code_swap_lock as lock_mod
from sase.dev_update.code_swap_lock import (
    code_swap_lock_path,
    code_swap_reader_lock,
    code_swap_writer_lock,
)

linux_only = pytest.mark.skipif(
    not Path("/proc/self/fdinfo").is_dir(), reason="needs Linux /proc"
)

#: Reports that it is up, then lives until its stdin closes.
_CHILD = "import sys\nprint('up', flush=True)\nsys.stdin.read()\n"
_SECRET = "a-prompt-that-must-stay-private"


@contextmanager
def _child(script: Path, *, pass_fds: tuple[int, ...] = ()) -> Iterator[int]:
    script.write_text(_CHILD, encoding="utf-8")
    with subprocess.Popen(
        [sys.executable, str(script), _SECRET],
        pass_fds=pass_fds,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            assert proc.stdout is not None
            assert proc.stdout.readline() == "up\n"
            yield proc.pid
        finally:
            proc.kill()


@contextmanager
def _leaked_lock(tmp_path: Path) -> Iterator[int]:
    """Yield a child that inherited the locked descriptor and left no record."""
    path = code_swap_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    try:
        with _child(tmp_path / "leaky_launch.py", pass_fds=(fd,)) as pid:
            # The launcher is gone; only the child's inherited copy is left.
            os.close(fd)
            fd = -1
            yield pid
    finally:
        if fd >= 0:
            os.close(fd)


def _blocked_by() -> str:
    with code_swap_writer_lock() as writer:
        assert writer.acquired is False
        assert writer.blocked_by is not None
        return writer.blocked_by


@linux_only
def test_inherited_descriptor_is_named_by_pid_without_its_arguments(
    tmp_path: Path,
) -> None:
    with _leaked_lock(tmp_path) as pid:
        blocked_by = _blocked_by()

    assert blocked_by.endswith(f" leaky_launch.py (pid {pid})")
    assert _SECRET not in blocked_by
    assert str(tmp_path) not in blocked_by


@linux_only
def test_advisory_record_supplies_the_agent_name(tmp_path: Path) -> None:
    with _leaked_lock(tmp_path) as pid:
        record = lock_mod._reader_holder_path(pid=pid, blocking=False)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(
            json.dumps(
                {
                    "blocking": False,
                    "command": ["sase-22l.1"],
                    "op": "agent.runner",
                    "pid": pid,
                }
            ),
            encoding="utf-8",
        )
        assert _blocked_by() == f"agent runner sase-22l.1 (pid {pid})"


@linux_only
def test_open_file_without_a_lock_is_not_reported(tmp_path: Path) -> None:
    path = code_swap_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    waiting_fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        with (
            _child(tmp_path / "waiting_update.py", pass_fds=(waiting_fd,)) as waiting,
            _leaked_lock(tmp_path) as pid,
        ):
            open_files = {
                os.path.realpath(link) for link in Path(f"/proc/{waiting}/fd").iterdir()
            }
            assert os.path.realpath(path) in open_files
            holders = set(blocker_mod._lock_holding_pids(path))
    finally:
        os.close(waiting_fd)

    assert holders == {pid}


def test_live_writer_is_named_as_an_update() -> None:
    with code_swap_writer_lock() as writer:
        assert writer.acquired is True
        assert _blocked_by().startswith(f"sase dev update (pid {os.getpid()})")


def test_recorded_reader_wins_over_the_process_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected(*_args: object) -> str:
        raise AssertionError("a recorded holder must not trigger the lookup")

    monkeypatch.setattr(lock_mod, "describe_unrecorded_holder", unexpected)
    with code_swap_reader_lock(op="bead.work", command=("sase", "bead", "work")):
        assert _blocked_by().startswith("sase bead work (pid ")


def test_missing_proc_falls_back_to_readable_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(blocker_mod, "_PROC", tmp_path / "no-proc")
    path = code_swap_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        assert _blocked_by() == "an unidentified process"
    finally:
        os.close(fd)


@pytest.mark.parametrize(
    ("executable", "argv", "expected"),
    [
        ("/usr/bin/python3.14", ["python", "/x/bin/sase", "run", _SECRET], "sase"),
        ("/usr/bin/python3.14", ["python", "-m", "sase", "run", _SECRET], "sase"),
        ("/usr/bin/python3.14", ["python", "-c", _SECRET], None),
        # A process title rewritten into one string is not a script name.
        ("/usr/bin/python3.14", [f"sase run {_SECRET}"], None),
        ("/usr/bin/bash", ["bash", "-c", _SECRET], None),
        ("/usr/bin/bash", ["bash", "/x/launch.sh", _SECRET], "launch.sh"),
        # Not an interpreter, so its arguments may be a prompt.
        ("/opt/claude", ["claude", _SECRET], None),
    ],
)
def test_only_program_and_script_names_are_shown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    executable: str,
    argv: list[str],
    expected: str | None,
) -> None:
    process = tmp_path / "42"
    process.mkdir()
    (process / "exe").symlink_to(executable)
    (process / "cmdline").write_bytes(b"\0".join(map(os.fsencode, argv)) + b"\0")
    monkeypatch.setattr(blocker_mod, "_PROC", tmp_path)

    program = os.path.basename(executable)
    assert blocker_mod._program_name(42) == (
        f"{program} {expected}" if expected else program
    )


def test_control_characters_never_reach_the_terminal() -> None:
    assert blocker_mod._printable("evil\x1b[31m\nname") == "evil?[31m?name"
