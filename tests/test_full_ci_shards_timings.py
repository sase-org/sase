"""Full CI's merge folds shard timings into one whole-suite table."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._full_ci_shards_helpers import (
    FAILED,
    ShardSet,
    edit_json,
    make_repo,
    make_session,
    tool_fixture,  # noqa: F401 (registers the tool fixture)
)
from tests._test_selection_timings import write_timings


@pytest.fixture
def timed(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ShardSet:
    """Two green 3.14 shards timed on different runners, 1,000 files in all."""
    root = make_repo(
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
    edit_json(
        timed.directory(index) / "timings.json",
        durations=durations,
        file_count=len(durations),
    )

    assert timed.merge(timings=True) == 0
    assert not timed.timings_out.exists()
    assert "::warning::shard timings not published" in capsys.readouterr().out


def test_an_interrupted_shard_never_publishes_a_partial_table(timed: ShardSet) -> None:
    _stage_timed(timed, 2, make_session(exit_status=2))

    assert timed.merge(timings=True) == 1
    assert not timed.timings_out.exists()


def test_timings_are_published_only_when_asked_for(timed: ShardSet) -> None:
    """The workflow asks on master alone."""
    assert timed.merge() == 0
    assert not timed.timings_out.exists()
