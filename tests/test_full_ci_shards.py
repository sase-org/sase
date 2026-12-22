"""Tests for ``tools/full_ci_shards``, Full CI's shard handoff.

Every merge here goes through the real ``stage`` command, the real merge, and
the real qualification evidence writer, because the property that matters is
end to end: a shard set that is anything but complete and green must fail the
job *and* must not leave evidence that reads as a pass.
"""

from __future__ import annotations

import importlib.util
import json
import os
import runpy
import shutil
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._pytest_qualify_evidence import (
    SESSION_KIND,
    SESSION_SCHEMA_VERSION,
    QualifyEvidencePlugin,
)
from tests._test_selection_timings import write_timings
from tests._test_shards import (
    FULL_CI_SHARD_COUNTS,
    ShardSpec,
    write_full_ci_files,
)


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


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    return _load("full_ci_shards")


@pytest.fixture(scope="module")
def writer() -> ModuleType:
    return _load("write_qualification_evidence")


def _make_repo(root: Path, names: list[str]) -> Path:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return root


@pytest.fixture
def repo(tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = _make_repo(
        tmp_path / "repo",
        [
            *(f"tests/test_{index:02d}.py" for index in range(12)),
            "tests/ace/tui/visual/test_png.py",
        ],
    )
    monkeypatch.setattr(tool, "REPO_ROOT", root)
    return root


def _session(**overrides: Any) -> dict[str, Any]:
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


FAILED = _session(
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
        session = _session() if session is None else session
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


@pytest.fixture
def shards(tool: ModuleType, repo: Path, tmp_path: Path) -> ShardSet:
    return ShardSet(tool, tmp_path, "3.13")


# --------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------


def test_green_shards_become_one_green_session(
    shards: ShardSet, writer: ModuleType, tmp_path: Path
) -> None:
    shards.stage_all(_session(), _session(collected=5, passed=5, skipped=0))

    assert shards.merge() == 0

    merged = shards.session()
    # Exactly the shape an unsharded run writes, so nothing downstream forks.
    unsharded = QualifyEvidencePlugin(tmp_path / "unused.json")._payload(0)
    assert set(merged) == set(unsharded)
    assert (merged["collected"], merged["passed"], merged["skipped"]) == (15, 14, 1)
    assert merged["exit_status"] == 0
    evidence = shards.evidence(writer)
    assert "invalid" not in evidence
    assert evidence["collected"] == 15


def test_one_failing_shard_is_a_valid_red_session(
    shards: ShardSet, writer: ModuleType
) -> None:
    shards.stage_all(_session(), FAILED)

    assert shards.merge() == 1

    evidence = shards.evidence(writer)
    assert "invalid" not in evidence
    assert (evidence["collected"], evidence["failed"]) == (20, 1)
    assert evidence["exit_status"] == 1
    assert evidence["first_failing_node_ids"] == FAILED["first_failing_node_ids"]
    assert evidence["flaky_lines"] == FAILED["flaky_lines"]


@pytest.mark.parametrize(
    ("session", "exit_status", "collection_failed"),
    [
        (
            _session(collected=0, passed=0, skipped=0, exit_status=5),
            5,
            False,
        ),
        (
            _session(
                collected=0,
                passed=0,
                skipped=0,
                exit_status=2,
                collection_failed=True,
                first_failing_node_ids=["tests/test_03.py"],
            ),
            2,
            True,
        ),
        (_session(passed=8, errors=1, exit_status=1), 1, False),
        # A crashed worker fails the run without failing any test.
        (_session(exit_status=3), 3, False),
    ],
    ids=["zero-collected", "collection-error", "setup-error", "internal-error"],
)
def test_a_passing_shard_never_hides_a_broken_one(
    shards: ShardSet,
    writer: ModuleType,
    session: dict[str, Any],
    exit_status: int,
    collection_failed: bool,
) -> None:
    # The other shard's ordinary failure must not mask a worse exit status.
    shards.stage_all(FAILED if exit_status > 1 else _session(), session)

    assert shards.merge() == 1

    evidence = shards.evidence(writer)
    assert evidence["exit_status"] == exit_status
    assert evidence["collection_failed"] is collection_failed
    for node_id in session["first_failing_node_ids"]:
        assert node_id in evidence["first_failing_node_ids"]


@pytest.mark.parametrize(
    "session",
    [
        _session(collected=11),
        _session(failed=1, passed=8),
        _session(collection_failed=True),
        _session(collected=0, passed=0, skipped=0),
        _session(passed=-1, skipped=11),
        _session(passed="9"),
        _session(passed=True, skipped=9),
        _session(flaky_lines="FLAKY: x"),
        _session(kind="something_else"),
        _session(schema_version=99),
        {},
    ],
    ids=[
        "counts-do-not-add-up",
        "failure-with-exit-zero",
        "collection-error-with-exit-zero",
        "zero-with-exit-zero",
        "negative",
        "text-count",
        "boolean-count",
        "flaky-not-a-list",
        "wrong-kind",
        "wrong-schema",
        "empty",
    ],
)
def test_an_untrustworthy_session_is_invalid_evidence(
    shards: ShardSet, writer: ModuleType, session: dict[str, Any]
) -> None:
    shards.stage_all(_session(), session)

    assert shards.merge() == 1
    _assert_invalid(shards, writer, "shard 2: session.json")


def _assert_invalid(shards: ShardSet, writer: ModuleType, reason: str) -> None:
    assert not shards.session_out.exists()
    evidence = shards.evidence(writer)
    assert evidence["invalid"] is True
    assert "passed" not in evidence
    assert reason in evidence["diagnostics"][0]


# --------------------------------------------------------------------------
# The shard set
# --------------------------------------------------------------------------


def _edit(path: Path, **changes: Any) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**payload, **changes}), encoding="utf-8")


def _record(**changes: Any) -> Callable[[ShardSet], object]:
    return lambda shards: _edit(shards.directory(2) / "shard.json", **changes)


def _selection(**changes: Any) -> Callable[[ShardSet], object]:
    return lambda shards: _edit(shards.directory(2) / "files.json", **changes)


def _files(change: Callable[[ShardSet, list[str]], list[str]]) -> Any:
    def apply(shards: ShardSet) -> None:
        _edit(
            shards.directory(2) / "files.json",
            files=change(shards, list(shards.partitions[1])),
        )

    return apply


def _duplicate(shards: ShardSet) -> None:
    shutil.copytree(shards.directory(1), shards.artifacts / "another-copy")


def _corrupt(name: str) -> Callable[[ShardSet], object]:
    return lambda shards: (shards.directory(2) / name).write_text("{not json")


def _remove(name: str) -> Callable[[ShardSet], object]:
    return lambda shards: (shards.directory(2) / name).unlink()


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (lambda s: shutil.rmtree(s.directory(2)), "no usable report for shard(s) 2"),
        (lambda s: shutil.rmtree(s.artifacts), "no usable report for shard(s) 1, 2"),
        (_duplicate, "duplicates shard 1"),
        (_record(shard=1), "files.json shard is 2, expected 1"),
        (_record(shard=3), "shard 3 is not in 1..2"),
        (_record(shards=4), "shards is 4, expected 2"),
        (_record(attempt=2), "attempt is 2, expected 1"),
        (_record(run_id=699), "run_id is 699"),
        (_record(checked_out_sha="b" * 40), "checked_out_sha is"),
        (_record(python_version="3.14"), "python_version is '3.14'"),
        (_record(actual_python_version="3.12"), "actual_python_version is '3.12'"),
        (_record(installed_core_version="0.1.0"), "installed_core_version is '0.1.0'"),
        (_record(outcome="cancelled"), "concluded 'cancelled'"),
        (_record(outcome="skipped"), "concluded 'skipped'"),
        (_corrupt("shard.json"), "shard.json is unreadable"),
        (_corrupt("files.json"), "files.json is unreadable"),
        (_corrupt("session.json"), "session.json is unreadable"),
        (_remove("shard.json"), "shard.json is missing"),
        (_remove("files.json"), "files.json is missing"),
        (_remove("session.json"), "session.json is missing"),
        (_selection(mode="cov"), "mode is 'cov', expected 'fast'"),
        (_selection(files=None), "no usable file list"),
        (_files(lambda _s, files: files[1:]), "missing 1"),
        (_files(lambda _s, files: [*files, files[0]]), "instead of its planned"),
        (_files(lambda s, files: [*files, s.partitions[0][0]]), "unplanned 1"),
        (_files(lambda s, _files: list(s.partitions[0])), "instead of its planned"),
    ],
    ids=[
        "missing-shard",
        "nothing-uploaded",
        "duplicate-shard",
        "relabelled-as-another",
        "index-out-of-range",
        "wrong-width",
        "stale-attempt",
        "other-run",
        "other-commit",
        "other-version",
        "wrong-interpreter",
        "mixed-core",
        "cancelled",
        "tests-never-ran",
        "corrupt-record",
        "corrupt-selection",
        "corrupt-session",
        "no-record",
        "no-selection",
        "no-session",
        "wrong-recipe",
        "no-file-list",
        "omitted-file",
        "repeated-file",
        "overlapping-file",
        "another-shards-files",
    ],
)
def test_anything_but_the_planned_shard_set_fails_closed(
    shards: ShardSet,
    writer: ModuleType,
    damage: Callable[[ShardSet], object],
    reason: str,
) -> None:
    shards.stage_all(_session(), _session())
    damage(shards)

    assert shards.merge() == 1
    _assert_invalid(shards, writer, reason)


def test_a_partial_rerun_asks_for_a_fresh_run(
    shards: ShardSet, writer: ModuleType
) -> None:
    """Rerunning only the red shard leaves its siblings on the old attempt."""
    shards.stage_all(_session(), FAILED)
    assert shards.merge() == 1
    shutil.rmtree(shards.artifacts)
    assert shards.stage(2, attempt=2) == 0

    assert shards.merge(attempt=2) == 1

    # The first attempt's red session does not survive to be uploaded again.
    _assert_invalid(shards, writer, "start a fresh Full CI run for the same commit")


def test_a_new_test_file_belongs_to_exactly_one_shard(
    tool: ModuleType, repo: Path, tmp_path: Path
) -> None:
    before = ShardSet(tool, tmp_path, "3.13")
    before.stage_all(_session(), _session())
    (repo / "tests" / "test_added_later.py").touch()

    planned = [name for part in tool.expected_partitions("3.13") for name in part]

    assert planned.count("tests/test_added_later.py") == 1
    assert not any("/visual/" in name for name in planned)
    # Shards staged from a tree without the file no longer cover the suite.
    assert before.merge() == 1


def test_stage_reports_missing_inputs_but_still_stages_the_rest(
    tool: ModuleType, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shards = ShardSet(tool, tmp_path, "3.12")

    assert shards.stage(1) == 1

    assert "cannot stage coverage-3.12-shard-1.sqlite" in capsys.readouterr().out
    assert {path.name for path in shards.directory(1).iterdir()} == {
        "files.json",
        "session.json",
        "shard.json",
    }


def test_stage_needs_nothing_but_the_standard_library() -> None:
    """It has to report shards whose dependency setup failed."""
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            "import runpy, sys; sys.argv = ['full_ci_shards', 'stage', '--help']; "
            f"runpy.run_path({str(ROOT / 'tools' / 'full_ci_shards')!r}, "
            "run_name='__main__')",
        ],
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr


# --------------------------------------------------------------------------
# Coverage
# --------------------------------------------------------------------------


_WIDTH = FULL_CI_SHARD_COUNTS["3.12"]


def test_shard_coverage_ignores_temporary_sase_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rebase import tests load a second package named sase in-process."""
    from coverage import Coverage

    monkeypatch.chdir(tmp_path)
    source = tmp_path / "src/sase/parts.py"
    other = tmp_path / "repo/src/sase/chain0.py"
    for module in (source, other):
        module.parent.mkdir(parents=True)
        module.write_text("value = 1\n")

    cov = Coverage(data_file=None, config_file=str(ROOT / "pyproject.toml"))
    with cov.collect():
        runpy.run_path(str(source), run_name="sase.parts")
        runpy.run_path(str(other), run_name="sase.chain0")

    data = cov.get_data()
    assert data.lines(str(source)) == [1]
    assert str(other) not in data.measured_files()


def _branchy_module(*, cold_lines: int) -> str:
    """One function per shard, each with a branch, plus code no shard runs."""
    functions = [
        f"def part_{index}(value):\n"
        "    if value:\n"
        + "".join(f"        value += {step}\n" for step in range(5))
        + "        return value\n"
        "    return None\n"
        for index in range(1, _WIDTH + 1)
    ]
    cold = "def never_called(value):\n" + "    value += 1\n" * cold_lines
    return "\n".join([*functions, cold]) + "\n"


def _measure(root: Path, index: int, output: Path, *, branch: bool = True) -> None:
    """Really run shard ``index``'s part of the module under coverage."""
    driver = root / f"driver_{index}.py"
    driver.write_text(
        f"from sase.parts import part_{index}\npart_{index}(1)\npart_{index}(0)\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COV_", "COVERAGE_"))
    }
    subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            "--rcfile=/dev/null",
            *(["--branch"] if branch else []),
            "--source=src/sase",
            f"--data-file={output}",
            str(driver),
        ],
        cwd=root,
        env={**environment, "PYTHONPATH": str(root / "src")},
        check=True,
        capture_output=True,
        timeout=60,
    )


def _coverage_repo(root: Path, *, cold_lines: int) -> Path:
    _make_repo(root, [f"tests/test_{index:02d}.py" for index in range(8)])
    package = root / "src" / "sase"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "parts.py").write_text(_branchy_module(cold_lines=cold_lines))
    (root / "pyproject.toml").write_text(
        '[tool.coverage.run]\nsource_pkgs = ["sase"]\nbranch = true\n'
        'parallel = true\nomit = ["**/__init__.py"]\n'
    )
    databases = root / "databases"
    databases.mkdir()
    with ThreadPoolExecutor(max_workers=_WIDTH) as pool:
        list(
            pool.map(
                lambda index: _measure(root, index, databases / f"{index}.sqlite"),
                range(1, _WIDTH + 1),
            )
        )
    return root


@pytest.fixture(scope="module")
def covered_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _coverage_repo(tmp_path_factory.mktemp("covered") / "repo", cold_lines=2)


@pytest.fixture(scope="module")
def cold_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _coverage_repo(tmp_path_factory.mktemp("cold") / "repo", cold_lines=200)


def _staged_coverage(
    tool: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: Path
) -> ShardSet:
    monkeypatch.setattr(tool, "REPO_ROOT", root)
    # A test run under coverage must not redirect the merge's own database.
    monkeypatch.setenv("COVERAGE_FILE", str(tmp_path / "ambient-coverage"))
    for name in ("coverage.xml", "htmlcov"):
        path = root / name
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    shards = ShardSet(tool, tmp_path, "3.12")
    for index in range(1, _WIDTH + 1):
        database = root / "databases" / f"{index}.sqlite"
        assert shards.stage(index, coverage=database) == 0
    return shards


def _percent(root: Path, database: Path) -> int:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "report",
            "--format=total",
            f"--data-file={database}",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return int(result.stdout)


def test_complementary_shards_pass_the_threshold_only_together(
    tool: ModuleType,
    writer: ModuleType,
    covered_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    shards = _staged_coverage(tool, monkeypatch, tmp_path, covered_repo)
    for index in range(1, _WIDTH + 1):
        assert _percent(covered_repo, covered_repo / f"databases/{index}.sqlite") < 50

    assert shards.merge() == 0

    # The three reports an unsharded `just test-cov` produces, once each.
    assert (covered_repo / "coverage.xml").is_file()
    assert (covered_repo / "htmlcov" / "index.html").is_file()
    assert capfd.readouterr().out.count("TOTAL") == 1
    assert shards.evidence(writer)["exit_status"] == 0
    assert not (tmp_path / "ambient-coverage").exists()


def test_a_union_below_the_threshold_fails_like_an_unsharded_run(
    tool: ModuleType,
    writer: ModuleType,
    cold_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shards = _staged_coverage(tool, monkeypatch, tmp_path, cold_repo)

    assert shards.merge() == 1

    # Reports still appear, and the evidence is red though every test passed.
    assert (cold_repo / "coverage.xml").is_file()
    evidence = shards.evidence(writer)
    assert (evidence["failed"], evidence["exit_status"]) == (0, 1)


def _line_only(root: Path, target: Path) -> None:
    target.unlink()
    _measure(root, 3, target, branch=False)


@pytest.mark.parametrize(
    ("damage", "problem"),
    [
        (lambda _root, target: target.unlink(), "is missing"),
        (lambda _root, target: target.write_bytes(b"not sqlite" * 99), "unreadable"),
        (lambda _root, target: target.write_bytes(b""), "measured no files"),
        (_line_only, "no branch data"),
        (
            lambda root, target: shutil.copyfile(root / "databases/1.sqlite", target),
            "repeats another shard's",
        ),
    ],
    ids=["missing", "corrupt", "empty", "line-only", "duplicate"],
)
def test_one_unusable_database_fails_the_leg_without_a_partial_report(
    tool: ModuleType,
    writer: ModuleType,
    covered_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    damage: Callable[[Path, Path], object],
    problem: str,
) -> None:
    """`coverage combine` alone would warn, skip the file, and carry on."""
    shards = _staged_coverage(tool, monkeypatch, tmp_path, covered_repo)
    damage(covered_repo, shards.directory(3) / "coverage-3.12-shard-3.sqlite")

    assert shards.merge() == 1

    output = capfd.readouterr().out
    assert "shard 3: coverage database" in output
    assert problem in output
    assert not (covered_repo / "coverage.xml").exists()
    assert shards.evidence(writer)["exit_status"] == 1


def test_coverage_of_another_source_tree_is_refused(
    tool: ModuleType,
    covered_repo: Path,
    cold_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    shards = _staged_coverage(tool, monkeypatch, tmp_path, covered_repo)
    shutil.copyfile(
        cold_repo / "databases" / "2.sqlite",
        shards.directory(2) / "coverage-3.12-shard-2.sqlite",
    )

    assert shards.merge() == 1
    assert "outside src/sase" in capfd.readouterr().out


# --------------------------------------------------------------------------
# Timings
# --------------------------------------------------------------------------


@pytest.fixture
def timed(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ShardSet:
    """Two green 3.14 shards timed on different runners, 1,000 files in all."""
    root = _make_repo(
        tmp_path / "timed", [f"tests/test_{index:04d}.py" for index in range(1000)]
    )
    monkeypatch.setattr(tool, "REPO_ROOT", root)
    shards = ShardSet(tool, tmp_path, "3.14")
    for index in (1, 2):
        _stage_timed(shards, index)
    return shards


def _seconds(path: str) -> float:
    return 0.5 + int(Path(path).stem.removeprefix("test_")) / 7


def _stage_timed(
    shards: ShardSet, index: int, session: dict[str, Any] | None = None
) -> None:
    directory = shards.tmp_path / f"timings-{index}"
    shutil.rmtree(directory, ignore_errors=True)
    write_timings(
        directory,
        {path: _seconds(path) for path in shards.partitions[index - 1]},
        mode="fast",
        host=f"runner-{index}",
    )
    assert shards.stage(index, session, timings=directory) == 0


def test_timings_from_two_runners_fold_once_into_the_whole_suite_table(
    tool: ModuleType, timed: ShardSet, tmp_path: Path
) -> None:
    assert timed.merge(timings=True) == 0

    table = json.loads(timed.timings_out.read_text(encoding="utf-8"))
    # The oracle: one host having measured the whole suite itself. Taking the
    # top 800 per shard, or averaging two defaults, would not match it.
    whole = tmp_path / "whole"
    everything = {path: _seconds(path) for part in timed.partitions for path in part}
    write_timings(whole, everything, mode="fast", host="one-host")
    expected = tool._load_refresh_tool().build_shard_timings(
        host="one-host", source_directory=whole, repo_root=tool.REPO_ROOT
    )
    assert table["measured_file_count"] == 1000
    assert len(table["durations"]) == 800
    assert table["host"] == "runner-1+runner-2"
    for key in ("schema", "measured_file_count", "default_duration", "durations"):
        assert table[key] == expected[key]
    assert set(table) == set(expected)


def test_a_red_but_finished_suite_still_publishes_timings(timed: ShardSet) -> None:
    _stage_timed(timed, 2, FAILED)

    assert timed.merge(timings=True) == 1
    assert timed.timings_out.is_file()


@pytest.mark.parametrize(
    "durations",
    [
        {},
        {"tests/test_0000.py": -1.0},
        {"tests/test_0000.py": "fast"},
        {"tests/test_0000.py": True},
        {"tests/test_not_in_this_shard.py": 1.0},
    ],
    ids=["empty", "negative", "text", "boolean", "unplanned"],
)
def test_a_bad_recording_publishes_nothing_but_stays_green(
    timed: ShardSet, durations: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    index = 1 if "tests/test_0000.py" in timed.partitions[0] else 2
    _edit(
        timed.directory(index) / "timings.json",
        durations=durations,
        file_count=len(durations),
    )

    assert timed.merge(timings=True) == 0
    assert not timed.timings_out.exists()
    assert "::warning::shard timings not published" in capsys.readouterr().out


def test_an_interrupted_shard_never_publishes_a_partial_table(timed: ShardSet) -> None:
    _stage_timed(timed, 2, _session(exit_status=2))

    assert timed.merge(timings=True) == 1
    assert not timed.timings_out.exists()


def test_timings_are_published_only_when_asked_for(timed: ShardSet) -> None:
    """The workflow asks on master alone."""
    assert timed.merge() == 0
    assert not timed.timings_out.exists()
