"""Small local repositories and recorded API payloads for release_cut tests.

They cover ``tools/release_cut`` and its helpers ``tools/_release_cut_facts.py``,
``tools/_release_cut_git.py`` and ``tools/_release_cut_proof.py``.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import urllib.error
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = str(ROOT / "tools")

# Once per process: re-inserting on every test grows sys.path, which the
# global-leak gate reports as poisoning.
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

CORE_PIN = "a" * 40
REPO = "sase-org/sase"
RUN_URL = f"https://github.com/{REPO}/actions/runs"
CONFIG = """{
  "bootstrap-sha": "9071f55be3fe53ce1f2ea8b372f241b5ed6145ac",
%s  "release-type": "python",
  "packages": {
    ".": {}
  }
}
"""


def load_tool() -> ModuleType:
    name = "release_cut_tool"
    loader = SourceFileLoader(name, str(ROOT / "tools" / "release_cut"))
    spec = importlib.util.spec_from_file_location(name, loader.path, loader=loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "Release Tester"
        env[f"GIT_{role}_EMAIL"] = "tester@example.com"
        env[f"GIT_{role}_DATE"] = "2026-12-01T00:00:00Z"
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def version_files(version: str, core: str) -> dict[str, str]:
    """The six files a release commit changes."""
    return {
        ".release-please-manifest.json": f'{{\n  ".": "{version}"\n}}\n',
        "CHANGELOG.md": "# Changelog\n\n"
        + (f"## [{version}](x)\n\n* new things\n\n" if version != "1.0.0" else "")
        + "## [1.0.0](x)\n\n* first\n",
        "docs/overrides/generated/release_announce.html": f"v{version}\n",
        "pyproject.toml": (
            f'[project]\nname = "sase"\nversion = "{version}"\n'
            'description = "test"\nrequires-python = ">=3.12"\n'
            f'dependencies = [\n    "rich",\n    "sase-core-rs=={core}",\n]\n'
        ),
        "src/sase/__init__.py": f'__version__ = "{version}"\n',
        "uv.lock": (
            f'[[package]]\nname = "sase"\nversion = "{version}"\n\n'
            f'[[package]]\nname = "sase-core-rs"\nversion = "{core}"\n'
        ),
    }


@dataclass
class World:
    """A clone, its bare remote, and what GitHub and PyPI would answer."""

    clone: Path
    start: str = ""
    release: str = ""
    steward: str = "disabled_manually"
    steward_active: int = 0
    core_issue: str = ""
    pypi: dict[str, Any] = field(default_factory=dict)
    runs: list[dict[str, Any]] = field(default_factory=list)
    jobs: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    releases: list[dict[str, Any]] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)
    writes: list[list[str]] = field(default_factory=list)
    failing_write: str = ""

    def commit(self, files: dict[str, str], message: str) -> str:
        for name, text in files.items():
            path = self.clone / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(self.clone, "add", "-A")
        git(self.clone, "commit", "--allow-empty", "-q", "-m", message)
        return git(self.clone, "rev-parse", "HEAD")

    def land(self, files: dict[str, str], message: str) -> str:
        """Commit on master and push it."""
        git(self.clone, "checkout", "-q", "master")
        sha = self.commit(files, message)
        git(self.clone, "push", "-q", "origin", "master")
        return sha

    def propose(self, version: str, core: str = "0.5.0") -> str:
        """Push a release PR head on top of master, like release-please."""
        git(self.clone, "checkout", "-q", "-B", "pr", "master")
        self.release = self.commit(version_files(version, core), f"release {version}")
        head = "refs/heads/release-please--branches--master"
        git(self.clone, "push", "-q", "-f", "origin", f"HEAD:{head}")
        git(self.clone, "checkout", "-q", "master")
        return self.release

    def remote_refs(self) -> dict[str, str]:
        lines = git(self.clone, "ls-remote", "--refs", "origin").splitlines()
        return {name: sha for sha, name in (line.split("\t") for line in lines)}

    def add_run(
        self,
        run_id: int,
        branch: str,
        sha: str,
        *,
        green: Sequence[str] = ("qualify", "exercise"),
        red: Sequence[str] = (),
    ) -> None:
        self.runs.insert(
            0,
            {
                "id": run_id,
                "head_branch": branch,
                "head_sha": sha,
                "html_url": f"{RUN_URL}/{run_id}",
                "conclusion": "failure" if red else "success",
            },
        )
        self.jobs[run_id] = [
            {"name": name, "conclusion": conclusion, "head_sha": sha, "html_url": "u"}
            for names, conclusion in ((green, "success"), (red, "failure"))
            for name in names
        ]

    def gh(
        self, argv: Sequence[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        """Stand in for the ``gh`` command."""
        if argv[1] != "api":
            self.writes.append(list(argv[1:]))
            if argv[1] == self.failing_write:
                return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
            if argv[1:3] == ["workflow", "run"]:
                tag = argv[argv.index("--ref") + 1]
                self.add_run(900, tag, self.remote_refs()[f"refs/tags/{tag}"])
            return subprocess.CompletedProcess(argv, 0, "", "")
        path = argv[-1].removeprefix(f"repos/{REPO}/")
        payload = self._api(path.split("?")[0], path)
        if payload is None:
            return subprocess.CompletedProcess(argv, 1, "", "gh: Not Found (HTTP 404)")
        if "--slurp" in argv:
            payload = [payload]
        return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")

    def _api(self, path: str, full: str) -> Any:
        if path == "actions/workflows/release-steward.yml":
            return {"state": self.steward}
        if path == "actions/workflows/release-steward.yml/runs":
            active = self.steward_active if "status=in_progress" in full else 0
            return {"total_count": active}
        if path == "actions/workflows/release.yml/runs":
            return {"workflow_runs": self.runs}
        if path.startswith("actions/runs/"):
            return {"jobs": self.jobs[int(path.split("/")[2])]}
        if path == "releases":
            return self.releases
        if path.startswith("releases/tags/"):
            tag = path.rsplit("/", 1)[1]
            return next((r for r in self.releases if r["tag_name"] == tag), None)
        if path.startswith("releases/assets/"):
            return self.manifest
        name = path.rsplit("/", 1)[1]
        sha = self.remote_refs().get(f"refs/tags/{name}")
        return None if sha is None else {"sha": sha, "object": {"sha": sha}}

    def urlopen(self, request: Any, timeout: float) -> io.BytesIO:
        """Stand in for PyPI: unknown addresses are a 404."""
        assert timeout
        payload = self.pypi.get(request.full_url)
        if payload is None:
            raise urllib.error.HTTPError(
                request.full_url,
                404,
                "Not Found",
                {},
                io.BytesIO(),  # type: ignore[arg-type]
            )
        return io.BytesIO(json.dumps(payload).encode())

    def run(self, tool: ModuleType, *argv: str) -> int:
        services = tool.Services(
            urlopen=self.urlopen,
            runner=self.gh,
            check_core=lambda _pin, _version: self.core_issue,
        )
        return tool.main([*argv, "-C", str(self.clone)], services=services)


def make_world(tmp_path: Path) -> World:
    """1.0.0 was frozen from ``start``; the release PR now proposes 1.1.0."""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "master", str(remote))
    clone = tmp_path / "clone"
    git(tmp_path, "init", "-q", "-b", "master", str(clone))
    git(clone, "remote", "add", "origin", str(remote))
    world = World(clone)
    world.start = world.commit(
        {
            **version_files("1.0.0", "0.4.0"),
            "release-please-config.json": CONFIG % "",
            "sase-core-revision.txt": CORE_PIN + "\n",
            ".github/workflows/release.yml": "name: Release\n",
        },
        "start",
    )
    git(clone, "tag", "v1.0.0")
    git(clone, "push", "-q", "origin", "v1.0.0")
    recorded = CONFIG % f'  "last-release-sha": "{world.start}",\n'
    world.land({"release-please-config.json": recorded}, "record the last release")
    world.land({"feature.txt": "one\n"}, "feat: one")
    world.propose("1.1.0")
    return world
