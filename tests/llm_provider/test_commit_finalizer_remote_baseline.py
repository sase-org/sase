"""Origin-less managed checkouts must not look clean or fully pushed."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from sase.commit_instructions import build_commit_details
from sase.finalizers.commit_types import BuiltinCommitFinalizerError
from sase.finalizers.commit_validation import raise_if_remote_baseline_missing
from sase.llm_provider.commit_finalizer_remote_baseline import (
    RemoteBaselineMissing,
    _is_managed_checkout,
    ensure_managed_remote_baseline,
)
from sase.llm_provider.commit_finalizer_state import collect_dirty_state
from sase.llm_provider.types import InvokeResult


def _run_git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _run_git(path, "init", "-q", "-b", "main")
    _run_git(path, "config", "user.name", "SASE Test")
    _run_git(path, "config", "user.email", "sase-test@example.invalid")
    (path / "README").write_text("init\n", encoding="utf-8")
    _run_git(path, "add", "README")
    _run_git(path, "commit", "-q", "-m", "initial")
    return path


def _write_marker(checkout: Path, *, primary: Path) -> None:
    marker_dir = checkout / ".sase"
    marker_dir.mkdir(parents=True, exist_ok=True)
    (marker_dir / "checkout.json").write_text(
        json.dumps(
            {
                "project_name": "demo",
                "project_key": "demo",
                "workspace_num": 2,
                "primary_workspace_dir": str(primary),
                "registry_path": str(primary / "missing-registry.json"),
                "schema_version": 1,
            }
        ),
        encoding="utf-8",
    )


def test_origin_less_checkout_still_reports_dirty_files(tmp_path: Path) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    repo = _init_repo(tmp_path / "repo")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    _run_git(repo, "remote", "add", "origin", str(remote))
    _run_git(repo, "push", "-q", "-u", "origin", "HEAD")
    _run_git(repo, "remote", "remove", "origin")
    _write_marker(repo, primary=primary)
    (repo / "dirty.txt").write_text("dirty\n", encoding="utf-8")

    has_changes, files, _instruction, _details = build_commit_details(str(repo))
    assert has_changes
    assert any("dirty.txt" in path for path in files)

    dirty = collect_dirty_state(str(repo), artifact_root=tmp_path / "artifacts")
    assert dirty.repos
    assert any("dirty.txt" in path for path in dirty.repos[0].changed_files)


def test_ensure_managed_remote_baseline_raises_when_unrestorable(
    tmp_path: Path,
) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    checkout = _init_repo(tmp_path / "ws_2")
    _write_marker(checkout, primary=primary)
    assert _is_managed_checkout(str(checkout))

    with pytest.raises(RemoteBaselineMissing) as exc_info:
        ensure_managed_remote_baseline(str(checkout))
    assert str(checkout) in exc_info.value.repo_path


def test_raise_if_remote_baseline_missing_fails_commit_instance(
    tmp_path: Path,
) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    checkout = _init_repo(tmp_path / "ws_2")
    _write_marker(checkout, primary=primary)

    with pytest.raises(BuiltinCommitFinalizerError) as exc_info:
        raise_if_remote_baseline_missing(
            str(checkout),
            None,
            instance_id="commit",
            invoke_result=InvokeResult(content="done"),
        )
    diagnostic = exc_info.value.result.diagnostics[0]
    assert diagnostic.code == "remote_baseline_missing"
    assert str(checkout) in diagnostic.message


def test_unmanaged_checkout_without_origin_does_not_fail_closed(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "unmanaged")
    assert ensure_managed_remote_baseline(str(repo)) is None


def test_ensure_managed_remote_baseline_retries_after_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    checkout = _init_repo(tmp_path / "ws_2")
    _write_marker(checkout, primary=primary)
    refs = iter([None, "origin/main"])
    monkeypatch.setattr(
        "sase.llm_provider.commit_finalizer_remote_baseline.git_remote_tracking_ref",
        lambda _path: next(refs),
    )
    monkeypatch.setattr(
        "sase.llm_provider.commit_finalizer_remote_baseline.restore_managed_origin_best_effort",
        lambda _path: True,
    )
    assert ensure_managed_remote_baseline(str(checkout)) == "origin/main"
