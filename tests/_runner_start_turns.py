"""Launches without a process, for the tests that look at the start file alone."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase.agent.launch_types import AgentLaunchResult
from sase.agent.runner_start import RUNNER_START_ID_ENV, complete_runner_start
from sase.axe.run_agent_runner_setup import write_submitted_prompt_artifact
from sase.running_field import ClaimResult
from tests._runner_start_helpers import PROJECT, TIMESTAMP, LaunchRig, start_file


@dataclass
class TurnRig(LaunchRig):
    """Launches through the real launcher, with a runner that the test plays."""

    env: dict[str, str] = field(default_factory=dict)
    prompt: str = ""
    states: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        super().__post_init__()
        self.monkeypatch.setattr(
            "sase.running_field.claim_workspace",
            lambda *_args, **_kwargs: ClaimResult(success=True),
        )

    @property
    def artifacts(self) -> Path:
        from sase.artifacts import launch_artifacts_dir

        return Path(launch_artifacts_dir(PROJECT, TIMESTAMP))

    def launch(  # type: ignore[override]
        self,
        prompt: str = "Do the work.",
        *,
        extra_env: dict[str, str] | None = None,
        on_child: Callable[[], None] | None = None,
        spawn: bool = True,
    ) -> AgentLaunchResult:
        from sase.agent.launcher import spawn_agent_subprocess

        self.prompt = prompt

        def child(
            _prepared: object,
            *,
            env: dict[str, str],
            claim_callback: Callable[[int], bool],
        ) -> int:
            self.env = env
            if on_child is not None:
                on_child()
            claim_callback(4242)
            return 4242

        if spawn:
            self.monkeypatch.setattr(
                "sase.core.agent_launch_facade.spawn_prepared_agent_process", child
            )
        return spawn_agent_subprocess(
            cl_name=PROJECT,
            project_file=self.project_file(),
            workspace_dir=str(self.workspace),
            workspace_num=12,
            workflow_name=f"ace(run)-{TIMESTAMP}",
            prompt=prompt,
            timestamp=TIMESTAMP,
            project_name=PROJECT,
            extra_env=extra_env,
        )

    def boot(self) -> None:
        """Do what the runner's boot does to its records."""
        self.write_records()
        self.complete()

    def write_records(self, **changes: Any) -> None:
        meta = {
            "name": "worker",
            "workspace_num": 12,
            "runner_start_id": self.env.get(RUNNER_START_ID_ENV),
            **changes,
        }
        (self.artifacts / "agent_meta.json").write_text(
            json.dumps(
                {key: value for key, value in meta.items() if value is not None}
            ),
            encoding="utf-8",
        )
        write_submitted_prompt_artifact(str(self.artifacts), self.prompt)

    def complete(self, **arguments: Any) -> None:
        complete_runner_start(
            str(self.artifacts),
            start_id=self.env[RUNNER_START_ID_ENV],
            arguments={"timestamp": TIMESTAMP, "workspace_num": 12, **arguments},
            prompt=self.prompt,
            local_macros={},
        )

    def write_start(self, record: object) -> None:
        path = start_file(self.artifacts)
        path.write_text(json.dumps(record), encoding="utf-8")
