"""Real launches for the tests about start files.

``launch`` goes through the real launcher and Rust, up to a detached process. The
process runs the runner's real boot and stops where the runner would begin to
wait. It leaves what it booted with in ``boot.json``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from sase.agent._runner_start_values import LAUNCH_VALUE_NAMES
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.runner_relaunch import RunnerRelaunch
from sase.agent.runner_start import RUNNER_START_FILENAME
from sase.core.paths import managed_tmpdir_root

PROJECT = "proj"
TIMESTAMP = "261226_120000"
MODEL = "%model:fakey/fakey-large@high\n"

BOOT = r"""
import json, os, sys
from pathlib import Path

from sase.axe import run_agent_runner, run_agent_runner_bootstrap


def shown_env():
    # The rest is the environment of whoever runs the tests.
    names = [name for name in os.environ if name.startswith(("SASE_", "CARGO_", "TMP"))]
    return {name: os.environ[name] for name in sorted([*names, "SENTINEL"]) if name in os.environ}


state = run_agent_runner._build_run_state(sys.argv)
before = shown_env()
boot = run_agent_runner_bootstrap.bootstrap_agent_run(state)
facts = {
    "name": state.agent_name,
    "prompt": state.submitted_prompt,
    "artifacts_dir": state.artifacts_dir,
    "workspace": [state.workspace_dir, state.workspace_num],
    "deferred": boot.deferred_workspace,
    "waits": boot.info.wait_names,
    "macros": sorted(boot.info.local_macros or {}),
    "session": boot.info.meta.get("agent_session"),
    "clan": [boot.info.meta.get("agent_clan"), boot.info.meta.get("agent_clan_generation")],
    "submitted_at": boot.agent_meta.get("launch_submitted_at"),
    "start_id": boot.agent_meta.get("runner_start_id"),
    "argv": sys.argv,
    "python": sys.executable,
    "env": before,
    "env_after": shown_env(),
}
target = Path(state.artifacts_dir, "boot.json")
target.with_suffix(".tmp").write_text(json.dumps(facts))
target.with_suffix(".tmp").replace(target)
"""


@dataclass
class LaunchRig:
    """One SASE home in which agents are launched and booted for real."""

    root: Path
    monkeypatch: pytest.MonkeyPatch
    home: Path = field(init=False)

    def __post_init__(self) -> None:
        self.home = self.root / ".sase"
        self.workspace.mkdir()
        # An agent that runs the tests was launched itself.
        for name in LAUNCH_VALUE_NAMES:
            self.monkeypatch.delenv(name, raising=False)
        self.monkeypatch.setenv("SASE_HOME", str(self.home))
        script = self.root / "boot_runner.py"
        script.write_text(BOOT, encoding="utf-8")
        self.monkeypatch.setattr(
            "sase.agent.launch_spawn._get_runner_script", lambda: str(script)
        )
        self.monkeypatch.setattr(
            "sase.config.require_agent_owner_identity", lambda: None
        )
        for project in (PROJECT, "home"):
            path = Path(self.project_file(project))
            path.parent.mkdir(parents=True)
            path.write_text(f"NAME: {project}\n", encoding="utf-8")

    @property
    def workspace(self) -> Path:
        return self.root / "workspace"

    def project_file(self, project: str = PROJECT) -> str:
        return str(self.home / "projects" / project / f"{project}.sase")

    def launch(
        self,
        prompt: str,
        *,
        timestamp: str = TIMESTAMP,
        extra_env: dict[str, str] | None = None,
        home: bool = False,
        **kwargs: Any,
    ) -> AgentLaunchResult:
        """Launch an agent and return once it would begin to wait."""
        from sase.agent.launcher import spawn_agent_subprocess

        project = "home" if home else PROJECT
        result = spawn_agent_subprocess(
            cl_name=project,
            project_file=self.project_file(project),
            workspace_dir=str(self.workspace),
            workspace_num=kwargs.pop("workspace_num", 0 if home else 12),
            workflow_name=f"ace(run)-{timestamp}",
            prompt=MODEL + prompt,
            timestamp=timestamp,
            project_name=project,
            is_home_mode=home,
            extra_env=extra_env,
            **kwargs,
        )
        self.wait_for_boot(result.artifacts_dir, result.output_path)
        return result

    def wait_for_boot(self, artifacts_dir: str, output_path: str) -> None:
        deadline = time.monotonic() + 45
        while not Path(artifacts_dir, "boot.json").exists():
            output = Path(output_path)
            text = output.read_text(encoding="utf-8") if output.exists() else ""
            assert "Traceback" not in text, text
            assert time.monotonic() < deadline, f"the runner did not boot:\n{text}"
            time.sleep(0.02)  # sase-test-wait: polls a real runner process

    def lose_temporary_storage(self) -> None:
        """Remove what launches keep in managed temporary storage."""
        for name in ("handoff", "launch-prompts", "agent-tmp", "cargo-targets"):
            shutil.rmtree(managed_tmpdir_root() / name, ignore_errors=True)

    def boot_again(
        self, relaunch: RunnerRelaunch, artifacts_dir: str
    ) -> dict[str, Any]:
        """Run a prepared process to the end of its boot and return its facts."""
        Path(artifacts_dir, "boot.json").unlink()
        done = subprocess.run(
            relaunch.prepared.argv,
            cwd=relaunch.prepared.cwd,
            env=relaunch.env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert done.returncode == 0, done.stderr
        return boot_facts(artifacts_dir)


def boot_facts(artifacts_dir: str) -> dict[str, Any]:
    return json.loads(Path(artifacts_dir, "boot.json").read_text(encoding="utf-8"))


def start_file(artifacts_dir: str | os.PathLike[str]) -> Path:
    return Path(artifacts_dir, RUNNER_START_FILENAME)


def start_record(artifacts_dir: str | os.PathLike[str]) -> dict[str, Any]:
    return json.loads(start_file(artifacts_dir).read_text(encoding="utf-8"))
