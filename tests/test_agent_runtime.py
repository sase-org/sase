"""Tests for agent runtime notification formatting."""

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.axe.run_agent_runtime import format_agent_session_runtime
from sase.core.agent_artifact_group_lookup import AgentArtifactGroupLookupUnavailable
from sase.core.agent_scan_facade import scan_agent_artifact_dirs
from sase.core.time import get_timezone
from tests._agent_names_fixtures import make_agent
from tests.test_agent_names_group_indexed_lookup import _current_owner, _rebuild_index

_LOOKUP = "sase.agent.names.find_agent_session_by_member_artifact_dir"


def test_turn_runtime_uses_run_started_at_over_launch_timestamp() -> None:
    runtime = format_agent_session_runtime(
        artifacts_dir=None,
        launch_timestamp_suffix="20260425140000",
        run_started_at="2026-04-25T18:10:00+00:00",
        completion_time=datetime(2026, 4, 25, 18, 14, 32, tzinfo=UTC),
    )

    assert runtime == "4m32s"


def test_turn_runtime_falls_back_to_launch_timestamp() -> None:
    tz = get_timezone()

    runtime = format_agent_session_runtime(
        artifacts_dir=None,
        launch_timestamp_suffix="20260425140000",
        run_started_at=None,
        completion_time=datetime(2026, 4, 25, 14, 5, 0, tzinfo=tz),
    )

    assert runtime == "5m"


def test_turn_runtime_omits_malformed_run_started_at() -> None:
    runtime = format_agent_session_runtime(
        artifacts_dir=None,
        launch_timestamp_suffix="20260425140000",
        run_started_at="not-a-time",
        completion_time=datetime(2026, 4, 25, 18, 14, 32, tzinfo=UTC),
    )

    assert runtime is None


def test_turn_runtime_omits_missing_or_malformed_launch_timestamp() -> None:
    assert (
        format_agent_session_runtime(
            artifacts_dir=None,
            launch_timestamp_suffix=None,
            run_started_at=None,
            completion_time=datetime(2026, 4, 25, 18, 14, 32, tzinfo=UTC),
        )
        is None
    )
    assert (
        format_agent_session_runtime(
            artifacts_dir=None,
            launch_timestamp_suffix="bad",
            run_started_at=None,
            completion_time=datetime(2026, 4, 25, 18, 14, 32, tzinfo=UTC),
        )
        is None
    )


def _session_turn(artifacts_dir: Path | str) -> str | None:
    return format_agent_session_runtime(
        artifacts_dir=artifacts_dir,
        launch_timestamp_suffix="20260425140000",
        run_started_at="2026-04-25T18:10:00+00:00",
        completion_time=datetime(2026, 4, 25, 18, 14, 32, tzinfo=UTC),
    )


def _member(tmp_path: Path, suffix: str, role: str) -> Path:
    return make_agent(
        tmp_path,
        "proj",
        suffix,
        f"foo--{role}",
        workflow_name="foo",
        agent_session="foo",
        role_suffix=f"--{role}",
        parent_timestamp=None if role == "plan" else "20260425140000",
        extra_meta={"run_started_at": "2026-04-25T18:00:00+00:00"},
    )


def test_session_runtime_without_a_session_skips_the_index(tmp_path: Path) -> None:
    (tmp_path / "agent_meta.json").write_text(json.dumps({"name": "solo"}))

    with patch(_LOOKUP, side_effect=AssertionError("index was read")):
        assert _session_turn(tmp_path) == "4m32s"
        assert _session_turn(tmp_path / "missing") == "4m32s"


@pytest.mark.parametrize(
    "lookup",
    [
        {"return_value": None},
        {"side_effect": AgentArtifactGroupLookupUnavailable(MagicMock(diagnostic=""))},
        {"side_effect": RuntimeError("boom")},
    ],
)
def test_session_runtime_is_omitted_when_the_lookup_fails(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    lookup: dict[str, object],
) -> None:
    (tmp_path / "agent_meta.json").write_text(json.dumps({"agent_session": "foo"}))

    with patch(_LOOKUP, **lookup), caplog.at_level(logging.WARNING):
        assert _session_turn(tmp_path) is None

    assert "Omitting the session runtime" in caplog.text


def test_session_runtime_is_omitted_for_an_unindexed_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _current_owner(monkeypatch)
    _member(tmp_path, "20260425140000", "plan")

    with patch.object(Path, "home", return_value=tmp_path):
        _rebuild_index()
        finishing = _member(tmp_path, "20260425141000", "code")
        with caplog.at_level(logging.WARNING):
            assert _session_turn(finishing) is None

    assert "Omitting the session runtime" in caplog.text


def test_session_runtime_is_omitted_for_a_partial_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _current_owner(monkeypatch)
    _member(tmp_path, "20260425140000", "plan")
    finishing = _member(tmp_path, "20260425141000", "code")

    def partial(*args: object) -> object:
        scan = scan_agent_artifact_dirs(*args)  # type: ignore[arg-type]
        return replace(scan, records=scan.records[1:])

    with patch.object(Path, "home", return_value=tmp_path):
        _rebuild_index()
        assert _session_turn(finishing) is not None
        with (
            patch("sase.core.agent_scan_facade.scan_agent_artifact_dirs", partial),
            caplog.at_level(logging.WARNING),
        ):
            assert _session_turn(finishing) is None

    assert "Omitting the session runtime" in caplog.text
