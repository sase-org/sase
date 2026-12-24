"""A bead store with canceled beads, and turns that were launched for them."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from sase.bead.changes.origin import BeadEventOrigin, bead_event_origin
from sase.bead.model import BeadTier, IssueType, PhaseSize, Resolution
from sase.bead.project import BeadProject
from sase.core.paths import sase_projects_dir

PROJECT = "proj"


@dataclass
class CancelWorld:
    """One project's beads and agents, with the setting turned on."""

    store: BeadProject
    monkeypatch: pytest.MonkeyPatch
    _turns: list[Path] = field(default_factory=list)

    def task(self) -> str:
        return self.store.create(
            title="Task",
            issue_type=IssueType.TASK,
            size=PhaseSize.SMALL,
            task_type="bug",
            creation_reason="Cancel guard test",
        ).id

    def epic(self, parent: str | None = None, *, phases: int = 2) -> list[str]:
        """Create an epic; return its ID and then its phase IDs."""
        epic = self.store.create(
            title="Epic",
            issue_type=IssueType.PLAN,
            tier=BeadTier.EPIC,
            parent_id=parent,
            creation_reason="Cancel guard test",
        ).id
        return [
            epic,
            *(
                self.store.create(
                    title=f"Phase {number}",
                    issue_type=IssueType.PHASE,
                    parent_id=epic,
                    size=PhaseSize.SMALL,
                    creation_reason="Cancel guard test",
                ).id
                for number in range(1, phases + 1)
            ),
        ]

    def cancel(
        self,
        bead_id: str,
        *,
        origin: BeadEventOrigin = "human",
        keep_agents: bool = False,
    ) -> str:
        """Cancel *bead_id* and everything open below it; return the close event."""
        with bead_event_origin(origin):
            closed = self.store.close(
                [bead_id],
                reason="Not needed",
                resolution=Resolution.CANCELED,
                force=True,
                keep_agents=keep_agents,
            )
        [event] = [bead.close_event_id for bead in closed if bead.id == bead_id]
        assert event
        return event

    def turn(self, launched_for: str | None = None, /, **meta: Any) -> str:
        """Write a turn launched for a bead and return its artifacts dir.

        Pass ``bead_id=`` for a turn that is only assigned to one.
        """
        stamp = f"202612231200{len(self._turns):02d}"
        runs = sase_projects_dir() / PROJECT / "artifacts" / "ace-run"
        directory = runs / stamp[:6] / stamp[6:8] / stamp
        directory.mkdir(parents=True)
        launched = {} if launched_for is None else {"launch_bead_id": launched_for}
        (directory / "agent_meta.json").write_text(
            json.dumps({"name": f"agent-{len(self._turns)}", **launched, **meta}),
            encoding="utf-8",
        )
        self._turns.append(directory)
        return str(directory)

    def stops_agents(self, value: bool) -> None:
        """Set ``bead.cancel.stops_agents``."""
        self.monkeypatch.setattr(
            "sase.agent.bead_cancel.cancel_stops_agents", lambda: value
        )

    def lose_store(self, tmp_path: Path) -> None:
        """Make the bead store unreadable."""
        broken = tmp_path / "broken"
        broken.write_text("not a store", encoding="utf-8")
        self._route(broken)

    def _route(self, beads_dir: Path) -> None:
        self.monkeypatch.setattr(
            "sase.bead.store_locator.canonical_beads_dir_for_project",
            lambda name: beads_dir if name == PROJECT else None,
        )


@pytest.fixture(name="world")
def cancel_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[CancelWorld]:
    with BeadProject.init(tmp_path / "store") as store:
        yield cancel_store(store, tmp_path, monkeypatch)


def cancel_store(
    store: BeadProject, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> CancelWorld:
    """Make *store* the one that everybody reads, and return its world."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    world = CancelWorld(store, monkeypatch)
    world.stops_agents(True)
    world._route(Path(store.beads_dir))
    return world


def read_json(artifacts_dir: str | Path, name: str) -> dict[str, Any]:
    loaded = json.loads((Path(artifacts_dir) / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded
