"""A task whose bead ID can name a single worker, a swarm's clan, or both."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent.names import lookup_registered_name, rebuild_name_registry
from sase.bead.cli_work_task import TaskWorkResult, launch_task_bead_work
from sase.bead.model import Status
from sase.bead.project import BeadProject
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.macro.models import Macro
from tests.test_bead._work_sase_swarm_helpers import (
    SWARM_CONTENT,
    NamedLaunchResult,
    swarm_macro,
)
from tests.test_bead.cli_work_helpers import write_bead_agent_meta

#: The shared swarm, with its clan named exactly like the bead.
BEAD_NAMED_SWARM = SWARM_CONTENT.replace(
    '("study." ~ (bead_id | replace(".", "_"))) if bead_id else "study.{@1}"',
    'bead_id if bead_id else "{@1}"',
)
SWARM_BLOCK = "#deep_dive(linker=true)"
WORKER_BLOCK = "Compare them."
ROLES = ("alpha", "final", "linker")


@dataclass
class ShapeCli:
    """One task, a fake home, and launches that are captured or refused."""

    project_dir: Path
    home: Path
    task_id: str
    calls: list[dict[str, Any]] = field(default_factory=list)

    def assign(self, assignee: str) -> None:
        with BeadProject(self.project_dir) as proj:
            proj.update(
                self.task_id, status=Status.IN_PROGRESS.value, assignee=assignee
            )

    def saved(self) -> tuple[Status, str]:
        with BeadProject(self.project_dir) as proj:
            issue = proj.show(self.task_id)
            return issue.status, issue.assignee

    def agent(
        self,
        name: str,
        *,
        state: str = "done",
        launch_bead: str | None = "",
        **fields: Any,
    ) -> Path:
        """Write one turn. *launch_bead* is this task unless it says otherwise."""
        extra = dict(fields.pop("extra_meta", None) or {})
        bead = self.task_id if launch_bead == "" else launch_bead
        if bead is not None:
            extra["launch_bead_id"] = bead
        if state == "gate":
            extra.update(
                pid=None, turn_kind="gate", gate_state="pending", gate_id="gate-1"
            )
        return write_bead_agent_meta(
            self.home,
            name,
            done=state == "done",
            waiting=state == "waiting",
            outcome="completed",
            extra_meta=extra,
            **fields,
        )

    def swarm(self, clan: str, *, live: dict[str, str] | None = None) -> list[Path]:
        """Write a whole swarm; *live* gives the state of roles not finished."""
        states = live or {}
        return [
            self.agent(
                f"{clan}.{role}",
                state=states.get(role, "done"),
                bead_id=self.task_id if role == "final" else None,
                agent_clan=clan,
                agent_clan_generation=f"g-{clan}",
            )
            for role in ROLES
        ]

    def epic(self) -> list[Path]:
        """Write the epic below this task, partly running and partly finished."""
        epic = f"{self.task_id}.1"
        states = {"1": "live", "2": "done", "land": "waiting"}
        return [
            self.agent(
                f"{epic}.{role}",
                state=state,
                launch_bead=epic if role == "land" else f"{epic}.{role}",
                bead_id=epic if role == "land" else f"{epic}.{role}",
                agent_clan=epic,
                agent_clan_generation="g-epic",
            )
            for role, state in states.items()
        ]

    def launch(self, *, dry_run: bool = False, yes_to_all: bool = True) -> Any:
        rebuild_name_registry()
        with BeadProject(self.project_dir) as proj:
            result: TaskWorkResult = launch_task_bead_work(
                proj,
                self.task_id,
                dry_run=dry_run,
                yes=True,
                yes_to_all=yes_to_all,
                no_push=True,
            )
        return result

    def registered(self, name: str) -> dict[str, Any] | None:
        return lookup_registered_name(name)

    def amend(self, artifact_dir: Path, **fields: Any) -> None:
        path = artifact_dir / "agent_meta.json"
        path.write_text(
            json.dumps({**json.loads(path.read_text("utf-8")), **fields}), "utf-8"
        )


@pytest.fixture(name="shape_cli")
def shape_cli_fixture(
    install_swarm: Callable[[Macro], None],
    swarm_cli: Callable[[str], str],
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[str], ShapeCli]:
    """Return a factory for a task that launches as *block* says."""
    install_swarm(swarm_macro(BEAD_NAMED_SWARM))
    # Name reservations and their preflight only run for an owned machine.
    identity = AgentIdentitySnapshot(AgentOwnerIdentity("alice", "athena"), ("athena",))
    monkeypatch.setattr(
        AgentIdentitySnapshot, "current", classmethod(lambda _cls: identity)
    )
    home = project_dir / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)

    def _create(block: str) -> ShapeCli:
        cli = ShapeCli(project_dir, home, swarm_cli(block))

        def _fake_launch(query: str, **kwargs: Any) -> list[Any]:
            cli.calls.append({"query": query, **kwargs})
            return [
                NamedLaunchResult(name, 5) for name in sorted(kwargs["expected_names"])
            ]

        monkeypatch.setattr(
            "sase.bead._cli_work_task_launch.launch_bead_work_agents", _fake_launch
        )
        return cli

    return _create
