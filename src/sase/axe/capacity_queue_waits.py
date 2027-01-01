"""Which agents queued for capacity, one entry per run, by when they started.

A run's own ``agent_meta.json`` is the source of truth. Admission saves its
start and its wait there together. This private index repeats the waits that
count, so that a day's total survives the cleanup of its runs. The runner adds
its entry after admission, and :meth:`QueueWaits.recover` adds whatever a crash
or a busy index lost.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from sase.axe.agent_meta import read_live_agent_meta
from sase.core.paths import sase_home
from sase.core.state_write_guard import best_effort_test_state_write_allowed
from sase.telemetry._config import get_telemetry_config

#: Shorter waits are ordinary scheduling, not a queue.
_QUEUED_AFTER_SECONDS = 60.0
#: Marks a run that got its capacity but was refused its start, for example
#: because its bead was canceled while it waited.
_REFUSED_KEY = "runner_slot_wait_refused"
_STATE_WRITE_CATEGORY = "capacity-queue-waits"
#: A launch never waits longer than this for the index.
_RUNNER_TIMEOUT_SECONDS = 0.5
_RECORDER_TIMEOUT_SECONDS = 5.0
_SCHEMA = """
CREATE TABLE IF NOT EXISTS waits (
    run TEXT PRIMARY KEY, started_at REAL NOT NULL, wait_seconds REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery (
    id INTEGER PRIMARY KEY CHECK (id = 0),
    since REAL NOT NULL, through REAL NOT NULL
);
"""

_logger = logging.getLogger(__name__)


class RecoveryStoppedError(Exception):
    """The scheduler is shutting down, so the recovery gave up."""


class QueueWaits:
    """The index of runs that queued."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        timeout_seconds: float = _RECORDER_TIMEOUT_SECONDS,
    ) -> None:
        self._path = (
            sase_home() / "capacity_queue_waits.sqlite" if path is None else path
        )
        self._timeout_seconds = timeout_seconds

    def update(self, artifacts_dir: str | Path, meta: Mapping[str, Any]) -> None:
        """Make the entry of one run match its saved start."""
        with self._connect() as connection:
            _update(connection, artifacts_dir, meta)

    def totals(self, start: float, end: float) -> tuple[int, float]:
        """Return how many queued runs started in the span, and how long they waited."""
        with self._connect() as connection:
            count, seconds = connection.execute(
                "SELECT COUNT(*), TOTAL(wait_seconds) FROM waits "
                "WHERE started_at >= ? AND started_at < ?",
                (start, end),
            ).fetchone()
        return int(count), float(seconds)

    def recovered(self) -> tuple[float, float] | None:
        """Return the span of starts that recoveries have covered, if any."""
        with self._connect() as connection:
            row = connection.execute("SELECT since, through FROM recovery").fetchone()
        return None if row is None else (float(row[0]), float(row[1]))

    def recover(
        self,
        since: float,
        *,
        now: float,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> None:
        """Add every run that started from *since* on, from its saved start.

        Raises when the runs cannot be listed or read, so that the caller never
        takes missing runs for runs that did not queue.
        """
        saved: list[tuple[str, dict[str, Any]]] = []
        for artifacts_dir in _runs_touched_since(since):
            if should_stop():
                raise RecoveryStoppedError
            meta = _read_meta(artifacts_dir)
            if meta is not None:
                saved.append((artifacts_dir, meta))
        with self._connect() as connection:
            for artifacts_dir, meta in saved:
                _update(connection, artifacts_dir, meta)
            row = connection.execute("SELECT since, through FROM recovery").fetchone()
            # An older span only counts if this one starts before it ends.
            covered = min(since, row[0]) if row and row[1] >= since else since
            connection.execute(
                "INSERT OR REPLACE INTO recovery VALUES (0, ?, ?)", (covered, now)
            )

    def forget_before(self, moment: float) -> None:
        """Drop the runs that started before *moment*."""
        with self._connect() as connection:
            connection.execute("DELETE FROM waits WHERE started_at < ?", (moment,))

    def discard(self) -> None:
        """Delete a damaged index. The next recovery fills a new one."""
        for suffix in ("", "-journal"):
            Path(f"{self._path}{suffix}").unlink(missing_ok=True)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if not best_effort_test_state_write_allowed(
            self._path, category=_STATE_WRITE_CATEGORY
        ):
            raise PermissionError(f"tests must not write {self._path}")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite would create it with the umask's mode. This file is private.
        os.close(os.open(self._path, os.O_CREAT | os.O_RDWR, 0o600))
        with (
            closing(
                sqlite3.connect(self._path, timeout=self._timeout_seconds)
            ) as connection,
            connection,
        ):
            connection.executescript(_SCHEMA)
            yield connection


def record_queue_wait(artifacts_dir: str) -> None:
    """Index the run in *artifacts_dir* if it queued. Never raises or blocks long."""
    try:
        if not get_telemetry_config().enabled:
            return
        meta = read_live_agent_meta(artifacts_dir)
        if _queued_start(meta) is None:
            return
        QueueWaits(timeout_seconds=_RUNNER_TIMEOUT_SECONDS).update(artifacts_dir, meta)
    except Exception:  # noqa: BLE001 - the recovery adds it, and the launch goes on.
        _logger.debug("Could not index the wait of %s", artifacts_dir, exc_info=True)


def forget_queue_wait(artifacts_dir: str) -> None:
    """Record that the run in *artifacts_dir* was refused its start after queuing."""
    from sase.axe.run_agent_helpers_artifacts import update_meta_fields

    try:
        meta = read_live_agent_meta(artifacts_dir)
        if _queued_start(meta) is None:
            return
        # The saved start says so first. The recovery then drops an entry that
        # the next step fails to.
        update_meta_fields(artifacts_dir, {_REFUSED_KEY: True})
        if get_telemetry_config().enabled:
            QueueWaits(timeout_seconds=_RUNNER_TIMEOUT_SECONDS).update(
                artifacts_dir, {**meta, _REFUSED_KEY: True}
            )
    except Exception:  # noqa: BLE001 - see record_queue_wait.
        _logger.debug("Could not drop the wait of %s", artifacts_dir, exc_info=True)


def _update(
    connection: sqlite3.Connection, artifacts_dir: str | Path, meta: Mapping[str, Any]
) -> None:
    # The host hands every launch timestamp out once, and a run keeps its own
    # when its directory moves.
    run = Path(artifacts_dir).name
    start = _queued_start(meta)
    if start is None:
        connection.execute("DELETE FROM waits WHERE run = ?", (run,))
    else:
        connection.execute(
            "INSERT OR REPLACE INTO waits VALUES (?, ?, ?)", (run, *start)
        )


def _queued_start(meta: Mapping[str, Any]) -> tuple[float, float] | None:
    """Return when a run started and how long it waited, if it queued."""
    started_at = meta.get("run_started_at")
    wait = meta.get("runner_slot_wait_s")
    if (
        not isinstance(started_at, str)
        or isinstance(wait, bool)
        or not isinstance(wait, (int, float))
        or not wait >= _QUEUED_AFTER_SECONDS
        or meta.get(_REFUSED_KEY) is True
    ):
        return None
    try:
        return datetime.fromisoformat(started_at).timestamp(), float(wait)
    except ValueError:
        return None


def _runs_touched_since(since: float) -> Iterator[str]:
    """List this machine's runs that may have started from *since* on.

    Saving a start writes the run's metadata, so an older file rules a run out.
    The launch time does not: a run can wait for days before it starts.
    """
    from sase.core.agent_scan_facade import load_agent_artifact_index_projection
    from sase.core.agent_scan_index import default_agent_artifact_index_path

    index_path = default_agent_artifact_index_path()
    listing = load_agent_artifact_index_projection(
        index_path,
        ("artifact_dir", "finished_at", "source_machine", "imported_owner_machine"),
        busy_timeout_ms=int(_RECORDER_TIMEOUT_SECONDS * 1000),
    )
    for artifacts_dir, finished_at, source, owner in listing["rows"]:
        if source or owner or (finished_at is not None and finished_at < since):
            continue
        try:
            touched = os.stat(os.path.join(artifacts_dir, "agent_meta.json")).st_mtime
        except FileNotFoundError:
            continue
        # Some file systems keep whole seconds only.
        if touched >= since - 1:
            yield artifacts_dir


def _read_meta(artifacts_dir: str) -> dict[str, Any] | None:
    try:
        text = Path(artifacts_dir, "agent_meta.json").read_text(encoding="utf-8")
        meta = json.loads(text)
    except (FileNotFoundError, ValueError):
        # Removed meanwhile, or damaged for good: no retry would help.
        return None
    return meta if isinstance(meta, dict) else None


__all__ = [
    "QueueWaits",
    "RecoveryStoppedError",
    "forget_queue_wait",
    "record_queue_wait",
]
