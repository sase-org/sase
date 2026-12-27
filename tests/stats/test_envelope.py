"""Tests for the versioned ``sase stats`` JSON envelope."""

from __future__ import annotations

from sase.stats.envelope import (
    PROJECT_STATS_SCHEMA,
    STATS_ENVELOPE_SCHEMA_VERSION,
    project_stats_envelope,
)
from sase.stats.project.models import ProjectStatsTiming
from tests.stats._project_render_fixtures import one_project_view, with_freshness


def test_envelope_data_is_passthrough() -> None:
    view = one_project_view()
    envelope = project_stats_envelope(view)

    assert envelope["schema"] == PROJECT_STATS_SCHEMA
    assert envelope["schema_version"] == STATS_ENVELOPE_SCHEMA_VERSION
    assert envelope["data"] is view.data
    assert envelope["machine"] == view.machine
    assert envelope["generated_at"] == view.generated_at
    assert envelope["query"]["projects"] == ["gh_sase-org__sase"]
    assert envelope["query"]["group_by"] == "model"
    assert envelope["query"]["range"]["preset"] == "7d"
    assert envelope["query"]["range"]["start_ts"] == view.query.range.start_ts
    assert envelope["query"]["range"]["end_ts"] == view.query.range.end_ts
    assert envelope["query"]["range"]["label"] == "Last 7 days"
    assert envelope["query"]["timezone"] == "America/New_York"
    assert envelope["versions"]["metric_policy"] == 1
    assert envelope["versions"]["sase"]
    assert envelope["versions"]["sase_core"]
    assert set(envelope) == {
        "schema",
        "schema_version",
        "generated_at",
        "machine",
        "query",
        "versions",
        "data",
    }


def test_freshness_and_timing_sit_beside_data() -> None:
    view = with_freshness(
        one_project_view(), "partial", failed={"sase-core": "timed out"}
    )
    timing = ProjectStatsTiming.from_offsets(setup_end=2.6, check_end=3.7, total=8.4)
    envelope = project_stats_envelope(view, timing)

    assert envelope["data"] is view.data
    assert envelope["schema_version"] == 1
    assert envelope["timing"] == {
        "total_seconds": 8.4,
        "setup_seconds": 2.6,
        "check_seconds": 1.1,
        "measure_seconds": 4.7,
    }
    assert envelope["freshness"]["status"] == "partial"
    rows = {row["repo"]: row for row in envelope["freshness"]["repos"]}
    assert rows["sase"]["status"] == "current"
    assert rows["sase-core"] == {
        "repo": "sase-core",
        "projects": ["gh_sase-org__sase"],
        "branch": None,
        "status": "unconfirmed",
        "remote_commit": None,
        "counted_commit": "a" * 40,
        "last_checked_at": view.repo_checks[0].checked_at,
        "reason": "timed out",
    }
