"""Structured restart step events and measured step records.

The restart engine emits these at call boundaries. Rich progress and Proc
phase writes stay in the CLI and ops layers that subscribe to the observer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

ClockFn = Callable[[], float]
RestartObserver = Callable[["RestartStepEvent"], None]

RestartStepName = Literal["recovery", "stopped", "name", "launched"]
RestartStepOutcome = Literal["ok", "warn", "fail"]
RestartStepKind = Literal["start", "finish"]


@dataclass(frozen=True)
class RestartStepEvent:
    """One start or finish notification for a restart step."""

    kind: RestartStepKind
    name: str
    outcome: str | None = None
    detail: str = ""
    elapsed_ms: int | None = None


@dataclass(frozen=True)
class RestartStepRecord:
    """Measured finish of one attempted restart step."""

    name: str
    outcome: str
    detail: str
    elapsed_ms: int

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "outcome": self.outcome,
            "detail": self.detail,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass(frozen=True)
class DrainLaunchObservation:
    """First confirmed post-launch state for one drain replacement, if any."""

    confirmed: bool
    status: str | None = None
    provider: str | None = None
    summary: str | None = None
    elapsed_ms: int | None = None
    pid: int | None = None
    artifacts_dir: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "confirmed": self.confirmed,
            "status": self.status,
            "provider": self.provider,
            "summary": self.summary,
            "elapsed_ms": self.elapsed_ms,
            "pid": self.pid,
            "artifacts_dir": self.artifacts_dir,
        }


def elapsed_ms(started: float, clock: ClockFn) -> int:
    """Return non-negative integer milliseconds since *started*."""
    return max(0, int(round((clock() - started) * 1000)))


def notify_step_start(observer: RestartObserver | None, name: str) -> None:
    """Tell *observer* a step is about to run, before the slow call starts."""
    if observer is None:
        return
    observer(RestartStepEvent(kind="start", name=name))


def record_step_finish(
    steps: list[RestartStepRecord],
    *,
    observer: RestartObserver | None,
    name: str,
    outcome: str,
    detail: str,
    elapsed_ms: int,
) -> None:
    """Store a finish record and notify *observer*."""
    steps.append(
        RestartStepRecord(
            name=name,
            outcome=outcome,
            detail=detail,
            elapsed_ms=elapsed_ms,
        )
    )
    if observer is None:
        return
    observer(
        RestartStepEvent(
            kind="finish",
            name=name,
            outcome=outcome,
            detail=detail,
            elapsed_ms=elapsed_ms,
        )
    )
