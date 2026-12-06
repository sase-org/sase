from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from sase.ace.tui.graphics.viewer import (
    ArtifactFileViewerResult,
    ArtifactFileViewSpec,
    main as viewer_main,
)


def test_viewer_module_entrypoint_delegates_to_view_artifact_files(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")
    calls: list[tuple[ArtifactFileViewSpec, ...]] = []

    def fake_viewer(artifacts, *, notify_parent=True) -> ArtifactFileViewerResult:
        assert notify_parent is False
        calls.append(tuple(artifacts))
        return ArtifactFileViewerResult(True)

    monkeypatch.setattr("sase.ace.tui.graphics.viewer.view_artifact_files", fake_viewer)

    code = viewer_main(["--kind", "image", str(artifact)])

    assert code == 0
    assert calls == [(ArtifactFileViewSpec(str(artifact), "image"),)]
    assert capsys.readouterr().err == ""


def test_viewer_module_entrypoint_accepts_multiple_paths_and_kinds(
    tmp_path: Path,
    monkeypatch,
) -> None:
    first = tmp_path / "first.png"
    second = tmp_path / "second.md"
    calls: list[tuple[ArtifactFileViewSpec, ...]] = []

    def fake_viewer(artifacts, *, notify_parent=True) -> ArtifactFileViewerResult:
        assert notify_parent is False
        calls.append(tuple(artifacts))
        return ArtifactFileViewerResult(True)

    monkeypatch.setattr("sase.ace.tui.graphics.viewer.view_artifact_files", fake_viewer)

    code = viewer_main(
        ["--kind", "image", "--kind", "markdown", str(first), str(second)]
    )

    assert code == 0
    assert calls == [
        (
            ArtifactFileViewSpec(str(first), "image"),
            ArtifactFileViewSpec(str(second), "markdown"),
        )
    ]


def test_viewer_module_entrypoint_prints_warning_and_returns_nonzero(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    artifact = tmp_path / "artifact.png"
    artifact.write_bytes(b"png")

    monkeypatch.delenv("SASE_ARTIFACT_RETURN_PANE_ID", raising=False)
    monkeypatch.delenv("SASE_ARTIFACT_FILE_NOTIFY_PID", raising=False)

    def fake_viewer(artifacts, *, notify_parent=True) -> ArtifactFileViewerResult:
        assert notify_parent is False
        del artifacts
        return ArtifactFileViewerResult(False, warning="missing dependency")

    monkeypatch.setattr("sase.ace.tui.graphics.viewer.view_artifact_files", fake_viewer)

    code = viewer_main([str(artifact)])

    assert code == 1
    assert capsys.readouterr().err == "missing dependency\n"


def test_viewer_entrypoint_holds_pane_failure_until_key_then_notifies_parent(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    artifact = tmp_path / "artifact.pdf"
    artifact.write_bytes(b"%PDF")
    events: list[str] = []
    monkeypatch.setenv("SASE_ARTIFACT_FILE_NOTIFY_PID", "4242")
    monkeypatch.delenv("SASE_ARTIFACT_RETURN_PANE_ID", raising=False)

    class Tty:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sase.ace.tui.graphics.viewer.sys.stdin", Tty())
    monkeypatch.setattr(
        "sase.ace.tui.graphics.viewer.install_artifact_file_viewer_cleanup_signal_handlers",
        lambda: events.append("install") or {},
    )
    monkeypatch.setattr(
        "sase.ace.tui.graphics.viewer.restore_artifact_file_viewer_cleanup_signal_handlers",
        lambda _handlers: events.append("restore"),
    )
    monkeypatch.setattr(
        "sase.ace.tui.graphics.viewer.notify_artifact_file_viewer_parent",
        lambda: events.append("notify"),
    )

    def fake_viewer(artifacts, *, notify_parent=True) -> ArtifactFileViewerResult:
        assert tuple(artifacts) == (ArtifactFileViewSpec(str(artifact), None),)
        assert notify_parent is False
        events.append("view")
        return ArtifactFileViewerResult(False, warning="pdftoppm missing")

    monkeypatch.setattr("sase.ace.tui.graphics.viewer.view_artifact_files", fake_viewer)
    monkeypatch.setattr(
        "sase.ace.tui.graphics.viewer.read_single_key",
        lambda: events.append("key") or "x",
    )

    code = viewer_main([str(artifact)])

    assert code == 1
    assert events == ["install", "view", "key", "restore", "notify"]
    error_panel = capsys.readouterr().err
    assert "Artifact viewer failed" in error_panel
    assert artifact.name in error_panel
    assert "pdftoppm missing" in error_panel
    assert "Press any key to close" in error_panel


def test_viewer_entrypoint_holds_uncaught_exception_and_returns_nonzero(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    artifact = tmp_path / "broken.md"
    artifact.write_text("# broken\n", encoding="utf-8")
    events: list[str] = []
    monkeypatch.setenv("SASE_ARTIFACT_RETURN_PANE_ID", "%7")
    monkeypatch.delenv("SASE_ARTIFACT_FILE_NOTIFY_PID", raising=False)

    class Tty:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sase.ace.tui.graphics.viewer.sys.stdin", Tty())
    monkeypatch.setattr(
        "sase.ace.tui.graphics.viewer.install_artifact_file_viewer_cleanup_signal_handlers",
        lambda: events.append("install") or {},
    )
    monkeypatch.setattr(
        "sase.ace.tui.graphics.viewer.restore_artifact_file_viewer_cleanup_signal_handlers",
        lambda _handlers: events.append("restore"),
    )
    monkeypatch.setattr(
        "sase.ace.tui.graphics.viewer.notify_artifact_file_viewer_parent",
        lambda: events.append("notify"),
    )

    def fail_viewer(_artifacts, *, notify_parent=True):
        assert notify_parent is False
        events.append("view")
        raise RuntimeError("render exploded")

    monkeypatch.setattr("sase.ace.tui.graphics.viewer.view_artifact_files", fail_viewer)
    monkeypatch.setattr(
        "sase.ace.tui.graphics.viewer.read_single_key",
        lambda: events.append("key") or "x",
    )

    code = viewer_main([str(artifact)])

    assert code == 1
    assert events == ["install", "view", "key", "restore", "notify"]
    error_panel = capsys.readouterr().err
    assert artifact.name in error_panel
    assert "RuntimeError: render exploded" in error_panel
    assert "Press any key to close" in error_panel


def test_viewer_module_entrypoint_help_does_not_emit_runpy_warning() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-Wdefault",
            "-m",
            "sase.ace.tui.graphics.viewer",
            "--help",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "RuntimeWarning" not in result.stderr
    assert "found in sys.modules" not in result.stderr
