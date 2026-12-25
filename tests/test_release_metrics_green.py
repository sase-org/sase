"""Release-green assessment uses the N1 inventory and exact SHA evidence."""

from __future__ import annotations

from types import ModuleType

import pytest

from tests._release_metrics_helpers import (
    ROOT,
    inventory,
    metrics_fixture,  # registers the metrics fixture
)


def _run(
    sha: str,
    workflow: str,
    *,
    jobs: list[dict[str, object]] | None = None,
    conclusion: str = "success",
) -> dict[str, object]:
    return {
        "sha": sha,
        "workflow": workflow,
        "run_id": sha[:5],
        "attempt": 1,
        "conclusion": conclusion,
        "url": f"https://example.test/{workflow}",
        "jobs": list(jobs or []),
    }


_VERSIONS = ("3.12", "3.13", "3.14")


def _checked_in_inventory(metrics: ModuleType) -> dict[str, object]:
    return metrics.load_inventory(ROOT / ".github" / "release-qualification.json")


def _full_ci_jobs(*, without: str = "") -> list[dict[str, object]]:
    """Full CI's job rows: every name carries the caller prefix."""
    names = [
        "full / lint",
        *(f"full / test ({version})" for version in _VERSIONS),
        *(f"full / test-shard ({version}, 1, 2)" for version in _VERSIONS),
    ]
    return [
        {"name": name, "conclusion": "success"} for name in names if name != without
    ]


def _exercise_jobs() -> list[dict[str, object]]:
    return [
        {"name": f"exercise ({os}, {artifact})", "conclusion": "success"}
        for os in ("ubuntu-latest", "macos-latest")
        for artifact in ("wheel", "sdist")
    ]


def test_release_green_requires_exact_sha_and_every_n1_blocker(metrics) -> None:
    sha = "a" * 40
    jobs = [
        {"name": "lint", "conclusion": "success"},
        {"name": "test (3.12)", "conclusion": "success"},
    ]
    exercise_jobs = [
        {"name": f"exercise (linux, {index})", "conclusion": "success"}
        for index in range(4)
    ]
    result = metrics.assess_release_green(
        sha,
        master_gate_runs=[_run(sha, "master-gate.yml")],
        full_ci_runs=[_run(sha, "full.yml", jobs=jobs)],
        release_runs=[_run(sha, "release.yml", jobs=exercise_jobs)],
        inventory=inventory(),
    )
    assert result["release_green"] is True

    missing_exercise = metrics.assess_release_green(
        sha,
        master_gate_runs=[_run(sha, "master-gate.yml")],
        full_ci_runs=[_run(sha, "full.yml", jobs=jobs)],
        release_runs=[_run(sha, "release.yml", jobs=exercise_jobs[:-1])],
        inventory=inventory(),
    )
    assert missing_exercise["release_green"] is False
    assert any(
        job["conclusion"] == "missing_or_red"
        for job in missing_exercise["evidence"]["n1_blocking_jobs"]
    )

    wrong_sha = "b" * 40
    wrong = metrics.assess_release_green(
        sha,
        master_gate_runs=[_run(wrong_sha, "master-gate.yml")],
        full_ci_runs=[_run(wrong_sha, "full.yml", jobs=jobs)],
        release_runs=[_run(wrong_sha, "release.yml", jobs=exercise_jobs)],
        inventory=inventory(),
    )
    assert wrong["release_green"] is False
    assert wrong["missing"] == ["master_gate", "full_ci", "n1_blocking_jobs"]


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_scheduled_and_dispatched_full_ci_count_equally(metrics, event: str) -> None:
    sha = "a" * 40
    full = {**_run(sha, "full.yml", jobs=_full_ci_jobs()), "event": event}

    result = metrics.assess_release_green(
        sha,
        master_gate_runs=[_run(sha, "master-gate.yml")],
        full_ci_runs=[full],
        release_runs=[_run(sha, "release.yml", jobs=_exercise_jobs())],
        inventory=_checked_in_inventory(metrics),
    )

    assert result["release_green"] is True
    assert result["evidence"]["full_ci"] == [full]
    # One aggregate job per version satisfies its blocker; no shard is counted.
    assert {
        row["id"]: row["passed"]
        for row in result["evidence"]["n1_blocking_jobs"]
        if row["id"].startswith("test-")
    } == {f"test-{version}": 1 for version in _VERSIONS}


@pytest.mark.parametrize(
    ("change", "missing"),
    [
        ("other_sha", ["full_ci", "n1_blocking_jobs"]),
        ("red_run", ["full_ci", "n1_blocking_jobs"]),
        ("shards_only", ["n1_blocking_jobs"]),
        ("missing_version", ["n1_blocking_jobs"]),
        ("missing_gate", ["master_gate"]),
        ("missing_exercise", ["n1_blocking_jobs"]),
    ],
)
def test_partial_full_ci_evidence_never_reads_as_release_green(
    metrics, change: str, missing: list[str]
) -> None:
    sha = "a" * 40
    jobs = _full_ci_jobs(
        without="full / test (3.13)" if change == "missing_version" else ""
    )
    if change == "shards_only":
        jobs = [job for job in jobs if " / test (" not in str(job["name"])]
    full = _run(
        "b" * 40 if change == "other_sha" else sha,
        "full.yml",
        jobs=jobs,
        conclusion="failure" if change == "red_run" else "success",
    )

    result = metrics.assess_release_green(
        sha,
        master_gate_runs=(
            [] if change == "missing_gate" else [_run(sha, "master-gate.yml")]
        ),
        full_ci_runs=[full],
        release_runs=(
            []
            if change == "missing_exercise"
            else [_run(sha, "release.yml", jobs=_exercise_jobs())]
        ),
        inventory=_checked_in_inventory(metrics),
    )

    assert result["release_green"] is False
    assert result["missing"] == missing
