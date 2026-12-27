"""One launch that brings an agent back, as its launcher and its runner see it.

Creating a process and letting it work are two steps. Either side can die, and
the machine can go down, between any two of these:

1. The launcher takes the lock of the launch and writes its record. It keeps the
   lock until step 4.
2. It saves ``agent_starting`` with the ID of the launch in the restart record.
3. It creates the process, notes who that is, and moves the workspace claim.
4. It grants the launch to that process.
5. The runner waits for the lock. It takes the launch up if it was granted to
   this very process, and only then touches its turn. Otherwise it exits.

Everything is written under the lock and reaches the disk before anybody acts on
it. So a launch that was closed before a runner took it up never started
anything and never will, however late its process gets here. A launch that was
taken up is never granted or taken up again.

A launch has a record of its own, so what one runner said about its launch is
never read as an answer about the next.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections.abc import Collection, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from sase.core.atomic_json import write_json_marker_atomic
from sase.core.paths import sase_subdir
from sase.core.process_identity import process_identity_token
from sase.notification_gates.durability import file_lock
from sase.notification_gates.models import GateError
from sase.reboot.state import build_checked

_SCHEMA_VERSION = 1
_ID_RE = re.compile(r"[0-9a-f]{32}")
_KEEP_SECONDS = 14 * 86_400.0


class LaunchError(RuntimeError):
    """The launch cannot go on. The message says why."""


class LaunchBusy(LaunchError):
    """Its launcher or its runner is at work on it right now."""


@dataclass(frozen=True, slots=True)
class LaunchRecord:
    """How far one launch got. Times are Unix seconds."""

    turn_dir: str
    reserved_at: float
    pid: int | None = None
    process_identity: str = ""
    """The created process. The token says in which boot it ran."""
    granted_at: float | None = None
    """When that process got the claim and the permission to run."""
    taken_up_at: float | None = None
    """When it said that it goes on with the turn."""
    closed: str | None = None
    """Why nothing starts from this launch any more."""

    @property
    def process(self) -> tuple[int | None, str]:
        return self.pid, self.process_identity

    @property
    def is_running(self) -> bool:
        """Whether the created process is alive. A PID alone would not tell."""
        from sase.agent.process_tree import process_is_running

        return (
            self.pid is not None
            and process_is_running(self.pid)
            and process_identity_token(self.pid) == self.process_identity
        )


class Launch:
    """The record of one launch, and the lock around it."""

    def __init__(self, launch_id: str) -> None:
        # The ID comes out of an environment or a file, and names a file.
        if not _ID_RE.fullmatch(launch_id):
            raise LaunchError("its launch has no usable ID")
        self.launch_id = launch_id
        self._path = _launches_dir() / f"{launch_id}.json"

    @staticmethod
    def new() -> Launch:
        return Launch(uuid.uuid4().hex)

    @contextmanager
    def held(self, *, seconds: float = 0.0) -> Iterator[None]:
        """Hold the lock. Raises :class:`LaunchBusy` if that takes too long."""
        with ExitStack() as stack:
            try:
                self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                lock = file_lock(self._path.with_suffix(".lock"), timeout=seconds)
                stack.enter_context(lock)
            except GateError as error:
                raise LaunchBusy("its launch is still under way") from error
            except OSError as error:
                raise LaunchError(f"its launch cannot be locked: {error}") from error
            yield

    def read(self) -> LaunchRecord:
        """Return the record. Raises :class:`LaunchError` if it is of no use."""
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            if saved.pop("schema_version") != _SCHEMA_VERSION:
                raise ValueError("it has another version")
            return build_checked(LaunchRecord, saved)
        except FileNotFoundError:
            raise LaunchError("the record of its launch is gone") from None
        except (OSError, ValueError, LookupError, AttributeError, TypeError) as error:
            raise LaunchError(
                f"the record of its launch cannot be read: {error}"
            ) from error

    # --- With the lock held -------------------------------------------------

    def reserve(self, turn_dir: str) -> None:
        self._write(LaunchRecord(turn_dir=turn_dir, reserved_at=time.time()))

    def note_process(self, pid: int) -> None:
        """Note the process before it can own anything."""
        identity = process_identity_token(pid)
        if not identity:
            raise LaunchError("this machine does not say which process that is")
        self._write(replace(self.read(), pid=pid, process_identity=identity))

    def grant(self) -> None:
        self._write(replace(self.read(), granted_at=time.time()))

    def close(self, reason: str) -> LaunchRecord:
        """Rule out that anything starts from this launch from now on."""
        record = self.read()
        if record.taken_up_at is not None:
            raise LaunchError("its launch was already taken up")
        if record.closed is None:
            record = replace(record, closed=reason)
            self._write(record)
        return record

    def _write(self, record: LaunchRecord) -> None:
        write_json_marker_atomic(
            self._path,
            {"schema_version": _SCHEMA_VERSION, **asdict(record)},
            sync_parent=True,
        )

    # --- The runner's side --------------------------------------------------

    def take_up(self, turn_dir: str | Path, *, seconds: float) -> None:
        """Take the launch up for this process, which then may work.

        Waits up to *seconds* for the launcher to be done, or dead. Raises
        :class:`LaunchError` if this process must exit instead.
        """
        from sase.agent.cut_off import stop_was_requested

        with self.held(seconds=seconds):
            record = self.read()
            if record.closed is not None:
                raise LaunchError(record.closed)
            if record.taken_up_at is not None:
                raise LaunchError("its launch was already taken up")
            if record.granted_at is None:
                raise LaunchError(
                    self.close("its launcher died before it was done").closed
                )
            pid = os.getpid()
            if record.process != (pid, process_identity_token(pid)):
                raise LaunchError("its launch was granted to another process")
            if Path(record.turn_dir).resolve() != Path(turn_dir).resolve():
                raise LaunchError("its launch was granted for another turn")
            if stop_was_requested(turn_dir):
                raise LaunchError(self.close("somebody stopped it first").closed)
            self._write(replace(record, taken_up_at=time.time()))


def forget_old_launches(keep: Collection[str]) -> None:
    """Remove records that are too old to matter, but none that *keep* names.

    A process that comes even later finds no record, and then exits as well. The
    clock can jump after a boot, so every file of a launch in *keep* stays,
    including one that its runner is writing right now.
    """
    try:
        paths = list(_launches_dir().iterdir())
    except OSError:
        return
    for path in paths:
        launch_id = path.name.removeprefix(".").partition(".")[0]
        if launch_id in keep:
            continue
        try:
            if time.time() - path.stat().st_mtime > _KEEP_SECONDS:
                path.unlink()
        except OSError:
            continue


def _launches_dir() -> Path:
    return sase_subdir("reboot") / "launches"


__all__ = [
    "Launch",
    "LaunchBusy",
    "LaunchError",
    "LaunchRecord",
    "forget_old_launches",
]
