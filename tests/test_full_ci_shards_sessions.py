"""How Full CI's merge folds shard sessions into one trustworthy session."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._full_ci_shards_helpers import (
    FAILED,
    ShardSet,
    assert_invalid,
    make_session,
    repo_fixture,  # noqa: F401 (registers the repo fixture)
    shards_fixture,  # noqa: F401 (registers the shards fixture)
    tool_fixture,  # noqa: F401 (registers the tool fixture)
    writer_fixture,  # noqa: F401 (registers the writer fixture)
)
from tests._pytest_qualify_evidence import QualifyEvidencePlugin


def test_green_shards_become_one_green_session(
    shards: ShardSet, writer: ModuleType, tmp_path: Path
) -> None:
    shards.stage_all(make_session(), make_session(collected=5, passed=5, skipped=0))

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
    shards.stage_all(make_session(), FAILED)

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
            make_session(collected=0, passed=0, skipped=0, exit_status=5),
            5,
            False,
        ),
        (
            make_session(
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
        (make_session(passed=8, errors=1, exit_status=1), 1, False),
        # A crashed worker fails the run without failing any test.
        (make_session(exit_status=3), 3, False),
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
    shards.stage_all(FAILED if exit_status > 1 else make_session(), session)

    assert shards.merge() == 1

    evidence = shards.evidence(writer)
    assert evidence["exit_status"] == exit_status
    assert evidence["collection_failed"] is collection_failed
    for node_id in session["first_failing_node_ids"]:
        assert node_id in evidence["first_failing_node_ids"]


@pytest.mark.parametrize(
    "session",
    [
        make_session(collected=11),
        make_session(failed=1, passed=8),
        make_session(collection_failed=True),
        make_session(collected=0, passed=0, skipped=0),
        make_session(passed=-1, skipped=11),
        make_session(passed="9"),
        make_session(passed=True, skipped=9),
        make_session(flaky_lines="FLAKY: x"),
        make_session(kind="something_else"),
        make_session(schema_version=99),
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
    shards.stage_all(make_session(), session)

    assert shards.merge() == 1
    assert_invalid(shards, writer, "shard 2: session.json")
