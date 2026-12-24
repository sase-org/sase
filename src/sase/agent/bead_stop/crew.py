"""Run stops side by side, and return on time even if one of them hangs."""

from __future__ import annotations

import contextvars
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sase.agent.bead_stop.locks import BeadLocks


@dataclass(frozen=True, slots=True)
class Job[Result]:
    """One piece of work that touches nothing that another job touches."""

    keys: frozenset[str]
    """What it deals with, by the stable keys of the report."""

    run: Callable[[], Result]


def out_of_time(deadline: float | None) -> bool:
    """Return whether *deadline*, a ``time.monotonic()`` value, has passed."""
    return deadline is not None and time.monotonic() >= deadline


def run_jobs[Result](
    jobs: Sequence[Job[Result]],
    *,
    workers: int,
    deadline: float | None,
    locks: BeadLocks,
) -> list[tuple[Job[Result], Result]]:
    """Run *jobs* on up to *workers* threads and return what came of them.

    At *deadline* no further job begins, and one that still runs is left behind
    without a result. It goes on as long as this process does, and holds *locks*
    until then. An executor would wait for it, at the latest on exit.

    What a job raises is raised here, and no further job begins.
    """
    waiting = deque(jobs)
    leaving = threading.Event()
    results: queue.SimpleQueue[tuple[Job[Result], Result] | BaseException | None] = (
        queue.SimpleQueue()
    )

    def work() -> None:
        try:
            while not leaving.is_set() and not out_of_time(deadline):
                try:
                    job = waiting.popleft()
                except IndexError:
                    return
                results.put((job, job.run()))
        except BaseException as exc:  # noqa: BLE001 - raised again below.
            results.put(exc)
        finally:
            locks.release()
            results.put(None)

    running = min(workers, len(jobs))
    for _ in range(running):
        locks.share()
        # A daemon does not keep the process from exiting. A stop that is cut
        # off there is one that the next call finishes.
        context = contextvars.copy_context()
        try:
            threading.Thread(target=context.run, args=(work,), daemon=True).start()
        except BaseException:
            leaving.set()
            locks.release()
            raise

    done = []
    try:
        while running:
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                result = results.get(timeout=left)
            except queue.Empty:
                break
            if result is None:
                running -= 1
            elif isinstance(result, BaseException):
                raise result
            else:
                done.append(result)
    finally:
        leaving.set()
    return done


__all__ = ["Job", "out_of_time", "run_jobs"]
