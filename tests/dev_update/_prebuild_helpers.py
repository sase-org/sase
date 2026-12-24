"""Shared fakes for the Rust prebuild cache tests."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from sase.dev_update.models import DevCommandResult

COMMIT = "b" * 40


class FakeRunner:
    def __init__(self, *, core_root: Path, python: str = "/tool/bin/python") -> None:
        self.core_root = core_root
        self.python = python
        self.calls: list[
            tuple[tuple[str, ...], Path | None, dict[str, str] | None]
        ] = []
        self.rustc = "rustc 1.90.0"
        self.probe_ok = True

    def __call__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> DevCommandResult:
        command = tuple(argv)
        self.calls.append((command, cwd, dict(env) if env is not None else None))
        if command[:3] == ("git", "-C", str(self.core_root)):
            return DevCommandResult(0, stdout=f"{COMMIT}\n")
        if command == ("rustc", "--version"):
            return DevCommandResult(0, stdout=f"{self.rustc}\n")
        if command[:2] == (self.python, "-c"):
            script = command[2]
            if "sysconfig.get_config_var" in script:
                return DevCommandResult(
                    0,
                    stdout=json.dumps(
                        {
                            "executable": self.python,
                            "abi": "cpython-312-x86_64-linux-gnu",
                        }
                    ),
                )
            if "import sase_core_rs" in script:
                return DevCommandResult(0 if self.probe_ok else 1, stderr="bad import")
        if (
            command[:1] == (self.python,)
            and "purge_sase_core_rs_extensions" in command[-1]
        ):
            return DevCommandResult(0)
        return DevCommandResult(0)
