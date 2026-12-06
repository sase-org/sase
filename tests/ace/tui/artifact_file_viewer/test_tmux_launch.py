"""Tmux pane launch tests.

Split from ``tests.ace.tui.artifact_file_viewer.test_tmux``.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

from sase.ace.tui.graphics.viewer import (
    ARTIFACT_VIEWER_VIDEO_CONFIG_ENV,
    ArtifactFileViewSpec,
    ArtifactViewerLaunchContext,
    is_tmux_session,
    parse_video_playback_config_env,
    view_artifact_file_in_tmux_pane,
    view_artifact_files_in_tmux_pane,
)

from ._helpers import patch_tmux_run, patch_tmux_which, tmux_split_env


def test_tmux_detection_returns_false_outside_tmux(monkeypatch) -> None:
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)

    assert is_tmux_session() is False


def test_tmux_pane_launch_warns_when_tmux_is_unavailable(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("TMUX_PANE", "%1")
    patch_tmux_which(monkeypatch, which=lambda _tool: None)

    result = view_artifact_file_in_tmux_pane(tmp_path / "artifact.png", kind="image")

    assert result.ok is False
    assert result.warning == "tmux executable not found"
    assert result.warnings[0].code == "missing_tmux"


def test_tmux_pane_launch_invokes_split_window_with_module_entrypoint(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "%7\n", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_file_in_tmux_pane(artifact, kind="image")

    assert result.ok is True
    assert result.pane_id == "%7"
    assert len(calls) == 1
    assert calls[0][:6] == [
        "tmux",
        "split-window",
        "-h",
        "-P",
        "-F",
        "#{pane_id}",
    ]
    env = tmux_split_env(calls[0])
    assert (
        parse_video_playback_config_env(env[ARTIFACT_VIEWER_VIDEO_CONFIG_ENV])
        is not None
    )
    assert shlex.split(calls[0][-1]) == [
        sys.executable,
        "-m",
        "sase.ace.tui.graphics.viewer",
        "--kind",
        "image",
        str(artifact),
    ]


def test_tmux_pane_preflights_missing_pdftoppm_before_splitting(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.pdf"
    artifact.write_bytes(b"%PDF")
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.delenv("TMUX_PANE", raising=False)

    def fake_which(tool: str) -> str | None:
        return None if tool == "pdftoppm" else f"/usr/bin/{tool}"

    patch_tmux_which(monkeypatch, which=fake_which)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "%7\n", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_files_in_tmux_pane((ArtifactFileViewSpec(artifact, "pdf"),))

    assert result.ok is False
    assert result.warning == (
        "Cannot open artifact: pdftoppm executable not found "
        "(install poppler-utils / brew install poppler)"
    )
    assert calls == []


def test_tmux_pane_launch_with_zoom_resizes_returned_pane(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["tmux", "split-window"]:
            return subprocess.CompletedProcess(cmd, 0, "%7\n", "")
        if cmd[:2] == ["tmux", "resize-pane"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(cmd)

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_file_in_tmux_pane(artifact, kind="image", zoom=True)

    assert result.ok is True
    assert result.pane_id == "%7"
    assert calls[0][:6] == [
        "tmux",
        "split-window",
        "-h",
        "-P",
        "-F",
        "#{pane_id}",
    ]
    assert calls[1] == ["tmux", "resize-pane", "-Z", "-t", "%7"]


def test_tmux_pane_launch_with_zoom_failure_preserves_live_pane(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["tmux", "split-window"]:
            return subprocess.CompletedProcess(cmd, 0, "%7\n", "")
        if cmd[:2] == ["tmux", "resize-pane"]:
            return subprocess.CompletedProcess(cmd, 1, "", "no pane")
        raise AssertionError(cmd)

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_file_in_tmux_pane(artifact, kind="image", zoom=True)

    assert result.ok is True
    assert result.pane_id == "%7"
    assert result.warning == "tmux resize-pane -Z failed with exit code 1: no pane"
    assert result.warnings[0].code == "tmux_zoom_failed"
    assert calls[1] == ["tmux", "resize-pane", "-Z", "-t", "%7"]


def test_tmux_pane_launch_passes_return_pane_env_when_available(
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
        return subprocess.CompletedProcess(cmd, 0, "%7\n", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_file_in_tmux_pane(artifact, kind="image")

    assert result.ok is True
    assert calls[0][:6] == [
        "tmux",
        "split-window",
        "-h",
        "-P",
        "-F",
        "#{pane_id}",
    ]
    env = tmux_split_env(calls[0])
    assert env["SASE_ARTIFACT_RETURN_PANE_ID"] == "%1"
    assert (
        parse_video_playback_config_env(env[ARTIFACT_VIEWER_VIDEO_CONFIG_ENV])
        is not None
    )
    assert shlex.split(calls[0][-1]) == [
        sys.executable,
        "-m",
        "sase.ace.tui.graphics.viewer",
        "--kind",
        "image",
        str(artifact),
    ]


def test_tmux_pane_launch_passes_notify_pid_env_when_available(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.setenv("SASE_ARTIFACT_FILE_NOTIFY_PID", "12345")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "%7\n", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_file_in_tmux_pane(artifact, kind="image")

    assert result.ok is True
    env = tmux_split_env(calls[0])
    assert env["SASE_ARTIFACT_FILE_NOTIFY_PID"] == "12345"
    assert (
        parse_video_playback_config_env(env[ARTIFACT_VIEWER_VIDEO_CONFIG_ENV])
        is not None
    )
    assert shlex.split(calls[0][-1]) == [
        sys.executable,
        "-m",
        "sase.ace.tui.graphics.viewer",
        "--kind",
        "image",
        str(artifact),
    ]


def test_tmux_pane_launch_invokes_multi_artifact_entrypoint(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifacts = (
        ArtifactFileViewSpec(tmp_path / "first.png", "image"),
        ArtifactFileViewSpec(tmp_path / "second.md", "markdown"),
    )
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "%7\n", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_file_in_tmux_pane(artifacts[0].path, kind=artifacts[0].kind)
    assert result.ok is True
    assert result.pane_id == "%7"

    calls.clear()
    result = view_artifact_files_in_tmux_pane(artifacts)

    assert result.ok is True
    assert result.pane_id == "%7"
    env = tmux_split_env(calls[0])
    assert (
        parse_video_playback_config_env(env[ARTIFACT_VIEWER_VIDEO_CONFIG_ENV])
        is not None
    )
    assert shlex.split(calls[0][-1]) == [
        sys.executable,
        "-m",
        "sase.ace.tui.graphics.viewer",
        "--kind",
        "image",
        "--kind",
        "markdown",
        str(artifacts[0].path),
        str(artifacts[1].path),
    ]


def test_tmux_pane_launch_passes_launch_context_env(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    calls: list[list[str]] = []
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.setenv("TMUX_PANE", "%9")
    monkeypatch.setenv("SASE_ARTIFACT_FILE_NOTIFY_PID", "999")
    monkeypatch.delenv("SASE_ARTIFACT_VIEWER_OPEN_ID", raising=False)
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        assert kwargs.get("timeout") == 2
        return subprocess.CompletedProcess(cmd, 0, "%7\n", "")

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_files_in_tmux_pane(
        (ArtifactFileViewSpec(artifact, "image"),),
        launch=ArtifactViewerLaunchContext(
            notify_pid=4242,
            return_pane_id="%1",
            extra_env={"SASE_TUI_TRACE": "1"},
            open_id="open-abc",
            open_t0=12.5,
        ),
    )

    assert result.ok is True
    env = tmux_split_env(calls[0])
    assert env["SASE_ARTIFACT_RETURN_PANE_ID"] == "%1"
    assert env["SASE_ARTIFACT_FILE_NOTIFY_PID"] == "4242"
    assert env["SASE_ARTIFACT_VIEWER_OPEN_ID"] == "open-abc"
    assert env["SASE_ARTIFACT_VIEWER_OPEN_T0"] == "12.5"
    assert env["SASE_TUI_TRACE"] == "1"
    assert (
        parse_video_playback_config_env(env[ARTIFACT_VIEWER_VIDEO_CONFIG_ENV])
        is not None
    )


def test_tmux_pane_launch_timeout_surfaces_warning(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    monkeypatch.setenv("TMUX", "/tmp/tmux")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    patch_tmux_which(monkeypatch)

    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout=kwargs.get("timeout", 2))

    patch_tmux_run(monkeypatch, fake_run)

    result = view_artifact_file_in_tmux_pane(artifact, kind="image")

    assert result.ok is False
    assert result.warnings[0].code == "tmux_timeout"
    assert result.warning == "tmux split-window timed out after 2s"
