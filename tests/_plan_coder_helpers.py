"""Plans with beads and planners, for tests that launch ``#coder`` by hand."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from sase.ace.dismissed_agents import add_dismissed_agents
from sase.ace.tui.models.agent import AgentType
from sase.agent.names import (
    ensure_historical_auto_name_migration,
    rebuild_name_registry,
    reset_name_registry_caches_for_tests,
)
from sase.core.paths import sase_projects_dir
from sase.project_tags import ProjectTagCatalog, build_targets
from tests._bead_cancel_helpers import PROJECT
from tests._bead_stop_helpers import index_turns
from tests._bead_takeover_helpers import (
    TakeoverWorld,
    takeover_world,  # noqa: F401 (registers the world fixture)
)
from tests._project_fanout_helpers import patch_fanout_catalog
from tests._project_tags_helpers import make_project_record
from tests._stubbed_launch_helpers import stubbed_launch

OTHER = "other"
TAG = f"#gh:{PROJECT}"


@dataclass
class CoderWorld:
    """One project's beads, its agents, and the plans they wrote."""

    beads: TakeoverWorld
    launched: list[str]

    def plan(
        self,
        name: str = "work",
        *,
        bead: str | None = None,
        planner: str | None = None,
        project: str | None = PROJECT,
        tier: str = "tale",
    ) -> Path:
        """Write a plan; without *project* it looks like a committed copy."""
        fields = {
            "tier": tier,
            "title": "Work",
            "goal": "Do the work",
            "project": project,
            "bead": bead,
            "proposed_by": planner,
        }
        path = self.beads.root / "plans" / f"{name}.md"
        path.parent.mkdir(exist_ok=True)
        lines = [f"{key}: {value}" for key, value in fields.items() if value]
        path.write_text(
            "\n".join(["---", *lines, "---", "# Plan", "", "Do it."]), encoding="utf-8"
        )
        return path

    def planner(self, name: str = "planner", *, dismissed: bool = False) -> str:
        """Record an agent that wrote its plan and ended an hour ago."""
        turn = self.beads.ended_turn(
            name, outcome="completed", workspace_dir=str(self.beads.root / "repo")
        )
        if dismissed:
            add_dismissed_agents([(AgentType.RUNNING, PROJECT, Path(turn).name)])
        self.index()
        return name

    def index(self) -> None:
        index_turns()
        rebuild_name_registry()

    def launch(self, prompt: str, **options: object) -> list[str]:
        """Launch *prompt*; return the prompt of each agent that started."""
        from sase.agent.launcher import launch_agents_from_cwd

        self.launched.clear()
        launch_agents_from_cwd(prompt, origin="generated", **options)  # type: ignore[arg-type]
        return list(self.launched)


@pytest.fixture(name="coders")
def coder_world(
    world: TakeoverWorld, monkeypatch: pytest.MonkeyPatch
) -> Iterator[CoderWorld]:
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.chdir(world.root)
    reset_name_registry_caches_for_tests()
    sase_projects_dir().mkdir(parents=True, exist_ok=True)
    # A home's first launch renames its old agents, so do that while it has none.
    ensure_historical_auto_name_migration()

    patch_fanout_catalog(monkeypatch)
    records = [
        make_project_record(PROJECT),
        make_project_record(OTHER),
        make_project_record("home", system_managed=True),
    ]
    catalog = ProjectTagCatalog(
        targets=tuple(
            build_targets(
                records,
                detect_workflow_type=lambda path: "git" if "home" in path else "gh",
                get_display_name=str,
            )
        )
    )
    for reader in ("load_project_tag_catalog", "peek_project_tag_catalog"):
        monkeypatch.setattr(
            f"sase.project_tags.catalog.{reader}", lambda *_a, **_k: catalog
        )
    monkeypatch.setattr(
        "sase.bead.cross_project._enabled_project_records", lambda: tuple(records[:2])
    )
    with stubbed_launch() as launched:
        yield CoderWorld(world, launched)
