"""Shared loader and scripted runner for the exercise_release tool tests."""

from __future__ import annotations

import importlib.util
import json
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "exercise_release"

CORE_VERSION = "0.42.0"


def load_tool() -> ModuleType:
    loader = SourceFileLoader("exercise_release_tool", str(SCRIPT))
    spec = importlib.util.spec_from_file_location(
        "exercise_release_tool",
        SCRIPT,
        loader=loader,
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeRunner:
    """Scripted stand-in for the tool's Runner."""

    sase_init: Path = Path("/nonexistent/__init__.py")

    def __init__(self, tool: ModuleType) -> None:
        self._tool = tool
        self.calls: list[list[str]] = []
        self.version_stdout = ""
        self.list_entries: list[dict[str, Any]] = []
        self.venv_returncode = 0
        self.venv_stderr = ""
        self.dry_run_results: dict[str, Any] = {}

    def run(
        self,
        argv: Any,
        *,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: int = 300,
    ) -> Any:
        words = list(argv)
        self.calls.append(words)
        ok = self._tool.Completed(args=words, returncode=0, stdout="", stderr="")
        tail = words[1:]
        if tail[:1] == ["venv"]:
            return self._tool.Completed(
                args=words,
                returncode=self.venv_returncode,
                stdout="",
                stderr=self.venv_stderr,
            )
        if tail[:3] == ["pip", "install", "--dry-run"]:
            version = words[-1].split("==")[-1]
            scripted = self.dry_run_results.get(version)
            if scripted is not None:
                return scripted
            return ok
        if tail[:2] == ["tool", "install"]:
            return ok
        if tail[:1] == ["-c"] and "import sase.main.entry" in tail[1]:
            return self._tool.Completed(
                args=words,
                returncode=0,
                stdout=str(self.sase_init) + "\n",
                stderr="",
            )
        if tail == ["version", "-j"]:
            return self._tool.Completed(
                args=words, returncode=0, stdout=self.version_stdout, stderr=""
            )
        if len(tail) == 2 and tail[0] == "run":
            return self._tool.Completed(
                args=words, returncode=0, stdout="Agent started (PID 4242)\n", stderr=""
            )
        if tail[:2] == ["agent", "wait"]:
            return ok
        if tail[:2] == ["agent", "list"]:
            return self._tool.Completed(
                args=words,
                returncode=0,
                stdout=json.dumps(self.list_entries),
                stderr="",
            )
        if tail[:1] == ["screenshot"]:
            out_index = words.index("-o") + 1
            Path(words[out_index]).write_bytes(b"x" * 11_000)
            return ok
        if tail[:2] == ["pip", "check"]:
            return ok
        if tail == ["core", "health", "--json"]:
            return self._tool.Completed(
                args=words,
                returncode=0,
                stdout=json.dumps({"probe_ok": True, "error": None}),
                stderr="",
            )
        raise AssertionError(f"unexpected argv: {words}")
