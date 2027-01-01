"""A swarm whose members follow one bead, with their run records."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.bead.changes.session import current_change_session
from sase.bead.changes.unread import start_finishing
from sase.core import time as core_time
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)
from sase.core.artifact_context_query_facade import ArtifactContextProducerGroup
from sase.core.paths import sase_projects_dir
from sase.core.process_identity import process_identity_token
from tests.monitor._fixtures import DEAD_PID, make_starter_agent
from tests.test_bead.bead_changes_test_helpers import (
    BeadChangesWorld,
    make_bead_changes_world,
)

FIELDS = {
    "name",
    "state",
    "model",
    "started_at",
    "finished_at",
    "outcome",
    "tries",
    "waits_for",
    "summary",
    "reason",
    "refs",
    "more_refs",
    "unread",
    "finished_before",
    "results_hidden",
}


@dataclass
class Swarm:
    """A bead with an owner, and the runs of the agents that follow it."""

    world: BeadChangesWorld
    reports: dict[str, list[dict[str, Any]]]
    launched: int = 0

    def full(self, name: str) -> str:
        return f"{self.world.bead_id}.{name}"

    def member(
        self,
        name: str,
        model: str = "opus",
        *,
        minutes: int | None = None,
        waits: Sequence[str] = (),
        report: str | None = None,
        alive: bool = True,
        follows: bool = True,
        **meta: object,
    ) -> Path:
        """Launch one agent; it started *minutes* ago, or still waits."""
        full = self.full(name)
        if follows:
            self.world.start_following(full)
        now = real_now()
        fields: dict[str, object] = {
            "model": model,
            "pid": os.getpid() if alive else DEAD_PID,
            "process_identity": process_identity_token(os.getpid()) if alive else None,
            "wait_for": [self.full(wait) for wait in waits],
            **meta,
        }
        if follows:
            bead = self.world.bead_id
            fields |= {"launch_bead_id": bead, "follows": [bead]}
        if minutes is not None:
            fields["run_started_at"] = (now - timedelta(minutes=minutes)).isoformat()
        self.launched += 1
        run = Path(
            make_starter_agent(
                "proj", f"202612231200{self.launched:02}", full, **fields
            )
        )
        if minutes is None:
            waiting = {"waiting_for": fields["wait_for"]}
            (run / "waiting.json").write_text(json.dumps(waiting), encoding="utf-8")
        if report:
            self.reports[str(run)] = [report_row(report)]
        self.world.as_person()
        return run

    def finish(
        self,
        name: str,
        run: Path,
        *,
        minutes_ago: float = 0,
        outcome: str = "completed",
        cutoff: bool = True,
        **done: object,
    ) -> None:
        """End an agent's run, saving what it must have read unless it died."""
        if cutoff:
            self.world.as_follower(self.full(name))
            session = current_change_session()
            assert session is not None
            start_finishing(session)
        ended = real_now() - timedelta(minutes=minutes_ago)
        marker = {"outcome": outcome, "finished_at": ended.timestamp(), **done}
        (run / "done.json").write_text(json.dumps(marker), encoding="utf-8")
        self.world.as_person()

    def follower_reads(self, name: str, *extra: str) -> str:
        rebuild_index()
        self.world.as_follower(self.full(name))
        out, _ = self.world.read(*extra)
        return self._demo(out)

    def show(self, *extra: str) -> str:
        """Return what a person sees, with the bead's ID as ``demo-7``."""
        rebuild_index()
        self.world.as_person()
        bead = self.world.bead_id
        out, _ = self.world.run("show", bead, "--no-links", "-p", "never", *extra)
        return self._demo(out)

    def _demo(self, text: str) -> str:
        return text.replace(self.world.bead_id, "demo-7")


def report_row(ref: str) -> dict[str, Any]:
    return {
        "ref": "file:explicit:abc",
        "label": ref,
        "explicit": True,
        "source_path": f"/w/sase/repos/research/{ref.partition(':')[2]}",
    }


def real_now() -> datetime:
    """Return the real time, which the store stamps on changes too."""
    return datetime.now(core_time.get_timezone())


def rebuild_index() -> None:
    sase_projects_dir().mkdir(parents=True, exist_ok=True)
    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


def follower_section(text: str) -> str:
    """Return the FOLLOWERS section of a full bead view."""
    _, found, rest = text.partition("\nFOLLOWERS ")
    assert found, text
    return "FOLLOWERS " + rest.partition("\n\n")[0]


def followers_by_name(text: str) -> dict[str, dict[str, Any]]:
    rows = json.loads(text)["followers"]
    assert all(set(row) == FIELDS for row in rows)
    return {row["name"].removeprefix("demo-7."): row for row in rows}


def make_swarm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Swarm:
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(core_time, "local_now", lambda: real_now().replace(tzinfo=None))
    swarm = Swarm(world, {})

    def query(groups: Sequence[ArtifactContextProducerGroup]) -> list[dict[str, Any]]:
        return [
            {"wait_name": group.wait_name, **row}
            for group in groups
            for path in group.agent_artifacts_dirs
            for row in swarm.reports.get(path, ())
        ]

    monkeypatch.setattr(
        "sase.core.artifact_context_query_facade.query_artifact_context", query
    )
    world.person_notes("Keep the JSON shape.")
    world.as_agent()
    world.read()
    world.as_person()
    owner = swarm.full("plan")
    world.run("update", world.bead_id, "--status", "in_progress", "--assignee", owner)
    world.start_turn(owner)
    swarm.member(
        "plan", minutes=0, waits=("final",), follows=False, bead_id=world.bead_id
    )
    return swarm
