"""Shared fixtures for the ``epic_rearm`` AXE job tests.

Fact collection, the waiter scan, and the sase-core reducer run for real
against a routed bead store and real agent artifact dirs. Only the bead-store
claim publication, the proc store, and the activation read are faked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.bead.recovery_submit import (
    OUTCOME_ABORTED,
    OUTCOME_SUBMITTED,
    RecoverySubmission,
)
from sase.chops.sdk import ChopResultBuilder
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications
from sase.scripts import _epic_rearm_evaluate as rearm_evaluate
from sase.scripts import _epic_rearm_submit as rearm_submit
from sase.scripts import sase_chop_epic_rearm as job
from tests.test_bead._epic_rearm_helpers import STARTED_EPOCH

#: A cutoff armed one minute before the fixture waiters started.
CUTOFF = STARTED_EPOCH - 60.0


def make_runtime(state_dir: Path, *, dry_run: bool = False) -> Any:
    class Log:
        def __init__(self) -> None:
            self.lines: list[str] = []

        def info(self, message: str) -> None:
            self.lines.append(message)

        def warning(self, message: str) -> None:
            self.lines.append(message)

    class Runtime:
        context = SimpleNamespace(state_dir=str(state_dir), dry_run=dry_run)
        log = Log()

        @staticmethod
        def emit_summary(
            fields: dict[str, Any], *, reason: str | None = None
        ) -> ChopResultBuilder:
            line = " ".join(f"{key}={value}" for key, value in fields.items())
            print(f"{job.CHOP_NAME}: {line}" + (f" reason={reason}" if reason else ""))
            for warning in Runtime.log.lines:
                print(warning)
            counters = {k: v for k, v in fields.items() if isinstance(v, int)}
            result = ChopResultBuilder(counters=counters, reason=reason)
            result.summary = line
            return result

    return Runtime()


@dataclass
class FakeLaunches:
    """Records re-arm submissions and answers each with the next outcome."""

    outcomes: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    procs: dict[str, Any] = field(default_factory=dict)

    def submit(
        self, project: str, epic_id: str, *, boot_id: str, **_kwargs: Any
    ) -> RecoverySubmission:
        self.calls.append((project, epic_id, boot_id))
        outcome = self.outcomes.pop(0) if self.outcomes else OUTCOME_SUBMITTED
        reason = self.reasons.pop(0) if self.reasons else outcome
        if outcome == OUTCOME_ABORTED:
            return RecoverySubmission(
                outcome=outcome, reason=reason, proc_id="", diagnostic=reason
            )
        return RecoverySubmission(
            outcome=outcome, reason=reason, proc_id=proc_id(epic_id)
        )

    def get_proc(self, proc: str) -> Any:
        status = self.procs.get(proc)
        return None if status is None else SimpleNamespace(proc_id=proc, status=status)


def proc_id(epic_id: str) -> str:
    return f"epic-rearm-{epic_id}"


def install_launches(
    monkeypatch: pytest.MonkeyPatch,
    launches: FakeLaunches | None = None,
    *,
    now: float = CUTOFF,
    activation: tuple[Any, bool, str | None] | None = None,
) -> FakeLaunches:
    """Fake claim submission, proc lookups, the activation read, and the clock."""
    fake = launches or FakeLaunches()
    monkeypatch.setattr(rearm_submit, "submit_rearm_launch", fake.submit)
    monkeypatch.setattr(rearm_evaluate, "get_proc", fake.get_proc)
    monkeypatch.setattr(
        rearm_submit,
        "project_activation",
        lambda *_args, **_kwargs: activation or (object(), False, None),
    )
    monkeypatch.setattr(job, "_now", lambda: now)
    return fake


def run_pass(state_dir: Path, *, dry_run: bool = False) -> ChopResultBuilder:
    result = job._run(make_runtime(state_dir, dry_run=dry_run))
    assert isinstance(result, ChopResultBuilder)
    return result


def arm_and_run(state_dir: Path) -> ChopResultBuilder:
    """Run the cutoff-arming first pass, then one real pass."""
    armed = run_pass(state_dir)
    assert armed.reason == "cutoff_armed"
    return run_pass(state_dir)


def rearm_notices() -> list[Notification]:
    return [
        row
        for row in load_notifications(include_dismissed=True)
        if row.sender == "epic_rearm"
    ]
