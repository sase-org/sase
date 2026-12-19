"""Unit and boundary tests for ``sase init`` pre-check git sync."""

from __future__ import annotations

from contextlib import contextmanager
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock

import pytest
from rich.console import Console

from sase import _linked_repo_identity
from sase.config import core as config_core
from sase.doctor.checks_config_init import check_config_init
from sase.doctor.runner import DoctorContext
from sase.main import _init_git_sync
from sase.main._init_git_sync import _GitSyncResult, _rebase_pull_repo, sync_init_repos
from sase.main.init_memory_handler import run_init_memory
from sase.main.init_onboarding import run_init_onboarding, run_init_onboarding_all
from sase.main.init_project_scope import InitProjectTarget
from sase.memory.locks import LockTimeoutError
from sase.task_types.registry import get_task_type_registry
from tests.main._init_git_sync_helpers import (
    configure_git_identity,
    git,
    init_args,
    memory_init_args,
    memory_spec,
    patch_env_paths,
    setup_bare_and_clones,
)
from tests.main.init_memory_handler_helpers import short_note, write
from tests.main.init_onboarding_helpers import _reject_prompt


def test_unit_non_git_no_upstream_and_missing_git_skip_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    assert _rebase_pull_repo(plain_dir, command_label="init") == _GitSyncResult(
        "skipped", summary="not a git repository"
    )

    local_repo = tmp_path / "local_only"
    local_repo.mkdir()
    git(local_repo, "init", "-q", "-b", "main")
    configure_git_identity(local_repo)
    write(local_repo / "a.txt", "a\n")
    git(local_repo, "add", "a.txt")
    git(local_repo, "commit", "-q", "-m", "init")
    assert _rebase_pull_repo(local_repo, command_label="init") == _GitSyncResult(
        "skipped",
        git_root=local_repo.resolve(strict=False),
        summary="no upstream configured",
    )

    monkeypatch.setattr(
        _init_git_sync.subprocess,
        "run",
        MagicMock(side_effect=FileNotFoundError("git")),
    )
    assert _rebase_pull_repo(local_repo, command_label="init") == _GitSyncResult(
        "skipped", summary="not a git repository"
    )


def test_unit_deduplication_prevents_second_pull_across_bare_init_and_subdir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare, _clone_a, clone_b = setup_bare_and_clones(tmp_path)
    subdir = clone_b / "nested"
    subdir.mkdir()

    real_pull = _init_git_sync._rebase_pull_repo
    pull_calls: list[Path] = []

    def spy_pull(repo_path: Path, *, command_label: str) -> _GitSyncResult:
        pull_calls.append(repo_path.resolve(strict=False))
        return real_pull(repo_path, command_label=command_label)

    monkeypatch.setattr(_init_git_sync, "_rebase_pull_repo", spy_pull)
    monkeypatch.chdir(clone_b)
    assert (
        run_init_onboarding(
            init_args(yes=True),
            specs=(memory_spec(),),
            stdin=StringIO(),
            input_func=_reject_prompt,
        )
        == 0
    )
    assert pull_calls == [clone_b.resolve(strict=False)]

    # Calling sync_init_repos on a subdirectory shares the invocation's git_root.
    args = init_args()
    sync_init_repos(
        args, command_label="init", project_root=clone_b, include_chezmoi=False
    )
    sync_init_repos(
        args, command_label="init", project_root=subdir, include_chezmoi=False
    )
    assert len(pull_calls) == 2


def test_unit_agent_run_skips_project_and_chezmoi_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chezmoi_home = tmp_path / "chezmoi" / "home"
    (chezmoi_home / "dot_config" / "sase").mkdir(parents=True)
    patch_env_paths(monkeypatch, tmp_path, use_chezmoi=True, chezmoi_home=chezmoi_home)
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / ".git").mkdir()

    pull_mock = MagicMock(side_effect=AssertionError("agent must not pull"))
    monkeypatch.setattr(_init_git_sync, "_rebase_pull_repo", pull_mock)
    monkeypatch.setenv("SASE_AGENT_NAME", "worker")

    assert (
        sync_init_repos(
            init_args(),
            command_label="init",
            include_project=True,
            include_chezmoi=True,
            project_root=project_dir,
        )
        == ()
    )
    pull_mock.assert_not_called()

    # SASE_GATE_COMMAND=1 allows chezmoi sync while still skipping project sync.
    seen: list[Path] = []
    monkeypatch.setattr(
        _init_git_sync,
        "_rebase_pull_repo",
        lambda path, *, command_label: (
            seen.append(path) or _GitSyncResult("skipped", git_root=path)
        ),
    )
    monkeypatch.setenv("SASE_GATE_COMMAND", "1")
    sync_init_repos(
        init_args(),
        command_label="init",
        include_project=True,
        include_chezmoi=True,
        project_root=project_dir,
    )
    assert seen == [chezmoi_home.parent.resolve(strict=False)]


def test_unit_check_modes_validate_and_doctor_never_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare, clone_a, clone_b = setup_bare_and_clones(tmp_path)
    monkeypatch.chdir(clone_a)
    assert run_init_memory(memory_init_args()) == 0
    git(clone_b, "pull", "-q", "--rebase")

    # Advance remote so clone_b is genuinely behind.
    write(
        clone_a / "sase" / "memory" / "drift.md",
        short_note("# Drift\n\nRemote drift.\n"),
    )
    assert run_init_memory(memory_init_args(message="push drift")) == 0
    stale_b_head = git(clone_b, "rev-parse", "HEAD")

    pull_mock = MagicMock(side_effect=AssertionError("--check must never pull"))
    monkeypatch.setattr(_init_git_sync, "_rebase_pull_repo", pull_mock)
    monkeypatch.chdir(clone_b)

    # apply_only: all --check commands and JSON mode stay offline and read-only.
    assert run_init_memory(memory_init_args(check=True)) == 0
    assert (
        run_init_onboarding(
            init_args(check=True),
            specs=(memory_spec(),),
            stdin=StringIO(),
            input_func=_reject_prompt,
        )
        == 0
    )
    buf = StringIO()
    json_console = Console(file=buf, highlight=False, soft_wrap=True)
    assert (
        run_init_onboarding(
            init_args(check=True, json_mode=True),
            specs=(memory_spec(),),
            stdin=StringIO(),
            input_func=_reject_prompt,
            console=json_console,
        )
        == 0
    )
    assert json.loads(buf.getvalue())["status"] == "current"

    pfile = tmp_path / "clone_b.sase"
    pfile.write_text("NAME: clone_b\n", encoding="utf-8")
    target = InitProjectTarget("clone_b", "clone_b", pfile, clone_b)
    assert (
        run_init_onboarding_all(
            init_args(check=True, all_projects=True),
            specs=(memory_spec(),),
            stdin=StringIO(),
            input_func=_reject_prompt,
            targets=(target,),
        )
        == 0
    )

    monkeypatch.setattr(
        "sase.doctor.checks_config_init.iter_init_command_specs",
        lambda: (memory_spec(),),
    )
    check_config_init(
        DoctorContext(cwd=clone_b, project=None, sase_home=tmp_path / ".sase", env={})
    )
    pull_mock.assert_not_called()

    # Subprocess `sase init memory --check` (used by `sase validate`) never pulls.
    proc = subprocess.run(
        [sys.executable, "-m", "sase", "init", "memory", "--check"],
        cwd=clone_b,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert git(clone_b, "rev-parse", "HEAD") == stale_b_head


def test_real_git_pull_invalidates_config_repo_and_task_type_caches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare, clone_a, clone_b = setup_bare_and_clones(tmp_path)

    monkeypatch.chdir(clone_b)
    assert "pulled_only" not in get_task_type_registry().by_slug
    assert config_core.load_merged_config().get("custom_pulled_flag") is None

    write(
        clone_a / "sase" / "sase.yml",
        (
            "is_sase_managed: true\n"
            "custom_pulled_flag: true\n"
            "bead:\n"
            "  task_types:\n"
            "    - schema_version: 1\n"
            "      task_type: pulled_only\n"
            "      label: Pulled Only\n"
            "      summary: Added remotely.\n"
            "      when_to_use: Added remotely.\n"
            "      triage:\n"
            "        min_plus_ones: 1\n"
        ),
    )
    git(clone_a, "add", "sase/sase.yml")
    git(clone_a, "commit", "-q", "-m", "add remote task type")
    git(clone_a, "push", "-q")

    reset_calls = 0
    real_reset_identity = _linked_repo_identity.reset_repo_identity_caches

    def spy_reset_identity() -> None:
        nonlocal reset_calls
        reset_calls += 1
        real_reset_identity()

    monkeypatch.setattr(
        _linked_repo_identity, "reset_repo_identity_caches", spy_reset_identity
    )

    result = _rebase_pull_repo(clone_b, command_label="init")
    assert result.status == "synced"
    assert reset_calls == 1
    assert "pulled_only" in get_task_type_registry().by_slug
    assert config_core.load_merged_config().get("custom_pulled_flag") is True


def test_chezmoi_lock_timeout_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    chezmoi_home = tmp_path / "chezmoi" / "home"
    chezmoi_home.mkdir(parents=True)
    patch_env_paths(monkeypatch, tmp_path, use_chezmoi=True, chezmoi_home=chezmoi_home)

    @contextmanager
    def timeout_lock(_git_root: Path, _label: str):
        raise LockTimeoutError(tmp_path / "lock", 120.0)
        yield  # pragma: no cover

    monkeypatch.setattr(_init_git_sync, "chezmoi_deploy_lock", timeout_lock)
    monkeypatch.chdir(tmp_path)

    exit_code = run_init_onboarding(
        init_args(yes=True),
        specs=(memory_spec(),),
        stdin=StringIO(),
        input_func=_reject_prompt,
    )
    assert exit_code == 1
    assert (
        "timed out waiting for exclusive chezmoi deploy lock" in capsys.readouterr().out
    )

    assert run_init_memory(memory_init_args()) == 1
    assert (
        "timed out waiting for exclusive chezmoi deploy lock" in capsys.readouterr().err
    )


def test_batch_chezmoi_sync_failure_aborts_before_projects_and_json_surfaces_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.main import init_onboarding
    from sase.main._init_onboarding_check import emit_cwd_check_json
    from sase.main._init_onboarding_types import InitRunResult
    from sase.main.init_project_scope import InitProjectInventory

    project_ws = tmp_path / "proj"
    project_ws.mkdir()
    (project_ws / ".git").mkdir()
    pfile = tmp_path / "proj.sase"
    pfile.write_text("NAME: proj\n", encoding="utf-8")
    target = InitProjectTarget("proj", "proj", pfile, project_ws)

    monkeypatch.setattr(
        init_onboarding,
        "resolve_init_project_inventory",
        lambda: InitProjectInventory((target,)),
    )
    monkeypatch.setattr(
        init_onboarding,
        "sync_init_repos",
        lambda *_args, **_kwargs: (
            _GitSyncResult(
                "failed", error="init --all: pull failed in /chezmoi: conflict"
            ),
        ),
    )
    planned: list[str] = []
    from sase.main.init_plan import InitPlan
    from sase.main.init_registry import InitCommandSpec

    spy_spec = InitCommandSpec(
        name="memory",
        label="Memory",
        plan=lambda _args: (
            planned.append("called"),
            InitPlan("memory", "Memory", "", ()),
        )[1],
        run=lambda _args: 0,
    )
    monkeypatch.chdir(tmp_path)
    assert (
        run_init_onboarding_all(
            init_args(yes=True, all_projects=True),
            specs=(spy_spec,),
            stdin=StringIO(),
            input_func=_reject_prompt,
        )
        == 1
    )
    assert planned == []
    assert "pull failed in /chezmoi: conflict" in capsys.readouterr().out

    # Verify InitRunResult error propagation in JSON check helper.
    buf = StringIO()
    json_console = Console(file=buf, highlight=False, soft_wrap=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sase.main.init_check_json.resolve_cwd_init_project_identity",
        lambda: ("demo", "Demo"),
    )
    emit_cwd_check_json(
        (),
        InitRunResult(1, "failed", error="init: pull failed"),
        console=json_console,
    )
    payload = json.loads(buf.getvalue())
    assert payload["status"] == "blocked"
    assert payload["projects"][0]["error"] == "init: pull failed"
