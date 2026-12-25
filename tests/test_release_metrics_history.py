"""History readers, job attachment, and metrics tool paths."""

from __future__ import annotations

import json

import pytest

from tests._release_metrics_helpers import (
    ROOT,
    metrics_fixture,  # registers the metrics fixture
)


def test_pypi_history_requires_timestamps_digests_and_yank_state(metrics) -> None:
    response = {
        "releases": {
            "1.0.0": [
                {
                    "filename": "sase-1.0.0.tar.gz",
                    "digests": {"sha256": "a" * 64},
                    "yanked": False,
                    "upload_time_iso_8601": "2026-10-20T00:00:00Z",
                }
            ]
        }
    }
    rows = metrics.pypi_history(response, "sase")
    assert rows[0]["version"] == "1.0.0"
    invalid = json.loads(json.dumps(response))
    invalid["releases"]["1.0.0"][0].pop("upload_time_iso_8601")
    with pytest.raises(metrics.MetricsError):
        metrics.pypi_history(invalid, "sase")


def test_commit_range_reader_subtracts_base_reachability_without_compare_cap() -> None:
    from _release_watch_facts import ReleaseFactsReader

    reader = object.__new__(ReleaseFactsReader)

    def read_commits(*, branch, **_kwargs):
        rows = [
            {
                "sha": "a" * 40,
                "committed_at": "2026-10-19T00:00:00Z",
            }
        ]
        if branch == "v1.1.0":
            rows.append(
                {
                    "sha": "b" * 40,
                    "committed_at": "2026-10-20T00:00:00Z",
                }
            )
        return rows

    reader.read_commits = read_commits
    result = reader.read_commits_between_refs(
        "v1.0.0",
        "v1.1.0",
        since="2026-10-01T00:00:00Z",
        until="2026-10-21T00:00:00Z",
    )
    assert result == [{"sha": "b" * 40, "committed_at": "2026-10-20T00:00:00Z"}]


def test_job_reads_retry_transient_github_server_errors(metrics, monkeypatch) -> None:
    class Facts:
        attempts = 0

        @staticmethod
        def read_jobs(_run_id, _attempt):
            from _release_watch_transport import ReleaseTransportError

            Facts.attempts += 1
            if Facts.attempts == 1:
                raise ReleaseTransportError("jobs", "HTTP 502")
            return [{"name": "lint", "conclusion": "success"}]

    monkeypatch.setattr(metrics.time, "sleep", lambda _delay: None)
    rows = [{"sha": "a" * 40, "run_id": "1", "attempt": 1}]
    result = metrics._attach_jobs(rows, {"a" * 40}, Facts())
    assert Facts.attempts == 2
    assert result[0]["jobs"] == [{"name": "lint", "conclusion": "success"}]


def test_tag_history_includes_commit_timestamp_for_burned_version_metric() -> None:
    from _release_watch_facts import ReleaseFactsReader

    reader = object.__new__(ReleaseFactsReader)
    reader._all_release_records = lambda: []
    reader._tag_refs = lambda: [("v1.0.0", "a" * 40)]
    reader._api = lambda _path: {
        "commit": {"committer": {"date": "2026-10-15T00:00:00Z"}}
    }
    assert reader.read_tags(
        since="2026-10-01T00:00:00Z", until="2026-10-20T00:00:00Z"
    ) == [
        {
            "name": "v1.0.0",
            "peeled_sha": "a" * 40,
            "committed_at": "2026-10-15T00:00:00Z",
            "has_manifest": False,
        }
    ]


def test_metrics_tool_paths_are_present() -> None:
    assert (ROOT / "tools" / "release_metrics").is_file()
    assert (ROOT / "tools" / "_release_metrics.py").is_file()
