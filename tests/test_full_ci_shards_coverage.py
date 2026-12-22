"""Full CI's merge combines shard coverage into one enforced report."""

from __future__ import annotations

import os
import runpy
import shutil
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType

import pytest

from tests._full_ci_shards_helpers import (
    ROOT,
    ShardSet,
    make_repo,
    tool_fixture,  # noqa: F401 (registers the tool fixture)
    writer_fixture,  # noqa: F401 (registers the writer fixture)
)
from tests._test_shards import FULL_CI_SHARD_COUNTS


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
    make_repo(root, [f"tests/test_{index:02d}.py" for index in range(8)])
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
