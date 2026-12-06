"""Tmux pane helper tests.

Split from ``tests.ace.tui.artifact_file_viewer.test_tmux``.
"""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest

from sase.ace.tui.graphics.viewer import (
    ArtifactFileViewSpec,
    artifact_file_tmux_pane_exists,
    artifact_file_viewer_module_command,
    close_artifact_file_tmux_pane,
    select_tmux_pane,
    toggle_artifact_file_tmux_pane_zoom,
    view_artifact_files_in_tmux_pane,
)

from ._helpers import patch_tmux_run, patch_tmux_which


def test_tmux_pane_helpers_check_and_kill_tracked_pane(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX_PANE", "%1")
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["tmux", "display-message"]:
            return subprocess.CompletedProcess(cmd, 0, "%7\n", "")
        if cmd[:2] == ["tmux", "kill-pane"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(cmd)

    patch_tmux_run(monkeypatch, fake_run)

    assert artifact_file_tmux_pane_exists("%7") is True
    result = close_artifact_file_tmux_pane("%7")

    assert result.ok is True
    assert calls == [
        ["tmux", "display-message", "-p", "-t", "%7", "#{pane_id}"],
        ["tmux", "kill-pane", "-t", "%7"],
    ]


def test_tmux_select_pane_helper_focuses_pane(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX_PANE", "%1")
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = select_tmux_pane("%7")

    assert result.ok is True
    assert calls == [["tmux", "select-pane", "-t", "%7"]]


def test_tmux_select_pane_helper_surfaces_failure(monkeypatch) -> None:
    monkeypatch.setenv("TMUX_PANE", "%1")
    patch_tmux_which(monkeypatch)
    patch_tmux_run(
        monkeypatch,
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1, "", "no pane"),
    )

    result = select_tmux_pane("%7")

    assert result.ok is False
    assert result.warning == "tmux select-pane failed with exit code 1: no pane"
    assert result.warnings[0].code == "tmux_select_failed"


def test_tmux_zoom_helper_toggles_current_tmux_pane(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX_PANE", "%7")
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = toggle_artifact_file_tmux_pane_zoom()

    assert result.ok is True
    assert calls == [["tmux", "resize-pane", "-Z", "-t", "%7"]]


def test_tmux_zoom_helper_uses_current_pane_without_tmux_pane_env(
    monkeypatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = toggle_artifact_file_tmux_pane_zoom()

    assert result.ok is True
    assert calls == [["tmux", "resize-pane", "-Z"]]


def test_tmux_zoom_helper_surfaces_failure(monkeypatch) -> None:
    monkeypatch.setenv("TMUX_PANE", "%7")
    patch_tmux_which(monkeypatch)
    patch_tmux_run(
        monkeypatch,
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1, "", "no pane"),
    )

    result = toggle_artifact_file_tmux_pane_zoom()

    assert result.ok is False
    assert result.warning == "tmux resize-pane -Z failed with exit code 1: no pane"
    assert result.warnings[0].code == "tmux_zoom_failed"


def test_tmux_pane_close_refuses_current_pane(monkeypatch) -> None:
    kill = MagicMock()
    monkeypatch.setenv("TMUX_PANE", "%1")
    patch_tmux_which(monkeypatch)
    patch_tmux_run(monkeypatch, kill)

    result = close_artifact_file_tmux_pane("%1")

    assert result.ok is False
    assert result.warning == "Refusing to close the current tmux pane"
    kill.assert_not_called()


def test_tmux_pane_view_warns_instead_of_crashing_on_missing_path(
    monkeypatch,
) -> None:
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    patch_tmux_which(monkeypatch)

    result = view_artifact_files_in_tmux_pane(
        (ArtifactFileViewSpec(None, "image"),)  # type: ignore[arg-type]
    )

    assert result.ok is False
    assert result.warnings[0].code == "missing_artifact_path"


def test_artifact_file_viewer_module_command_raises_value_error_on_missing_path() -> (
    None
):
    with pytest.raises(ValueError, match="requires a path"):
        artifact_file_viewer_module_command(
            (ArtifactFileViewSpec(None, "image"),)  # type: ignore[arg-type]
        )
