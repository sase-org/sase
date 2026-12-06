"""Tmux decoration and viewer lifecycle tests.

Split from ``tests.ace.tui.artifact_file_viewer.test_tmux``.
"""

from __future__ import annotations

import signal
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

from sase.ace.tui.graphics._viewer_loop_types import PageLoopResult
from sase.ace.tui.graphics.viewer import (
    ArtifactFileViewSpec,
    decorate_artifact_file_tmux_panes,
    restore_artifact_file_tmux_pane_decoration,
    view_artifact_file_in_tmux_pane,
    view_artifact_files,
)

from ._helpers import patch_tmux_run, patch_tmux_which


def test_tmux_artifact_decoration_snapshots_sets_and_restores(monkeypatch) -> None:
    calls: list[list[str]] = []
    option_values = {
        "pane-border-status": "off",
        "pane-border-format": "#{pane_index}",
        "pane-border-style": "default",
        "pane-active-border-style": "default",
    }
    title_values = {
        "%1": "origin title",
        "%7": "artifact title",
    }
    monkeypatch.setenv("TMUX_PANE", "%1")
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:3] == ["tmux", "show-options", "-wqv"]:
            return subprocess.CompletedProcess(
                cmd, 0, option_values[cmd[-1]] + "\n", ""
            )
        if cmd[:3] == ["tmux", "display-message", "-p"]:
            return subprocess.CompletedProcess(cmd, 0, title_values[cmd[4]] + "\n", "")
        if cmd[:2] in (["tmux", "select-pane"], ["tmux", "set-option"]):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(cmd)

    patch_tmux_run(monkeypatch, fake_run)

    result = decorate_artifact_file_tmux_panes("%7")

    assert result.ok is True
    assert result.warning is None
    assert result.state is not None
    assert result.state.target_pane_id == "%1"
    assert [(opt.name, opt.value) for opt in result.state.window_options] == [
        ("pane-border-status", "off"),
        ("pane-border-format", "#{pane_index}"),
        ("pane-border-style", "default"),
        ("pane-active-border-style", "default"),
    ]
    assert [(title.pane_id, title.title) for title in result.state.pane_titles] == [
        ("%1", "origin title"),
        ("%7", "artifact title"),
    ]
    assert ["tmux", "select-pane", "-t", "%1", "-T", "SASE TUI"] in calls
    assert ["tmux", "select-pane", "-t", "%7", "-T", "Artifact Viewer"] in calls
    assert [
        "tmux",
        "set-option",
        "-wq",
        "-t",
        "%1",
        "pane-border-status",
        "top",
    ] in calls
    assert any(
        call[:6] == ["tmux", "set-option", "-wq", "-t", "%1", "pane-border-format"]
        and "#{?pane_active" in call[-1]
        for call in calls
    )

    calls.clear()
    restore = restore_artifact_file_tmux_pane_decoration(result.state)

    assert restore.ok is True
    assert [
        "tmux",
        "set-option",
        "-wq",
        "-t",
        "%1",
        "pane-border-status",
        "off",
    ] in calls
    assert ["tmux", "select-pane", "-t", "%1", "-T", "origin title"] in calls
    assert ["tmux", "select-pane", "-t", "%7", "-T", "artifact title"] in calls


def test_tmux_artifact_decoration_failure_does_not_block_viewing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX_PANE", "%1")
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["tmux", "split-window"]:
            return subprocess.CompletedProcess(cmd, 0, "%7\n", "")
        if cmd[:3] == ["tmux", "show-options", "-wqv"]:
            return subprocess.CompletedProcess(cmd, 1, "", "old tmux")
        return subprocess.CompletedProcess(cmd, 0, "title\n", "")

    patch_tmux_run(monkeypatch, fake_run)

    launch = view_artifact_file_in_tmux_pane(artifact, kind="image")
    decoration = decorate_artifact_file_tmux_panes("%7")

    assert launch.ok is True
    assert launch.pane_id == "%7"
    assert decoration.ok is True
    assert decoration.state is not None
    assert decoration.warning is not None
    assert [warning.code for warning in decoration.warnings] == [
        "tmux_option_snapshot_failed",
        "tmux_option_snapshot_failed",
        "tmux_option_snapshot_failed",
        "tmux_option_snapshot_failed",
    ]


def test_artifact_file_viewer_notifies_parent_pid_on_exit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    kill = MagicMock()
    monkeypatch.setenv("SASE_ARTIFACT_FILE_NOTIFY_PID", "4242")
    monkeypatch.setattr("sase.ace.tui.graphics._viewer_launch.os.kill", kill)
    monkeypatch.setattr(
        "sase.ace.tui.graphics._viewer_launch.run_artifact_sequence_loop",
        lambda *args, **kwargs: PageLoopResult(),
    )

    result = view_artifact_files((ArtifactFileViewSpec(artifact, "image"),))

    assert result.ok is True
    kill.assert_called_once_with(4242, signal.SIGUSR1)


def test_tmux_artifact_decoration_uses_explicit_origin_pane(
    monkeypatch,
) -> None:
    option_values = {
        "pane-border-status": "off",
        "pane-border-format": "#{pane_index}",
        "pane-border-style": "default",
        "pane-active-border-style": "default",
    }
    title_values = {"%3": "origin title", "%7": "artifact title"}
    monkeypatch.setenv("TMUX_PANE", "%1")
    patch_tmux_which(monkeypatch)
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:3] == ["tmux", "show-options", "-wqv"]:
            return subprocess.CompletedProcess(
                cmd, 0, option_values[cmd[-1]] + "\n", ""
            )
        if cmd[:3] == ["tmux", "display-message", "-p"]:
            return subprocess.CompletedProcess(cmd, 0, title_values[cmd[4]] + "\n", "")
        if cmd[:2] in (["tmux", "select-pane"], ["tmux", "set-option"]):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(cmd)

    patch_tmux_run(monkeypatch, fake_run)

    result = decorate_artifact_file_tmux_panes("%7", origin_pane_id="%3")

    assert result.ok is True
    assert result.state is not None
    assert result.state.target_pane_id == "%3"
    assert ["tmux", "select-pane", "-t", "%3", "-T", "SASE TUI"] in calls
    assert [(title.pane_id, title.title) for title in result.state.pane_titles] == [
        ("%3", "origin title"),
        ("%7", "artifact title"),
    ]
