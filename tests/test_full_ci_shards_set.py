"""Full CI's merge accepts only the complete, planned shard set."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._full_ci_shards_helpers import (
    FAILED,
    ROOT,
    ShardSet,
    assert_invalid,
    edit_json,
    make_session,
    repo_fixture,  # noqa: F401 (registers the repo fixture)
    shards_fixture,  # noqa: F401 (registers the shards fixture)
    tool_fixture,  # noqa: F401 (registers the tool fixture)
    writer_fixture,  # noqa: F401 (registers the writer fixture)
)


def _record(**changes: Any) -> Callable[[ShardSet], object]:
    return lambda shards: edit_json(shards.directory(2) / "shard.json", **changes)


def _selection(**changes: Any) -> Callable[[ShardSet], object]:
    return lambda shards: edit_json(shards.directory(2) / "files.json", **changes)


def _files(change: Callable[[ShardSet, list[str]], list[str]]) -> Any:
    def apply(shards: ShardSet) -> None:
        edit_json(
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
    shards.stage_all(make_session(), make_session())
    damage(shards)

    assert shards.merge() == 1
    assert_invalid(shards, writer, reason)


def test_a_partial_rerun_asks_for_a_fresh_run(
    shards: ShardSet, writer: ModuleType
) -> None:
    """Rerunning only the red shard leaves its siblings on the old attempt."""
    shards.stage_all(make_session(), FAILED)
    assert shards.merge() == 1
    shutil.rmtree(shards.artifacts)
    assert shards.stage(2, attempt=2) == 0

    assert shards.merge(attempt=2) == 1

    # The first attempt's red session does not survive to be uploaded again.
    assert_invalid(shards, writer, "start a fresh Full CI run for the same commit")


def test_a_new_test_file_belongs_to_exactly_one_shard(
    tool: ModuleType, repo: Path, tmp_path: Path
) -> None:
    before = ShardSet(tool, tmp_path, "3.13")
    before.stage_all(make_session(), make_session())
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
