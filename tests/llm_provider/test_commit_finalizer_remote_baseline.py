"""Origin-less managed checkouts must not look clean or fully pushed."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from sase.commit_instructions import build_commit_details
from sase.finalizers.commit_types import BuiltinCommitFinalizerError
from sase.finalizers.commit_validation import raise_if_remote_baseline_missing
from sase.finalizers.declaration import publish_final_context
from sase._linked_repo_markers import record_opened_linked_repo
from sase.linked_repos import materialize_linked_repo_workspace
from sase.llm_provider.commit_finalizer_remote_baseline import (
    RemoteBaselineMissing,
    ensure_managed_remote_baseline,
)
from sase.llm_provider.commit_finalizer_state import collect_dirty_state
from sase.llm_provider.commit_finalizer_git_status import scan_unpushed_commits
from sase.llm_provider.types import InvokeResult
from tests.finalizer_declaration_channel_test_helpers import (
    persist_default_plan,
    prepare_agent_env,
)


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


def _make_linked_clone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    artifacts: Path,
    with_primary_remote: bool,
) -> tuple[Path, Path, Path | None]:
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    primary = _init_repo(tmp_path / "primary-linked")
    remote: Path | None = None
    if with_primary_remote:
        remote = tmp_path / "linked-origin.git"
        subprocess.run(
            ["git", "init", "--bare", "-q", "--initial-branch=main", str(remote)],
            check=True,
        )
        _run_git(primary, "remote", "add", "origin", str(remote))
        _run_git(primary, "push", "-q", "-u", "origin", "main")

    linked = tmp_path / "host_7" / "sase" / "repos" / "linked" / "core"
    with patch("sase.sdd.store.ensure_workspace_sdd_clone"):
        materialize_linked_repo_workspace(
            primary_dir=str(primary),
            workspace_dir=str(linked),
            workspace_num=7,
            expected_remote_url=str(remote) if remote is not None else None,
        )

    metadata = [
        {
            "name": "core",
            "kind": "linked",
            "workspace_num": 7,
            "workspace_dir": str(linked),
            "primary_dir": str(primary),
            "remote_url": str(remote) if remote is not None else None,
            "auto_clone": True,
        }
    ]
    monkeypatch.setenv("SASE_LINKED_REPOS_JSON", json.dumps(metadata))
    record_opened_linked_repo(
        "core", str(linked), reason="finalizer baseline regression"
    )
    return primary, linked, remote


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
        lambda _path, **_kwargs: True,
    )
    assert ensure_managed_remote_baseline(str(checkout)) == "origin/main"


def test_missing_managed_checkout_has_no_remote_baseline_obligation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    prepare_agent_env(monkeypatch, artifacts)
    primary = _init_repo(tmp_path / "primary")
    monkeypatch.setenv("SASE_GIT_WORKSPACE_DIR", str(primary))
    missing = primary / "sase" / "repos" / "linked" / "core"
    monkeypatch.setenv(
        "SASE_LINKED_REPOS_JSON",
        json.dumps(
            [
                {
                    "name": "core",
                    "kind": "linked",
                    "workspace_num": 7,
                    "workspace_dir": str(missing),
                    "primary_dir": str(primary),
                    "remote_url": None,
                    "auto_clone": False,
                }
            ]
        ),
    )
    (artifacts / "finalizer_baseline.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "repositories": [
                    {
                        "repo_id": "external:linked/core",
                        "path": str(missing),
                        "kind": "external",
                        "name": "linked/core",
                        "scope": "run_start",
                        "captured_at": "2026-12-06T00:00:00+00:00",
                        "head": "deadbeef",
                        "fingerprints": {},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    persist_default_plan(artifacts)

    publication = publish_final_context()

    assert not publication.submission_required
    assert all(Path(item.path) != missing for item in publication.context.obligations)
    assert ensure_managed_remote_baseline(str(missing)) is None
    raise_if_remote_baseline_missing(
        str(primary),
        artifacts,
        instance_id="commit",
        invoke_result=InvokeResult(content="done"),
    )


def test_materialized_opened_linked_clone_restores_and_enters_commit_scans(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    primary, linked, remote = _make_linked_clone(
        tmp_path,
        monkeypatch,
        artifacts=artifacts,
        with_primary_remote=True,
    )
    assert remote is not None
    _run_git(linked, "config", "user.name", "SASE Test")
    _run_git(linked, "config", "user.email", "sase-test@example.invalid")
    (linked / "tooling.txt").write_text("tooling commit\n", encoding="utf-8")
    _run_git(linked, "add", "tooling.txt")
    _run_git(linked, "commit", "-q", "-m", "SASE_TYPE=memory tooling commit")
    local_sha = _run_git(linked, "rev-parse", "HEAD")
    _run_git(linked, "remote", "remove", "origin")
    (linked / "dirty.txt").write_text("ordinary dirty work\n", encoding="utf-8")

    raise_if_remote_baseline_missing(
        str(primary),
        artifacts,
        instance_id="commit",
        invoke_result=InvokeResult(content="done"),
    )

    assert _run_git(linked, "remote", "get-url", "origin") == str(remote)
    scan = scan_unpushed_commits(str(linked), fetch=False)
    assert scan.remote_tracking_ref == "origin/main"
    assert any(sha == local_sha for sha, _tree, _message in scan.records)
    dirty = collect_dirty_state(str(primary), artifact_root=artifacts)
    linked_repo = next(repo for repo in dirty.repos if Path(repo.path) == linked)
    assert "dirty.txt" in linked_repo.changed_files


def test_unrestorable_opened_linked_clone_cannot_be_clean_not_triggered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    prepare_agent_env(monkeypatch, artifacts)
    primary, linked, remote = _make_linked_clone(
        tmp_path,
        monkeypatch,
        artifacts=artifacts,
        with_primary_remote=True,
    )
    assert remote is not None
    _run_git(primary, "remote", "remove", "origin")
    metadata = json.loads(os.environ["SASE_LINKED_REPOS_JSON"])
    metadata[0]["remote_url"] = None
    monkeypatch.setenv("SASE_LINKED_REPOS_JSON", json.dumps(metadata))
    monkeypatch.setenv("SASE_GIT_WORKSPACE_DIR", str(primary))
    _run_git(linked, "config", "user.name", "SASE Test")
    _run_git(linked, "config", "user.email", "sase-test@example.invalid")
    (linked / "tooling.txt").write_text("tooling commit\n", encoding="utf-8")
    _run_git(linked, "add", "tooling.txt")
    _run_git(
        linked,
        "commit",
        "-q",
        "-m",
        "memory tooling fold",
        "-m",
        "SASE_TYPE=memory",
    )
    _run_git(linked, "remote", "remove", "origin")
    persist_default_plan(artifacts)

    publication = publish_final_context()
    assert publication.context.requirements[0].trigger == "dirty_repository"
    assert any(
        obligation.display_name == "sibling:core"
        for obligation in publication.context.obligations
    )

    with pytest.raises(BuiltinCommitFinalizerError) as exc_info:
        raise_if_remote_baseline_missing(
            str(primary),
            artifacts,
            instance_id="commit",
            invoke_result=InvokeResult(content="done"),
        )
    diagnostic = exc_info.value.result.diagnostics[0]
    assert diagnostic.code == "remote_baseline_missing"
    assert str(linked) in diagnostic.message
