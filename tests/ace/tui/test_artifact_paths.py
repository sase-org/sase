"""Tests for ACE artifact-path classification helpers."""

from __future__ import annotations

from pathlib import Path

from sase.ace.tui.actions.event_refresh._artifact_paths import (
    artifact_dir_from_known_marker_path,
    artifact_path_affects_agents,
    artifact_path_is_project_refresh_pulse,
    artifact_watch_path_is_relevant,
)


def test_refresh_pulse_under_artifacts_affects_agents(tmp_path: Path) -> None:
    project_pulse = tmp_path / "proj" / "artifacts" / ".ace_refresh_pulse"
    month_pulse = (
        tmp_path / "proj" / "artifacts" / "ace-run" / "202608" / ".ace_refresh_pulse"
    )
    project_pulse.parent.mkdir(parents=True)
    month_pulse.parent.mkdir(parents=True)
    project_pulse.write_text("1", encoding="utf-8")
    month_pulse.write_text("1", encoding="utf-8")

    assert artifact_path_affects_agents(project_pulse) is True
    assert artifact_path_affects_agents(month_pulse) is True
    assert artifact_path_is_project_refresh_pulse(project_pulse) is True
    assert artifact_path_is_project_refresh_pulse(month_pulse) is True
    assert artifact_dir_from_known_marker_path(project_pulse) is None
    assert artifact_dir_from_known_marker_path(month_pulse) is None


def test_agent_directory_refresh_pulse_is_not_project_level(tmp_path: Path) -> None:
    path = (
        tmp_path
        / "proj"
        / "artifacts"
        / "ace-run"
        / "202608"
        / "28"
        / "20260828120000"
        / ".ace_refresh_pulse"
    )

    assert artifact_path_affects_agents(path) is True
    assert artifact_path_is_project_refresh_pulse(path) is False


def test_unrelated_file_under_artifacts_does_not_affect_agents(tmp_path: Path) -> None:
    path = (
        tmp_path
        / "proj"
        / "artifacts"
        / "ace-run"
        / "202608"
        / "28"
        / "20260828120000"
        / "commit_diffs"
        / "001.diff"
    )
    path.parent.mkdir(parents=True)
    path.write_text("diff", encoding="utf-8")

    assert artifact_path_affects_agents(path) is False
    assert artifact_dir_from_known_marker_path(path) is None


def test_agent_directory_refresh_pulse_names_its_exact_row(tmp_path: Path) -> None:
    agent_dir = (
        tmp_path / "proj" / "artifacts" / "ace-run" / "202608" / "28" / "20260828120000"
    )

    assert artifact_dir_from_known_marker_path(agent_dir / ".ace_refresh_pulse") == (
        agent_dir
    )
    legacy_dir = tmp_path / "proj" / "artifacts" / "workflow" / "20260828120000"
    assert artifact_dir_from_known_marker_path(legacy_dir / ".ace_refresh_pulse") == (
        legacy_dir
    )


def test_ace_run_shard_containers_do_not_affect_agents_but_stay_relevant() -> None:
    artifacts = Path("/home/u/.sase/projects/p/artifacts")
    month = artifacts / "ace-run" / "202608"
    day = artifacts / "ace-run" / "202608" / "28"
    agent = day / "20260828120000"
    ace_run = artifacts / "ace-run"

    assert artifact_path_affects_agents(month) is False
    assert artifact_path_affects_agents(day) is False
    assert artifact_path_affects_agents(ace_run) is True
    assert artifact_path_affects_agents(agent) is True
    assert artifact_watch_path_is_relevant(month) is True
    assert artifact_watch_path_is_relevant(day) is True
    assert artifact_watch_path_is_relevant(agent / "macros.json") is True
    assert artifact_watch_path_is_relevant(agent / "finalizer_plan.json") is True
    assert artifact_path_affects_agents(agent / "macros.json") is True
    assert artifact_path_affects_agents(agent / "raw_prompt.md") is True
    assert artifact_path_affects_agents(agent / "finalizer_result.json") is True


def test_artifact_watch_path_is_relevant_keeps_consumers_and_drops_logs() -> None:
    agent = Path("/home/u/.sase/projects/p/artifacts/ace-run/202608/28/20260828120000")
    assert artifact_watch_path_is_relevant(agent / "agent_meta.json") is True
    assert artifact_watch_path_is_relevant(agent / "live_reply.md") is True
    assert (
        artifact_watch_path_is_relevant(agent / "live_reply_timestamps.jsonl") is True
    )
    assert artifact_watch_path_is_relevant(agent / ".ace_refresh_pulse") is True
    assert artifact_watch_path_is_relevant(agent) is True
    assert artifact_watch_path_is_relevant(agent / "output.log") is False
    assert artifact_watch_path_is_relevant(agent / "commit_diffs" / "001.diff") is False
    assert (
        artifact_watch_path_is_relevant(Path("/home/u/.sase/notifications/n.json"))
        is True
    )
    assert artifact_watch_path_is_relevant(Path("/home/u/proj/foo.sase")) is True
    assert (
        artifact_watch_path_is_relevant(Path("/home/u/.sase/sdd/beads/events/x"))
        is True
    )
