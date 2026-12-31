"""Real dismissed-agent stores and a real artifact index in a temp directory."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import sase.core.agent_artifact_index_lifecycle as lifecycle
from sase.ace.dismissed_agents import (
    add_dismissed_agents,
    rebuild_dismissed_bundle_index,
    remove_dismissed_agents,
    save_dismissed_bundle,
)
from sase.ace.tui.models.agent import AgentType
from sase.core.agent_artifact_index_lifecycle import (
    DismissedProjectionSyncReport,
    sync_dismissed_agent_artifact_index_report,
    update_dismissed_agent_artifact_index,
)
from sase.core.agent_scan_facade import (
    agent_artifact_index_status,
    query_agent_artifact_index,
    rebuild_agent_artifact_index,
    update_agent_artifact_index_dismissals,
)
from sase.core.agent_scan_wire import (
    AgentArtifactIndexDismissalResultWire,
    AgentArtifactIndexQueryWire,
)
from tests._dismissed_agents_helpers import make_agent

Identity = tuple[AgentType, str, str | None]


def identity(name: str, suffix: str | None) -> Identity:
    return (AgentType.RUNNING, name, suffix)


@dataclass(frozen=True)
class DismissalStores:
    root: Path

    @property
    def index(self) -> Path:
        return self.root / "agent_artifact_index.sqlite"

    @property
    def projects(self) -> Path:
        return self.root / "projects"

    @property
    def dismissed_file(self) -> Path:
        return self.root / "dismissed_agents.json"

    def add_artifact(self, name: str, suffix: str, **meta: Any) -> None:
        """Write one finished agent's artifact folder."""
        folder = self.projects / "proj" / "artifacts" / "ace-run" / suffix
        folder.mkdir(parents=True)
        (folder / "agent_meta.json").write_text(
            json.dumps({"name": name, "cl_name": name, **meta})
        )
        (folder / "done.json").write_text(json.dumps({"outcome": "completed"}))

    def add_bundle(self, name: str, suffix: str) -> None:
        assert save_dismissed_bundle(make_agent(cl_name=name, raw_suffix=suffix))

    def build_index(self) -> None:
        rebuild_dismissed_bundle_index()
        rebuild_agent_artifact_index(self.index, self.projects)

    def visible(self) -> set[str]:
        """Return the timestamps that an ordinary reader sees."""
        snapshot = query_agent_artifact_index(
            self.index,
            self.projects,
            AgentArtifactIndexQueryWire(
                include_active=True,
                include_recent_completed=True,
                include_full_history=True,
            ),
        )
        return {record.timestamp for record in snapshot.records}

    def row_count(self) -> int:
        return agent_artifact_index_status(self.index).dismissed_agents_rows

    def state(self) -> AgentArtifactIndexDismissalResultWire:
        return update_agent_artifact_index_dismissals(
            self.index, {"operation": "state"}
        )

    def proof(self) -> dict[str, Any] | None:
        raw = self.state().projection
        return None if raw is None else json.loads(raw)

    def full_sync(self, **kwargs: Any) -> DismissedProjectionSyncReport:
        return sync_dismissed_agent_artifact_index_report(
            index_path=self.index, run_active_tier_maintenance=False, **kwargs
        )

    def quick_sync(self, dismissed: Iterable[Identity]) -> bool:
        """Sync the way existing ``added=`` callers do."""
        rows = set(dismissed)
        return self.full_sync(dismissed=rows, added=rows).synced

    def cleanup(self, *rows: Identity) -> DismissedProjectionSyncReport:
        """Dismiss *rows* the way a cleanup does: file first, then index."""
        add_dismissed_agents(rows)
        return update_dismissed_agent_artifact_index(added=rows, index_path=self.index)

    def wipe(self, *rows: Identity) -> DismissedProjectionSyncReport:
        """Remove *rows* the way a wipe does: file first, then index."""
        remove_dismissed_agents(rows)
        return update_dismissed_agent_artifact_index(
            removed=rows, index_path=self.index
        )


def make_stores(root: Path, monkeypatch: pytest.MonkeyPatch) -> DismissalStores:
    stores = DismissalStores(root)
    stores.projects.mkdir()
    dismissed_agents = "sase.ace.dismissed_agents"
    monkeypatch.setattr(f"{dismissed_agents}._DISMISSED_BUNDLES_DIR", root / "bundles")
    monkeypatch.setattr(
        f"{dismissed_agents}._DISMISSED_AGENTS_FILE", stores.dismissed_file
    )
    monkeypatch.setattr(f"{dismissed_agents}._OLD_BUNDLES_FILE", root / "old.json")
    monkeypatch.setattr(
        lifecycle, "default_agent_artifact_projects_root", lambda: stores.projects
    )
    return stores


def forbid(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Fail the test if the lifecycle calls *name*."""

    def fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError(f"{name} must not run here")

    monkeypatch.setattr(lifecycle, name, fail)
