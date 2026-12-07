"""Shared builders for ``sase memory init`` project-commit tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.main import _init_memory_support
from sase.main.init_memory import project_deploy
from tests.main.init_memory_handler_helpers import patch_standard_paths

__all__ = [
    "PROJECT_DETECTION_COMMAND",
    "install_successful_git",
    "prepare_project",
    "without_project_detection",
]

PROJECT_DETECTION_COMMAND = ["git", "config", "--get", "remote.origin.url"]


def prepare_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path]:
    project_root = tmp_path / "project"
    home_root = tmp_path / "home"
    config_dir = tmp_path / "config"
    project_root.mkdir()
    home_root.mkdir()
    patch_standard_paths(
        monkeypatch,
        project_root=project_root,
        home_root=home_root,
        config_dir=config_dir,
    )
    monkeypatch.setattr(
        _init_memory_support, "project_memory_name", lambda root: "project"
    )
    return project_root, home_root, config_dir


def install_successful_git(
    monkeypatch: pytest.MonkeyPatch,
    project_root: Path,
    *,
    status_stdout: bytes = b"",
) -> list[list[str]]:
    git_calls: list[list[str]] = []

    def fake_run(*args: Any, **kwargs: Any) -> MagicMock:
        cmd: list[str] = args[0] if args else kwargs.get("cmd", [])
        git_calls.append(cmd)
        if "rev-parse" in cmd:
            return MagicMock(returncode=0, stdout=f"{project_root}\n", stderr="")
        if "status" in cmd:
            return MagicMock(returncode=0, stdout=status_stdout, stderr=b"")
        if "diff" in cmd and "--cached" in cmd:
            return MagicMock(returncode=1, stdout="", stderr="")
        if "commit" in cmd:
            message = cmd[cmd.index("-m") + 1]
            subject = message.splitlines()[0]
            return MagicMock(
                returncode=0,
                stdout=f"[main abc1234] {subject}\n",
                stderr="",
            )
        if "pull" in cmd:
            return MagicMock(returncode=0, stdout="Already up to date.\n", stderr="")
        if "push" in cmd:
            return MagicMock(returncode=0, stdout="", stderr="To origin\n")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(project_deploy.subprocess, "run", fake_run)
    return git_calls


def without_project_detection(calls: list[list[str]]) -> list[list[str]]:
    return [
        cmd
        for cmd in calls
        if cmd != PROJECT_DETECTION_COMMAND and "--no-optional-locks" not in cmd
    ]
