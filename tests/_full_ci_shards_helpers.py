"""Staged shard sets shared by the ``test_full_ci_shards_*`` modules.

Every merge here goes through the real ``stage`` command, the real merge, and
the real qualification evidence writer, because the property that matters is
end to end: a shard set that is anything but complete and green must fail the
job *and* must not leave evidence that reads as a pass.

Not a conftest, so modules opt in to the fixtures by importing them.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._pytest_qualify_evidence import SESSION_KIND, SESSION_SCHEMA_VERSION
from tests._test_shards import ShardSpec, write_full_ci_files

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
RUN_ID = 700
CORE = "0.46.14"


def _load(name: str) -> ModuleType:
    module_name = f"{name}_for_full_ci_shards"
    loader = SourceFileLoader(module_name, str(ROOT / "tools" / name))
    spec = importlib.util.spec_from_file_location(
        module_name, ROOT / "tools" / name, loader=loader
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module", name="tool")
def tool_fixture() -> ModuleType:
    return _load("full_ci_shards")


@pytest.fixture(scope="module", name="writer")
def writer_fixture() -> ModuleType:
    return _load("write_qualification_evidence")


def make_repo(root: Path, names: list[str]) -> Path:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return root


@pytest.fixture(name="repo")
def repo_fixture(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    root = make_repo(
        tmp_path / "repo",
        [
            *(f"tests/test_{index:02d}.py" for index in range(12)),
            "tests/ace/tui/visual/test_png.py",
        ],
    )
    monkeypatch.setattr(tool, "REPO_ROOT", root)
    return root


def make_session(**overrides: Any) -> dict[str, Any]:
    return {
        "schema_version": SESSION_SCHEMA_VERSION,
        "kind": SESSION_KIND,
        "collected": 10,
        "passed": 9,
        "failed": 0,
        "errors": 0,
        "skipped": 1,
        "collection_failed": False,
        "exit_status": 0,
        "first_failing_node_ids": [],
        "flaky_lines": [],
        **overrides,
    }


FAILED = make_session(
    passed=8,
    failed=1,
    exit_status=1,
    first_failing_node_ids=["tests/test_03.py::test_breaks"],
    flaky_lines=["FLAKY: tests/test_04.py::test_wobbles  (2 of 3)"],
)


class ShardSet:
    """One Python version's staged shards, laid out as the download step does."""

    def __init__(self, tool: ModuleType, tmp_path: Path, version: str) -> None:
        self.tool = tool
        self.tmp_path = tmp_path
        self.version = version
        self.artifacts = tmp_path / "artifacts"
        self.session_out = tmp_path / "out" / "session.json"
        self.reason_out = tmp_path / "out" / "reason.txt"
        self.timings_out = tmp_path / "out" / "shard_timings.json"
        self.partitions = tool.expected_partitions(version)

    def directory(self, index: int, attempt: int = 1) -> Path:
        return self.artifacts / (
            f"full-ci-shard-{self.version}-{index}-attempt-{attempt}"
        )

    def stage(
        self,
        index: int,
        session: dict[str, Any] | None = None,
        *,
        attempt: int = 1,
        coverage: Path | None = None,
        timings: Path | None = None,
    ) -> int:
        """Stage shard ``index`` through the command its job runs."""
        session = make_session() if session is None else session
        report = self.tmp_path / f"session-{index}.json"
        report.write_text(json.dumps(session), encoding="utf-8")
        directory = self.directory(index, attempt)
        write_full_ci_files(
            directory,
            ShardSpec(index=index, count=len(self.partitions)),
            self.partitions[index - 1],
            mode="cov" if self.version == "3.12" else "fast",
        )
        argv = {
            "--actual-python-version": self.version,
            "--attempt": attempt,
            "--checked-out-sha": SHA,
            "--coverage-file": coverage or self.tmp_path / "no-coverage",
            "--installed-core-version": CORE,
            "--outcome": "failure" if session.get("exit_status") else "success",
            "--python-version": self.version,
            "--run-id": RUN_ID,
            "--session-report": report,
            "--shard": index,
            "--shard-dir": directory,
            "--shards": len(self.partitions),
            "--timings-dir": timings or self.tmp_path / "no-timings",
        }
        return self.tool.main(
            ["stage", *(str(part) for item in argv.items() for part in item)]
        )

    def stage_all(self, *sessions: dict[str, Any]) -> None:
        for index, session in enumerate(sessions, start=1):
            assert self.stage(index, session) == 0

    def merge(self, *, attempt: int = 1, timings: bool = False) -> int:
        argv = {
            "--artifacts": self.artifacts,
            "--attempt": attempt,
            "--checked-out-sha": SHA,
            "--installed-core-version": CORE,
            "--invalid-reason-out": self.reason_out,
            "--python-version": self.version,
            "--run-id": RUN_ID,
            "--session-out": self.session_out,
        }
        if timings:
            argv["--timings-out"] = self.timings_out
        return self.tool.main(
            ["merge", *(str(part) for item in argv.items() for part in item)]
        )

    def session(self) -> dict[str, Any]:
        return json.loads(self.session_out.read_text(encoding="utf-8"))

    def evidence(self, writer: ModuleType) -> dict[str, Any]:
        """What the always-run evidence step writes after this merge."""
        out = self.tmp_path / "evidence.json"
        reason = self.reason_out.read_text() if self.reason_out.exists() else ""
        assert (
            writer.main(
                [
                    "--kind",
                    "pytest",
                    "--out",
                    str(out),
                    "--session-report",
                    str(self.session_out),
                    "--invalid-reason",
                    reason,
                    "--job-id",
                    "22",
                    "--job-name",
                    f"test ({self.version})",
                ]
            )
            == 0
        )
        return json.loads(out.read_text(encoding="utf-8"))


@pytest.fixture(name="shards")
def shards_fixture(tool: ModuleType, repo: Path, tmp_path: Path) -> ShardSet:
    return ShardSet(tool, tmp_path, "3.13")


def assert_invalid(shards: ShardSet, writer: ModuleType, reason: str) -> None:
    assert not shards.session_out.exists()
    evidence = shards.evidence(writer)
    assert evidence["invalid"] is True
    assert "passed" not in evidence
    assert reason in evidence["diagnostics"][0]


def edit_json(path: Path, **changes: Any) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**payload, **changes}), encoding="utf-8")
