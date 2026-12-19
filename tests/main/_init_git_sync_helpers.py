"""Shared helpers for ``sase init`` pre-check git sync tests."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess

import pytest

from sase.config import core as config_core
from sase.main import _init_memory_apply, _init_memory_support
from sase.main.init_memory_handler import plan_init_memory, run_init_memory
from sase.main.init_project_scope import InitProjectTarget
from sase.main.init_registry import InitCommandSpec
from sase.task_types.registry import reset_task_type_registry_cache
from tests.main.init_memory_handler_helpers import write
from tests.main.init_onboarding_helpers import _args


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def configure_git_identity(repo: Path) -> None:
    git(repo, "config", "user.name", "SASE Test")
    git(repo, "config", "user.email", "sase-test@example.invalid")


def memory_spec() -> InitCommandSpec:
    return InitCommandSpec(
        name="memory",
        label="Memory",
        plan=plan_init_memory,
        run=run_init_memory,
    )


def init_args(
    *,
    yes: bool = False,
    check: bool = False,
    all_projects: bool = False,
    json_mode: bool = False,
    enable_project_memory: bool = False,
) -> argparse.Namespace:
    args = _args(
        yes=yes,
        check=check,
        all_projects=all_projects,
        json=json_mode,
        enable_project_memory=enable_project_memory,
    )
    args.no_commit = False
    return args


def memory_init_args(
    *,
    check: bool = False,
    no_commit: bool = False,
    message: str | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        check=check,
        diff=False,
        enable_project_memory=False,
        message=message,
        no_commit=no_commit,
    )


def patch_env_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    use_chezmoi: bool = False,
    chezmoi_home: Path | None = None,
) -> tuple[Path, Path]:
    home_root = tmp_path / "home"
    config_dir = tmp_path / "config"
    home_root.mkdir(exist_ok=True)
    config_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home_root))
    monkeypatch.setattr(config_core, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(_init_memory_support, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(config_core, "get_use_chezmoi", lambda: use_chezmoi)
    monkeypatch.setattr(_init_memory_support, "get_use_chezmoi", lambda: use_chezmoi)
    if chezmoi_home is not None:
        monkeypatch.setattr(config_core, "CHEZMOI_HOME", chezmoi_home)
        monkeypatch.setattr(_init_memory_support, "CHEZMOI_HOME", chezmoi_home)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda _cwd: True)
    config_core.clear_config_cache()
    reset_task_type_registry_cache()
    return home_root, config_dir


def setup_bare_and_clones(
    tmp_path: Path,
    *,
    name: str = "demo",
    sase_yml: str = "is_sase_managed: true\n",
) -> tuple[Path, Path, Path]:
    bare = tmp_path / f"{name}.git"
    bare.mkdir()
    git(bare, "init", "--bare", "-b", "main")

    clone_a = tmp_path / "a" / name
    clone_a.parent.mkdir(exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(clone_a)], check=True)
    configure_git_identity(clone_a)
    git(clone_a, "checkout", "-q", "-B", "main")
    write(clone_a / "sase" / "sase.yml", sase_yml)
    git(clone_a, "add", "sase/sase.yml")
    git(clone_a, "commit", "-q", "-m", "initial")
    git(clone_a, "push", "-q", "-u", "origin", "main")

    clone_b = tmp_path / "b" / name
    clone_b.parent.mkdir(exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(clone_b)], check=True)
    configure_git_identity(clone_b)
    return bare, clone_a, clone_b


def install_dummy_chezmoi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    chezmoi = bin_dir / "chezmoi"
    chezmoi.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    chezmoi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


def batch_target(tmp_path: Path, name: str, workspace: Path) -> InitProjectTarget:
    pfile = tmp_path / f"{name}.sase"
    pfile.write_text(f"NAME: {name}\n", encoding="utf-8")
    return InitProjectTarget(name, name, pfile, workspace)
