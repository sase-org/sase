from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from sase.core.agent_artifact_index_lifecycle import (
    read_agent_artifact_index_schema_status,
    refresh_agent_artifact_index_if_schema_stale,
)
from sase.core.agent_scan_wire import (
    AGENT_ARTIFACT_INDEX_SCHEMA_VERSION,
    AgentArtifactIndexUpdateWire,
)


def _write_index_schema_version(index: Path, version: int) -> None:
    script = """
import sqlite3
import sys

index, version = sys.argv[1], sys.argv[2]
connection = sqlite3.connect(index)
connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
connection.execute(
    "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
    (version,),
)
connection.commit()
connection.close()
"""
    subprocess.run(
        [sys.executable, "-c", script, str(index), str(version)],
        check=True,
        capture_output=True,
        text=True,
    )


def test_stale_schema_refresh_rebuilds_before_index_query(
    tmp_path: Path,
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    index = tmp_path / "agent_artifact_index.sqlite"
    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    _write_index_schema_version(index, AGENT_ARTIFACT_INDEX_SCHEMA_VERSION - 1)
    calls: list[tuple[Path, Path]] = []

    def fake_rebuild(
        index_path: Path,
        root: Path,
        options: object,
    ) -> AgentArtifactIndexUpdateWire:
        del options
        calls.append((Path(index_path), Path(root)))
        return AgentArtifactIndexUpdateWire(
            schema_version=AGENT_ARTIFACT_INDEX_SCHEMA_VERSION,
            index_path=str(index_path),
            projects_root=str(root),
            rows_indexed=7,
        )

    monkeypatch.setattr(
        "sase.core.agent_artifact_index_lifecycle_schema.rebuild_agent_artifact_index",
        fake_rebuild,
    )

    report = refresh_agent_artifact_index_if_schema_stale(
        index_path=index,
        projects_root=projects_root,
    )

    assert calls == [(index, projects_root)]
    assert report.checked
    assert report.refreshed
    assert report.stored_schema_version == AGENT_ARTIFACT_INDEX_SCHEMA_VERSION - 1
    assert report.rows_indexed == 7


def test_schema_status_reads_staleness_without_rebuilding(
    tmp_path: Path,
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    index = tmp_path / "agent_artifact_index.sqlite"
    stored_version = AGENT_ARTIFACT_INDEX_SCHEMA_VERSION - 1
    _write_index_schema_version(index, stored_version)

    def fail_rebuild(*args: object, **kwargs: object) -> object:
        raise AssertionError("the metadata-only check must not rebuild")

    monkeypatch.setattr(
        "sase.core.agent_artifact_index_lifecycle_schema.rebuild_agent_artifact_index",
        fail_rebuild,
    )

    status = read_agent_artifact_index_schema_status(index_path=index)

    assert status.checked
    assert status.stale
    assert status.stored_schema_version == stored_version


def test_current_schema_refresh_skips_rebuild(
    tmp_path: Path,
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    index = tmp_path / "agent_artifact_index.sqlite"
    _write_index_schema_version(index, AGENT_ARTIFACT_INDEX_SCHEMA_VERSION)

    def fail_rebuild(*args: object, **kwargs: object) -> object:
        raise AssertionError("current schema should not rebuild")

    monkeypatch.setattr(
        "sase.core.agent_artifact_index_lifecycle_schema.rebuild_agent_artifact_index",
        fail_rebuild,
    )

    report = refresh_agent_artifact_index_if_schema_stale(index_path=index)

    assert report.checked
    assert not report.refreshed
    assert report.stored_schema_version == AGENT_ARTIFACT_INDEX_SCHEMA_VERSION
