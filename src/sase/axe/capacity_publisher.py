"""Background publisher for ``<sase_home>/machine_capacity.json``."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.core.code_swap_epoch import code_swap_writer_live
from sase.core.runner_slots import (
    capacity_view,
    machine_capacity_file_path,
    machine_capacity_file_payload,
    machine_capacity_report,
    write_machine_capacity_file,
)

if TYPE_CHECKING:
    from sase.axe.capacity_days import CapacityDayRecorder

CAPACITY_PUBLISH_INITIAL_DELAY_SECONDS = 2.0
CAPACITY_PUBLISH_INTERVAL_SECONDS = 15.0
CAPACITY_PUBLISH_RESCAN_INTERVAL_SECONDS = 30.0
_IDLE_JOIN_TIMEOUT_SECONDS = 0.2
_MAX_OVERRUN_BREATHER_SECONDS = 1.0
#: States whose totals are not known well enough to add up.
_UNMEASURED_STATES = frozenset({"blocked", "unknown"})


def log_to_stderr(message: str) -> None:
    """Print *message* where the scheduler logs, if it still can."""
    try:
        print(message, file=sys.stderr, flush=True)
    except OSError:
        pass


class MachineCapacityPublisher:
    """Daemon thread that periodically writes ``machine_capacity.json``."""

    def __init__(
        self,
        *,
        initial_delay_seconds: float = CAPACITY_PUBLISH_INITIAL_DELAY_SECONDS,
        interval_seconds: float = CAPACITY_PUBLISH_INTERVAL_SECONDS,
        rescan_interval_seconds: float = CAPACITY_PUBLISH_RESCAN_INTERVAL_SECONDS,
        path: Path | None = None,
        report_fn: Callable[..., Any] = machine_capacity_report,
        swap_live_fn: Callable[[], bool] = code_swap_writer_live,
        log_fn: Callable[[str], None] = log_to_stderr,
        day_recorder: CapacityDayRecorder | None = None,
    ) -> None:
        self._initial_delay_seconds = initial_delay_seconds
        self._interval_seconds = interval_seconds
        self._rescan_interval_seconds = rescan_interval_seconds
        self._path = path
        self._report_fn = report_fn
        self._swap_live_fn = swap_live_fn
        self._log_fn = log_fn
        self._day_recorder = day_recorder
        self._stop_event = threading.Event()
        self._tick_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._consecutive_errors = 0

    def start(self) -> None:
        """Start the background publisher daemon thread once."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        thread = threading.Thread(
            target=self._run,
            name="sase-machine-capacity-publisher",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        if self._day_recorder is not None:
            self._day_recorder.start()

    def stop(self) -> None:
        """Signal shutdown without waiting for an in-flight rescan.

        Leaves any previously written ``machine_capacity.json`` in place so
        its age reflects when publishing stopped. The day recorder then gets a
        moment to save the intervals it still holds.
        """
        self._stop_event.set()
        self._join_when_idle()
        if self._day_recorder is not None:
            self._day_recorder.stop()

    def _join_when_idle(self) -> None:
        thread = self._thread
        if thread is None or not thread.is_alive():
            return
        if thread is threading.current_thread():
            return
        # Join briefly only when no publish tick is in flight. If a rescan is
        # currently running, return immediately so orchestrator shutdown never
        # waits on it; the thread is daemonized.
        if self._tick_lock.acquire(blocking=False):
            self._tick_lock.release()
            thread.join(timeout=_IDLE_JOIN_TIMEOUT_SECONDS)

    def publish_once(self) -> bool:
        """Run one guarded publish tick.

        Returns ``True`` when a capacity snapshot was written, ``False`` when
        skipped (code swap in progress, shutdown, or write guard) or when an
        error was caught and logged.
        """
        measured = False
        try:
            if self._swap_live_fn():
                return False
            report = self._report_fn(
                rescan_interval_seconds=self._rescan_interval_seconds,
            )
            if self._stop_event.is_set():
                return False
            view = capacity_view(report)
            payload = machine_capacity_file_payload(report, view)
            measured = self._record_reading(payload)
            target = machine_capacity_file_path() if self._path is None else self._path
            wrote = write_machine_capacity_file(payload, path=target)
            if self._consecutive_errors > 0:
                failed = self._consecutive_errors
                self._consecutive_errors = 0
                noun = "tick" if failed == 1 else "ticks"
                self._safe_log(
                    f"[sase] machine capacity publisher recovered after "
                    f"{failed} failed {noun}"
                )
            return wrote
        except Exception as exc:  # noqa: BLE001 - publisher must never crash or affect supervisor
            self._consecutive_errors += 1
            if self._consecutive_errors == 1:
                self._safe_log(
                    f"[sase] machine capacity publish failed: "
                    f"{type(exc).__name__}: {exc}"
                )
            return False
        finally:
            # A failed write of the live file does not undo a good reading.
            if not measured and self._day_recorder is not None:
                self._day_recorder.observe_gap(unix=time.time())

    def _record_reading(self, payload: dict[str, Any]) -> bool:
        """Hand a reading to the day recorder; return whether it was usable."""
        if self._day_recorder is None or payload["state"] in _UNMEASURED_STATES:
            return False
        self._day_recorder.observe(
            payload["used"],
            payload["limit"],
            unix=time.time(),
            monotonic=time.monotonic(),
        )
        return True

    def _safe_log(self, message: str) -> None:
        try:
            self._log_fn(message)
        except Exception:  # noqa: BLE001 - logging failure must not kill daemon thread
            pass

    def _run(self) -> None:
        if self._stop_event.wait(self._initial_delay_seconds):
            return
        while not self._stop_event.is_set():
            started = time.monotonic()
            with self._tick_lock:
                if self._stop_event.is_set():
                    return
                self.publish_once()
            if self._stop_event.is_set():
                return
            elapsed = time.monotonic() - started
            if elapsed < self._interval_seconds:
                wait_seconds = self._interval_seconds - elapsed
            else:
                wait_seconds = min(
                    _MAX_OVERRUN_BREATHER_SECONDS, self._interval_seconds
                )
            if self._stop_event.wait(wait_seconds):
                return


__all__ = [
    "CAPACITY_PUBLISH_INITIAL_DELAY_SECONDS",
    "CAPACITY_PUBLISH_INTERVAL_SECONDS",
    "CAPACITY_PUBLISH_RESCAN_INTERVAL_SECONDS",
    "MachineCapacityPublisher",
    "log_to_stderr",
]
