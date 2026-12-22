"""Name whoever holds the code-swap lock, for deferral and wait messages.

Most holders leave a record next to the lock, and :func:`format_holder` turns
one into text. A process that inherited the locked descriptor without adopting
it leaves none, so :func:`describe_unrecorded_holder` looks for it through
Linux ``/proc``.

This is naming only. Nothing here may be used to stop a process or to bypass
the lock, and nothing here may raise: a missing ``/proc`` (macOS), a process
that exits mid-scan, or a permission error just means the holder stays unnamed.

``sase.dev_update.code_swap_lock`` imports this module at load time, because an
update replaces the code it runs from.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
import json
import os
from pathlib import Path
import re
import shlex
from typing import Any

from sase.dev_update.code_swap_stamp import display_code_swap_op

#: Reads well before both "is running against this checkout" and "was still
#: running against this checkout".
_UNIDENTIFIED_HOLDER = "an unidentified process"

_PROC = Path("/proc")
_AGENT_RUNNER_OP = "agent.runner"
_MAX_NAME_CHARS = 80
_DELETED_SUFFIX = " (deleted)"

#: Programs whose first non-option argument is a script path. Any other
#: program's arguments may be user content (``sase run <prompt>``).
_INTERPRETER = re.compile(
    r"(?:python|pypy|perl|ruby|node|bun|bash|dash|zsh|ksh|fish|sh)[\d.]*"
)
_PYTHON = re.compile(r"(?:python|pypy)[\d.]*")


def format_holder(holder: Mapping[str, Any]) -> str:
    """Describe one holder record."""
    op = display_code_swap_op(str(holder.get("op") or "sase process"))
    pid = holder.get("pid", "unknown")
    started = holder.get("started_at")
    command = _format_command(holder.get("command"))
    pieces = [f"{op} (pid {pid})"]
    if command:
        pieces.append(f"running `{command}`")
    if started:
        pieces.append(f"started {started}")
    return "; ".join(pieces)


def format_reader_holders(holders: Sequence[Mapping[str, Any]]) -> str:
    """Describe a non-empty group of reader records by its oldest member."""
    first = format_holder(holders[0])
    if len(holders) == 1:
        return first
    return f"{first} and {len(holders) - 1} more reader(s)"


def describe_unrecorded_holder(lock_path: Path, holders_dir: Path) -> str:
    """Name a process that holds *lock_path* without a holder record.

    Several processes can share one inherited descriptor, so this names a
    single one, chosen the same way on every call: an agent runner first, then
    the lowest pid. A stable name keeps a polling writer from announcing the
    same blocker again as short-lived children come and go.
    """
    try:
        pids = sorted(_lock_holding_pids(lock_path))
        for pid in pids:
            runner = _agent_runner_name(pid, holders_dir)
            if runner is not None:
                return f"{runner} (pid {pid})"
        for pid in pids:
            program = _program_name(pid)
            if program is not None:
                return f"{program} (pid {pid})"
    except Exception:  # noqa: BLE001 - naming a blocker must never break a caller
        pass
    return _UNIDENTIFIED_HOLDER


def _lock_holding_pids(lock_path: Path) -> Iterator[int]:
    """Yield every process with a *locked* descriptor on *lock_path*.

    ``/proc/locks`` is not enough: it credits the process that took the lock,
    which may have exited after handing the descriptor on.
    """
    lock_stat = lock_path.stat()
    lock_key = (lock_stat.st_dev, lock_stat.st_ino)
    for name in os.listdir(_PROC):
        if not name.isdigit():
            continue
        process = _PROC / name
        try:
            descriptors = os.listdir(process / "fd")
        except OSError:
            continue
        if any(
            _holds_lock(process, fd, lock_path.name, lock_key) for fd in descriptors
        ):
            yield int(name)


def _holds_lock(
    process: Path, fd: str, lock_name: str, lock_key: tuple[int, int]
) -> bool:
    link = process / "fd" / fd
    try:
        # Comparing the link text first keeps ``stat`` away from unrelated
        # descriptors, which could sit on a hung network mount.
        if os.path.basename(os.readlink(link)) != lock_name:
            return False
        fd_stat = os.stat(link)
        if (fd_stat.st_dev, fd_stat.st_ino) != lock_key:
            return False
        # A waiting writer also has the file open; only a descriptor that owns
        # a lock has a ``lock:`` line.
        fdinfo = (process / "fdinfo" / fd).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False
    return any(line.startswith("lock:") for line in fdinfo.splitlines())


def _agent_runner_name(pid: int, holders_dir: Path) -> str | None:
    """Return the agent runner recorded for *pid*, named by its agent."""
    try:
        record = json.loads(
            (holders_dir / f"{pid}.advisory.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if record.get("op") != _AGENT_RUNNER_OP or record.get("pid") != pid:
        return None
    label = display_code_swap_op(_AGENT_RUNNER_OP)
    command = record.get("command")
    if isinstance(command, list) and command and isinstance(command[0], str):
        agent = _printable(command[0])
        if agent:
            return f"{label} {agent}"
    return label


def _program_name(pid: int) -> str | None:
    """Return the base names of *pid*'s program and script, and nothing else.

    The program comes from ``exe`` rather than ``argv[0]``, which a process can
    rewrite to hold its whole command line.
    """
    process = _PROC / str(pid)
    try:
        executable = os.readlink(process / "exe")
    except OSError:
        return None
    program = _printable(os.path.basename(executable.removesuffix(_DELETED_SUFFIX)))
    if not program:
        return None
    script = _script_name(program, process)
    return f"{program} {script}" if script else program


def _script_name(program: str, process: Path) -> str | None:
    if _INTERPRETER.fullmatch(program) is None:
        return None
    try:
        raw = (process / "cmdline").read_bytes()
    except OSError:
        return None
    argv = [os.fsdecode(part) for part in raw.split(b"\0")]
    if len(argv) > 2 and argv[1] == "-m" and _PYTHON.fullmatch(program):
        return _printable(argv[2]) or None
    if len(argv) < 2 or argv[1].startswith("-"):
        return None
    return _printable(os.path.basename(argv[1])) or None


def _printable(text: str) -> str:
    """Make a process-supplied name safe for a one-line terminal message."""
    cleaned = "".join(char if char.isprintable() else "?" for char in text)
    if len(cleaned) <= _MAX_NAME_CHARS:
        return cleaned
    return f"{cleaned[: _MAX_NAME_CHARS - 3]}..."


def _format_command(raw: object) -> str:
    if not isinstance(raw, list) or not raw:
        return ""
    command = shlex.join(str(part) for part in raw)
    if len(command) <= 160:
        return command
    return f"{command[:157]}..."
