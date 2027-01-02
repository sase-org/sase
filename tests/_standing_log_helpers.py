"""The job, the checks and the 13 finished runs that the log of a test reads."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sase.axe import standing_backfill, standing_inventory, state
from sase.axe.standing_backfill import fill_in_finished_runs
from sase.bead.model import Issue
from sase.main import standing_handler
from tests._bead_cancel_helpers import PROJECT
from tests._standing_launch_helpers import ROUTINE, StandingWorld
from tests._standing_run_cases import RUN_CASES, RunCase, RunHistory
from tests.main.parser_cli_helpers import parse_sase_args
from tests.test_bead.resolution_test_helpers import bead_store_snapshot

JOB = "files"
#: The key that stands for the project of a job that names no items.
LABEL = "Alpha Project"


@dataclass
class LogWorld:
    """One machine that runs the jobs of some standing tasks."""

    standing: StandingWorld
    monkeypatch: pytest.MonkeyPatch

    def install(self, *keys: str) -> None:
        """Configure a job for each of *keys*, and no other one."""
        chops = [
            replace(self.standing.chop, name=self.job(key), standing=key)
            for key in keys
        ]
        routines = {ROUTINE: SimpleNamespace(name=ROUTINE, chops=chops)}
        store = bead_store_snapshot(
            PROJECT,
            self.standing.tmp_path,
            beads_dir=self.standing.beads_dir,
            project_label=LABEL,
            project_refs=frozenset({PROJECT, LABEL}),
        )
        self.monkeypatch.setattr(
            standing_inventory, "enabled_project_store_snapshots", lambda: (store,)
        )
        self.monkeypatch.setattr(
            standing_inventory,
            "load_axe_config",
            lambda: SimpleNamespace(lumberjacks=routines),
        )

    def job(self, key: str) -> str:
        return JOB if key == "file-size" else f"{JOB}-{key}"

    def check(self, *items: str, key: str = "file-size", **fields: Any) -> None:
        """Record a scheduled check that found *items*."""
        now = datetime.now(UTC).isoformat()
        findings = [{"item": item, "evidence": "900 lines"} for item in items]
        entry = {
            "run_id": state.generate_chop_run_id(),
            "lumberjack_name": ROUTINE,
            "chop_name": self.job(key),
            "started_at": now,
            "finished_at": now,
            "duration_ms": 1,
            "status": "success" if items else "no_op",
            "result": {"status": "ok", "findings": findings},
        }
        state.write_chop_run(state.ChopRunEntry(**{**entry, **fields}))

    def add_cases(self) -> dict[str, tuple[RunCase, Issue]]:
        """Record the 13 finished runs on three tasks, with agents and causes."""
        self.monkeypatch.setattr(
            standing_backfill, "_MIN_AGE", -standing_backfill._MAX_AGE
        )
        beads = {}
        for key in ("files", "docs", "release"):
            history = RunHistory(self.standing, self.standing.task(key))
            for case in RUN_CASES:
                if case.task == key:
                    beads[case.name] = (case, history.add(case))
            chop = replace(self.standing.chop, name=JOB, standing=key)
            self.monkeypatch.setattr(
                standing_backfill,
                "_memory_path",
                lambda *_args, key=key: self.standing.tmp_path / f"filled-{key}.json",
            )
            fill_in_finished_runs(ROUTINE, chop)
        self.install("files", "docs", "release")
        return beads

    def command(self, *args: str, width: int = 80) -> int:
        """Run ``sase standing`` with *args* in a window of *width* columns."""
        self.monkeypatch.setenv("COLUMNS", str(width))
        return standing_handler.handle_standing_command(
            parse_sase_args(["standing", *args])
        )


@pytest.fixture(name="log")
def log_world(standing: StandingWorld, monkeypatch: pytest.MonkeyPatch) -> LogWorld:
    # The pinned clock of these tests is behind the scheduler's.
    monkeypatch.setattr(
        "sase.core.time.local_now",
        lambda: datetime.now(UTC).astimezone().replace(tzinfo=None),
    )
    world = LogWorld(standing, monkeypatch)
    world.install("file-size")
    return world


__all__ = ["JOB", "LABEL", "LogWorld", "log_world"]
