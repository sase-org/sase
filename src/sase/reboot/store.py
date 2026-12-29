"""The one saved account of this machine's boots and restarts.

There is one private file per SASE home and host. It is replaced as a whole, so
a reader needs no lock, and a crash leaves either the old state or the new one.
A superseded record therefore never goes missing beside its replacement.

A missing file is a first boot: it recovers nothing. Any other trouble raises a
:class:`~sase.reboot.errors.RebootStoreError`, because state that nobody can
read says nothing about which agents may start.
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from pathlib import Path

from sase.core.atomic_json import write_text_atomic
from sase.core.atomic_temp import reap_stale_atomic_temps
from sase.core.paths import sase_subdir
from sase.core.process_identity import current_boot_id, current_boot_time_utc
from sase.notification_gates.durability import file_lock
from sase.notification_gates.models import GateError
from sase.reboot.change import RebootChange, enter_boot, trimmed
from sase.reboot.errors import RebootStateMoved, RebootStoreBusy, RebootStoreError
from sase.reboot.state import Boot, RebootState, decode_state, encode_state

_LOCK_SECONDS = 10.0


class RebootStore:
    """Read and change what this machine remembers about its restarts.

    *host* is for tests. A machine that gets a new name starts a new file.
    """

    def __init__(self, host: str | None = None) -> None:
        self._host = host or socket.gethostname().split(".", 1)[0] or "localhost"
        name = re.sub(r"[^A-Za-z0-9_-]", "_", self._host)
        self.path: Path = sase_subdir("reboot") / f"{name}.json"

    @property
    def host(self) -> str:
        """The machine this store describes, even before the first write."""
        return self._host

    @property
    def seen_path(self) -> Path:
        """Keep UI acknowledgments outside the recovery job's *.json inputs."""
        return self.path.with_suffix(".seen")

    def has_seen(self, restart_id: str) -> bool:
        try:
            return self.seen_path.read_text(encoding="utf-8") == restart_id
        except (OSError, UnicodeError):
            return False

    def mark_seen(self, restart_id: str) -> bool:
        """Acknowledge only the result shown. A write failure leaves it visible."""
        try:
            write_text_atomic(self.seen_path, restart_id)
        except OSError:
            return False
        return True

    def current_boot(self) -> Boot:
        """Identify the running boot without observing it in the store."""
        booted_at = current_boot_time_utc()
        if booted_at is None:
            raise RebootStoreError("this machine does not say when it started")
        return Boot(_running_boot_id(), booted_at.timestamp(), time.time())

    def read(self) -> RebootState | None:
        """Return the saved state, or ``None`` before the first boot is noted.

        This takes no lock and never waits, so cleanup can ask it cheaply.
        """
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise RebootStoreError(f"cannot read {self.path}: {error}") from error
        try:
            state = decode_state(json.loads(text))
        except ValueError as error:
            raise RebootStoreError(f"cannot use {self.path}: {error}") from error
        if state.host != self._host:
            raise RebootStoreError(f"{self.path} belongs to {state.host}")
        return state

    def observe_boot(self, *, timeout: float = _LOCK_SECONDS) -> RebootState:
        """Note the boot that is running, and return the state for it.

        The first boot ever is only noted. After that, a new boot opens its
        restart record, or takes a planned one back up. Within one boot, any
        number of calls change nothing.
        """
        boot = self.current_boot()
        with self._locked(timeout):
            state = self.read()
            if state is None:
                return self._save(RebootState(host=self._host, boots=(boot,)))
            if state.boot.boot_id == boot.boot_id:
                return state
            return self._save(enter_boot(state, boot))

    @contextmanager
    def change(
        self,
        restart_id: str | None,
        *,
        launches: Mapping[str, str] | None = None,
        timeout: float = _LOCK_SECONDS,
        durable: bool = False,
    ) -> Iterator[RebootChange]:
        """Change the state under the lock, and save it when the block ends.

        *restart_id* is the restart that the caller read, or ``None`` if there
        was none. *launches* are the launches that it acts for, by agent. If the
        machine, the restart or a launch has moved on since, this raises
        :class:`~sase.reboot.errors.RebootStateMoved`. An exception in the block
        saves nothing.

        With *durable*, the block has only ended well if the change survives a
        power cut. If that cannot be told, this raises after the change is saved.

        Only decide in the block. The service host waits for this lock when it
        starts, so do not use the network, wait for a child or take a project
        lock in there.
        """
        boot_id = _running_boot_id()
        with self._locked(timeout):
            before = self.read()
            if before is None or before.boot.boot_id != boot_id:
                raise RebootStateMoved("the running boot has not been noted yet")
            _check_unmoved(before, restart_id, launches or {})
            change = RebootChange(before)
            yield change
            if change.state is not before:
                change.state = self._save(change.state)
            if durable:
                self._flush()

    @contextmanager
    def _locked(self, timeout: float) -> Iterator[None]:
        with ExitStack() as held:
            try:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                lock = file_lock(self.path.with_suffix(".lock"), timeout=timeout)
                held.enter_context(lock)
            except GateError as error:
                raise RebootStoreBusy(str(error)) from error
            except OSError as error:
                raise RebootStoreError(f"cannot lock {self.path}: {error}") from error
            yield

    def _save(self, state: RebootState) -> RebootState:
        text = json.dumps(
            encode_state(trimmed(state)), allow_nan=False, indent=2, sort_keys=True
        )
        # Never save what the next reader would refuse.
        state = decode_state(json.loads(text))
        try:
            reap_stale_atomic_temps(self.path)
            write_text_atomic(self.path, text)
        except OSError as error:
            raise RebootStoreError(f"cannot save {self.path}: {error}") from error
        return state

    def _flush(self) -> None:
        """Raise unless the disk has the saved file, its name and its directory.

        Ordinary saves flush the file, but only try to flush its name.
        """
        directory = self.path.parent
        try:
            for path in (self.path, directory, directory.parent):
                fd = os.open(path, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except OSError as error:
            raise RebootStoreError(f"cannot flush {self.path}: {error}") from error


def _running_boot_id() -> str:
    boot_id = current_boot_id()
    if not boot_id:
        raise RebootStoreError("this machine does not say which boot is running")
    return boot_id


def _check_unmoved(
    state: RebootState, restart_id: str | None, launches: Mapping[str, str]
) -> None:
    record = state.record or {"restart_id": None, "agents": {}}
    if record["restart_id"] != restart_id:
        raise RebootStateMoved(
            f"the newest restart is {record['restart_id']}, not {restart_id}"
        )
    for key, launch_id in launches.items():
        found = record["agents"].get(key, {}).get("launch_id")
        if found != launch_id:
            raise RebootStateMoved(
                f"the newest launch of {key} is {found}, not {launch_id}"
            )


__all__ = ["RebootStore"]
