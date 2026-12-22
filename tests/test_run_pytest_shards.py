"""Tests for `SASE_TEST_SHARD` support wired into `tools/run_pytest`.

The master gate and Full CI's shard jobs are the only callers that set
`SASE_TEST_SHARD`; every other caller must see identical behavior whether it is
unset or explicitly empty. Full CI also sets `SASE_FULL_CI_SHARD_DIR`, which is
what admits a coverage shard and leaves the visual suites out of the split.
These tests pin that boundary, plus the health/timings recording split a
sharded run needs: a shard is partial evidence about the whole suite, so its
failures must not land in the durable selection-health store, but its
per-test durations are exactly as valid as the whole lane's and must still
refresh the timing tables.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType

import pytest

from tests._run_pytest_fixtures import (
    isolate_run_pytest_environment,  # noqa: F401 (registers autouse env-isolation fixture)
    load_run_pytest,
)
from tests._test_selection_health_store import STORE_ENV


# Deliberately not `pytest.mark.contract`, unlike its `test_run_pytest_*.py`
# siblings: tests/test_contract_manifest.py caps the curated set at a
# measured serial-second budget, and adding to it is its own curation
# decision (see plans/202608/test_suite_tier1.md), not a side effect of
# adding sharding. This module still reaches every scoped or full-lane run
# that touches tools/run_pytest or tests/_test_shards.py.


class _ExecCalled(Exception):
    pass


def _prepare(
    runner: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(STORE_ENV, str(tmp_path / "health-store"))
    monkeypatch.setenv(runner.PYTEST_TMPDIR_ENV, str(tmp_path / "scratch"))
    monkeypatch.delenv(runner.HEALTH_DISABLED_ENV, raising=False)
    monkeypatch.setattr(runner, "_parallel_worker_grant", lambda: (2, None))


def _capture_command(
    runner: ModuleType, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> list[str]:
    observed: dict[str, object] = {}

    def _execv(_executable: str, command: list[str]) -> None:
        observed["command"] = command
        raise _ExecCalled

    monkeypatch.setattr(runner.os, "execv", _execv)
    with pytest.raises(_ExecCalled):
        runner.main(argv)
    command = observed["command"]
    assert isinstance(command, list)
    return command


def _forbid_launch(runner: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected_execv(_executable: str, _command: list[str]) -> None:
        raise AssertionError("run_pytest launched pytest unexpectedly")

    def _unexpected_run(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("run_pytest launched pytest unexpectedly")

    monkeypatch.setattr(runner.os, "execv", _unexpected_execv)
    monkeypatch.setattr(runner.subprocess, "run", _unexpected_run)


def test_valid_shard_spec_selects_and_appends_the_assigned_shard_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    monkeypatch.setenv(runner.SHARD_ENV, "1/6")

    command = _capture_command(runner, monkeypatch, ["fast"])

    files = runner.discover_test_files(runner.REPO_ROOT)
    table = runner.load_shard_timings(runner.REPO_ROOT / runner.DEFAULT_TIMINGS_PATH)
    expected = runner.shard_files(files, runner.ShardSpec(index=1, count=6), table)

    assert expected.files
    assert command[-len(expected.files) :] == list(expected.files)
    assert runner.HEALTH_PLUGIN_MODULE not in command

    stderr = capsys.readouterr().err
    assert "shard 1/6:" in stderr


@pytest.mark.parametrize(
    "value",
    ["0/6", "7/6", "abc", "1-6", "1/6/2", "1/0"],
)
def test_malformed_or_out_of_range_shard_specs_are_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    _forbid_launch(runner, monkeypatch)
    monkeypatch.setenv(runner.SHARD_ENV, value)

    assert runner.main(["fast"]) == int(pytest.ExitCode.USAGE_ERROR)


@pytest.mark.parametrize("mode", ["cov", "slow", "terminal-smoke"])
def test_sharding_is_only_supported_in_fast_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    _forbid_launch(runner, monkeypatch)
    monkeypatch.setenv(runner.SHARD_ENV, "1/2")

    assert runner.main([mode]) == int(pytest.ExitCode.USAGE_ERROR)


def test_sharding_rejects_an_explicit_test_selector(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    _forbid_launch(runner, monkeypatch)
    monkeypatch.setenv(runner.SHARD_ENV, "1/2")

    assert runner.main(["fast", "tests/test_run_pytest_shards.py"]) == int(
        pytest.ExitCode.USAGE_ERROR
    )


@pytest.mark.parametrize("value", [None, ""])
def test_unset_or_empty_shard_env_preserves_existing_fast_mode_behavior(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str | None
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    if value is None:
        monkeypatch.delenv(runner.SHARD_ENV, raising=False)
    else:
        monkeypatch.setenv(runner.SHARD_ENV, value)

    command = _capture_command(runner, monkeypatch, ["fast"])

    # Unsharded fast mode still arms both the full-lane health recorder and
    # the timings recorder, in that order -- see test_run_pytest_health.py.
    assert command[-2:] == ["-p", runner.HEALTH_PLUGIN_MODULE]
    assert runner.TIMINGS_PLUGIN_MODULE in command


def test_sharded_run_suppresses_full_lane_health_recording(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    monkeypatch.setenv(runner.SHARD_ENV, "1/6")

    command = _capture_command(runner, monkeypatch, ["fast"])

    assert runner.HEALTH_PLUGIN_MODULE not in command
    assert runner.os.environ.get(runner.RECORD_ENV) is None


def test_sharded_run_still_records_per_file_timings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    monkeypatch.setenv(runner.SHARD_ENV, "2/6")

    command = _capture_command(runner, monkeypatch, ["fast"])

    assert runner.TIMINGS_PLUGIN_MODULE in command
    assert runner.os.environ.get(runner.TIMINGS_RECORD_ENV) is not None


# --------------------------------------------------------------------------
# Full CI shards
# --------------------------------------------------------------------------


_FULL_CI_LANES = [("fast", 2), ("cov", 4)]


def _full_ci_shard(
    runner: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
    spec: str,
) -> tuple[list[str], dict[str, object]]:
    """The command and recorded selection of one Full CI shard."""
    directory = tmp_path / f"shard-{mode}-{spec.replace('/', '-of-')}"
    monkeypatch.setenv(runner.SHARD_ENV, spec)
    monkeypatch.setenv(runner.FULL_CI_SHARD_DIR_ENV, str(directory))
    command = _capture_command(runner, monkeypatch, [mode])
    return command, json.loads((directory / "files.json").read_text())


@pytest.mark.parametrize(("mode", "count"), _FULL_CI_LANES)
def test_full_ci_shards_partition_every_nonvisual_file_and_record_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str, count: int
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)

    covered: list[str] = []
    for index in range(1, count + 1):
        command, record = _full_ci_shard(
            runner, monkeypatch, tmp_path, mode, f"{index}/{count}"
        )
        files = record["files"]
        assert isinstance(files, list) and files
        assert command[-len(files) :] == files
        assert (record["mode"], record["shard"], record["shards"]) == (
            mode,
            index,
            count,
        )
        assert command[command.index("-m", 3) + 1] == runner.FAST_MARKER_EXPRESSION
        assert runner.HEALTH_PLUGIN_MODULE not in command
        covered.extend(files)

    everything = runner.discover_test_files(runner.REPO_ROOT)
    visual = [path for path in everything if path.startswith(runner.VISUAL_TEST_PATHS)]
    assert visual
    assert sorted(covered) == sorted(set(everything) - set(visual))


def test_a_coverage_shard_defers_reports_and_threshold_to_the_merge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)

    whole = _capture_command(runner, monkeypatch, ["cov"])
    shard, _ = _full_ci_shard(runner, monkeypatch, tmp_path, "cov", "1/4")

    def coverage_options(command: list[str]) -> list[str]:
        return [arg for arg in command if arg.startswith("--cov")]

    assert coverage_options(whole) == [
        "--cov=src/sase",
        "--cov-branch",
        "--cov-report=term-missing:skip-covered",
        "--cov-report=html",
        "--cov-report=xml",
        "--cov-fail-under=50",
    ]
    assert coverage_options(shard) == [
        "--cov=src/sase",
        "--cov-branch",
        "--cov-report=",
    ]


@pytest.mark.parametrize(
    "mode",
    [
        "scoped",
        "cost",
        "contention",
        "cov-contexts",
        "slow",
        "visual",
        "terminal-smoke",
        "ace-page-group-isolated",
    ],
)
def test_full_ci_sharding_refuses_every_other_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    _forbid_launch(runner, monkeypatch)
    monkeypatch.setenv(runner.SHARD_ENV, "1/2")
    monkeypatch.setenv(runner.FULL_CI_SHARD_DIR_ENV, str(tmp_path / "out"))

    assert runner.main([mode]) == int(pytest.ExitCode.USAGE_ERROR)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "extra",
    [
        ["tests/test_run_pytest_shards.py"],
        ["tests/test_run_pytest_shards.py::test_x"],
        ["-k", "shard"],
        ["--deselect=tests/test_run_pytest_shards.py"],
    ],
)
def test_full_ci_sharding_refuses_to_narrow_its_recorded_selection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: list[str]
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    _forbid_launch(runner, monkeypatch)
    monkeypatch.setenv(runner.SHARD_ENV, "1/2")
    monkeypatch.setenv(runner.FULL_CI_SHARD_DIR_ENV, str(tmp_path / "out"))

    assert runner.main(["fast", *extra]) == int(pytest.ExitCode.USAGE_ERROR)


def test_full_ci_directory_without_a_shard_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Otherwise a lost shard setting would run the whole suite as one shard."""
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    _forbid_launch(runner, monkeypatch)
    monkeypatch.setenv(runner.FULL_CI_SHARD_DIR_ENV, str(tmp_path / "out"))

    assert runner.main(["fast"]) == int(pytest.ExitCode.USAGE_ERROR)


def test_full_ci_shard_settings_do_not_reach_nested_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    timings = tmp_path / "timings"
    monkeypatch.setenv(runner.TIMINGS_DIR_ENV, str(timings))

    _full_ci_shard(runner, monkeypatch, tmp_path, "fast", "1/2")

    # The outer recorder keeps its directory through its own request, which
    # the plugin consumes; nothing the suite launches inherits any of it.
    request = json.loads(os.environ[runner.TIMINGS_RECORD_ENV])
    assert request["directory"] == str(timings)
    for name in (
        runner.SHARD_ENV,
        runner.FULL_CI_SHARD_DIR_ENV,
        runner.TIMINGS_DIR_ENV,
    ):
        assert name not in os.environ


def test_master_gate_shards_are_unchanged_by_full_ci_support(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    monkeypatch.setenv(runner.TIMINGS_DIR_ENV, str(tmp_path / "timings"))
    monkeypatch.setenv(runner.SHARD_ENV, "3/8")

    command = _capture_command(runner, monkeypatch, ["fast"])

    shard = runner.shard_files(
        runner.discover_test_files(runner.REPO_ROOT),
        runner.ShardSpec(index=3, count=8),
        runner.load_shard_timings(runner.REPO_ROOT / runner.DEFAULT_TIMINGS_PATH),
    )
    assert command[-len(shard.files) :] == list(shard.files)
    assert os.environ[runner.SHARD_ENV] == "3/8"
    assert os.environ[runner.TIMINGS_DIR_ENV] == str(tmp_path / "timings")


def _collected_nodes(command: list[str], repo: Path) -> set[str]:
    """What pytest really collects for a runner command, without xdist."""
    workers = command.index("-n")
    serial = [
        *command[:workers],
        *(arg for arg in command[workers + 2 :] if not arg.startswith("--dist=")),
    ]
    environment = {
        key: value for key, value in os.environ.items() if key != "PYTEST_ADDOPTS"
    }
    # The 3.12 commands measure coverage. Collectors run side by side in one repo,
    # so with the default `.coverage` one can read another's half-written database.
    with tempfile.TemporaryDirectory() as coverage_dir:
        environment["COVERAGE_FILE"] = str(Path(coverage_dir) / ".coverage")
        result = subprocess.run(
            [*serial, "--collect-only", "-q", "-p", "no:cacheprovider"],
            cwd=repo,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    # 5: every test in this shard's files is excluded by the marker expression.
    assert result.returncode in {0, 5}, result.stdout + result.stderr
    return {line for line in result.stdout.splitlines() if "::" in line}


def test_full_ci_shards_collect_exactly_the_unsharded_tests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Real collection over a small repo: markers, visual suites, new files."""
    repo = tmp_path / "repo"
    sources = {
        "tests/test_plain.py": "def test_a(): pass\ndef test_b(): pass\n",
        "tests/test_marked.py": (
            "import pytest\n"
            "def test_fast(): pass\n"
            "@pytest.mark.slow\ndef test_slow(): pass\n"
            "@pytest.mark.visual\ndef test_visual(): pass\n"
        ),
        "tests/nested/deep/test_plain.py": "def test_nested(): pass\n",
        "tests/test_more.py": "class TestMore:\n    def test_method(self): pass\n",
        # Absent from the timing table, as any newly added file is.
        "tests/nested/test_brand_new.py": "def test_new(): pass\n",
        # Unmarked on purpose: only the path keeps these out.
        "tests/ace/tui/visual/test_png.py": "def test_unmarked_png(): pass\n",
        "tests/pager/visual/test_png.py": "def test_unmarked_pager(): pass\n",
        "tests/shard_timings.json": json.dumps(
            {
                "schema": 1,
                "default_duration": 1.0,
                "durations": {"tests/test_plain.py": 9.0, "tests/test_marked.py": 4.0},
            }
        ),
        "src/sase/__init__.py": "",
        "pyproject.toml": (
            "[tool.pytest.ini_options]\n"
            'testpaths = ["tests"]\n'
            'addopts = ["--import-mode=importlib"]\n'
            'markers = ["slow: slow", "visual: visual"]\n'
        ),
    }
    for name, text in sources.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    runner = load_run_pytest()
    _prepare(runner, monkeypatch, tmp_path)
    monkeypatch.setattr(runner, "REPO_ROOT", repo)
    monkeypatch.setenv(runner.HEALTH_DISABLED_ENV, "1")
    monkeypatch.setenv("SASE_TEST_SELECTION_TIMINGS_DISABLED", "1")

    unsharded = _capture_command(runner, monkeypatch, ["fast"])
    lanes = {
        mode: [
            _full_ci_shard(runner, monkeypatch, tmp_path, mode, f"{index}/{count}")[0]
            for index in range(1, count + 1)
        ]
        for mode, count in _FULL_CI_LANES
    }
    commands = [unsharded, *(command for group in lanes.values() for command in group)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        whole, *shards = pool.map(lambda item: _collected_nodes(item, repo), commands)

    assert whole == {
        "tests/test_plain.py::test_a",
        "tests/test_plain.py::test_b",
        "tests/test_marked.py::test_fast",
        "tests/nested/deep/test_plain.py::test_nested",
        "tests/test_more.py::TestMore::test_method",
        "tests/nested/test_brand_new.py::test_new",
    }
    for group in (shards[:2], shards[2:]):
        assert set().union(*group) == whole
        assert sum(map(len, group)) == len(whole)
