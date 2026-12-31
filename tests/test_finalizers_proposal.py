"""Full proposal stitches against disposable worktrees and bare remotes."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sase.finalizers.plan import resolve_and_persist_finalizer_plan
from sase.llm_provider.commit_finalizer_baseline import capture_dirty_baseline
from sase.llm_provider._invoke import invoke_agent
from sase.llm_provider.types import InvokeResult
from sase.macro.directives import PromptDirectives
from sase.sdd.store import SDD_STORAGE_SIDECAR_REPOS, SddStore
from tests.finalizers_live_e2e_test_helpers import (
    attach_bare_remote,
    init_live_repo,
    isolate_host_config,
    load_result,
    prepare_live_env,
    run_git,
    submit_from_context,
)
from tests.llm_provider._commit_finalizer_sibling_helpers import mark_opened_linked


def test_two_proposals_same_second_and_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the model is stubbed. Even the stitch CLI runs in a subprocess."""
    isolate_host_config(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / ".config" / "sase"
    config.mkdir(parents=True)
    (config / "sase_test.yml").write_text(
        "id:\n  username: alice\n  machine_name: test\n"
    )
    (tmp_path / "sase-home").mkdir(exist_ok=True)
    (tmp_path / "sase-home" / "machine_name").write_text("test\n")
    monkeypatch.setenv("SASE_COMMIT_METHOD", "create_proposal")
    monkeypatch.setenv("SASE_AGENT_CL_NAME", "cache")
    monkeypatch.setenv("SASE_BEAD_ID", "demo-1")
    # Freeze only the diff filename clock inside the actual stitch subprocesses.
    (tmp_path / "sitecustomize.py").write_text(
        "from sase.workflows.commit_utils import workspace\n"
        "workspace.generate_timestamp = lambda: '261230_120000'\n"
    )
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")])
    )
    base = init_live_repo(tmp_path / "base")
    linked = init_live_repo(tmp_path / "library")
    report = init_live_repo(tmp_path / "research")
    plans = init_live_repo(tmp_path / "plans")
    attach_bare_remote(report, tmp_path / "research.git")
    attach_bare_remote(linked, tmp_path / "library.git")
    attach_bare_remote(base, tmp_path / "base.git")
    monkeypatch.setenv(
        "SASE_LINKED_REPOS_JSON",
        json.dumps(
            [
                {
                    "name": "research",
                    "workspace_dir": str(report),
                    "remote_url": str(tmp_path / "research.git"),
                }
            ]
        ),
    )
    store = SddStore(
        storage=SDD_STORAGE_SIDECAR_REPOS,
        sdd_dir=plans,
        repo_root=plans,
        sidecar_dirs={"research": report},
    )
    monkeypatch.setattr("sase.sdd.store.resolve_sdd_store", lambda *_args: store)
    saved: set[Path] = set()
    for name in ("first", "second"):
        _run_proposal(name, base, linked, report, saved, monkeypatch)
    assert len(saved) == 3


def _run_proposal(
    name: str,
    base: Path,
    linked: Path,
    report: Path,
    saved: set[Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path = base.parent
    repo = tmp_path / name
    run_git(tmp_path, "clone", "-q", str(base), str(repo))
    artifacts = tmp_path / f"{name}-artifacts"
    prepare_live_env(monkeypatch, artifacts, repo)
    monkeypatch.setenv("SASE_AGENT_TIMESTAMP", f"run-{name}")
    monkeypatch.setenv("SASE_AGENT_NAME", name)
    if name == "first":
        mark_opened_linked(monkeypatch, artifacts, "library", linked)
    capture_dirty_baseline(str(repo), str(artifacts))
    binary = b"\x00\xfe" + name.encode()

    def propose(*args: object, **kwargs: object) -> InvokeResult:
        (repo / "README.md").write_bytes(f"{name}  \r\n".encode())
        (repo / "added.bin").write_bytes(binary)
        if name == "first":
            (linked / "new.py").write_text("answer = 42\n")
            (report / "report.md").write_text("first report\n")
        submit_from_context(artifacts)
        return InvokeResult(content="done")

    provider = MagicMock()
    provider.invoke.side_effect = propose
    provider.resolve_model_name.return_value = "model"
    monkeypatch.setattr(
        "sase.llm_provider._invoke.get_provider", lambda *_args, **_kwargs: provider
    )
    invoke_agent(
        "propose a change",
        agent_type="test",
        suppress_output=True,
        artifacts_dir=str(artifacts),
        skip_preprocessing=True,
        directives=PromptDirectives(),
    )
    provider.invoke.assert_called_once()
    result = load_result(artifacts)
    assert result["status"] == "success"
    assert "diff_sha256" in json.dumps(result)
    rows = json.loads((artifacts / "commit_results.json").read_text())
    proposals = {r["repo_name"]: r for r in rows if r["method"] == "create_proposal"}
    assert set(proposals) == ({"main", "library"} if name == "first" else {"main"})
    assert len(rows) == (3 if name == "first" else 1)
    assert (
        json.loads((artifacts / "commit_result.json").read_text()) == proposals["main"]
    )
    for key, row in proposals.items():
        target = repo if key == "main" else linked
        assert Path(row["cwd"]) == target
        assert row["run_id"] == f"run-{name}"
        assert not row.get("commit_sha")
        path = Path(row["diff_path"]).expanduser()
        assert path.name.startswith("cache-261230_120000")
        assert path not in saved
        saved.add(path)
        assert row["diff_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert not run_git(target, "status", "--porcelain").stdout
        assert run_git(target, "rev-list", "--count", "HEAD").stdout.strip() == "1"
        run_git(target, "apply", "--check", str(path))
        run_git(target, "apply", str(path))
        if key == "main":
            assert (target / "README.md").read_bytes() == f"{name}  \r\n".encode()
            assert (target / "added.bin").read_bytes() == binary
        else:
            assert (target / "new.py").read_text() == "answer = 42\n"
            (target / "new.py").unlink()
    assert not (artifacts / "commit_state.json").exists()
    if name == "first":
        (commit,) = (r for r in rows if r["method"] == "create_commit")
        assert commit["repo_name"] == "research"
        assert (
            commit["commit_sha"]
            == run_git(
                tmp_path / "research.git", "rev-parse", "refs/heads/main"
            ).stdout.strip()
        )
        assert (
            run_git(tmp_path / "research.git", "show", "main:report.md").stdout
            == "first report\n"
        )


def test_proposal_recovered_after_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lose the stitch response after cleanup, then restart the real finalizer."""
    from sase.finalizers.commit import (
        BuiltinCommitFinalizerError,
        execute_commit_finalizer,
        run_stitch_create,
    )
    from sase.finalizers.executor import FinalizerExecutionContext
    from sase.llm_provider.commit_finalizer_state import collect_dirty_state
    from tests.finalizers_live_e2e_test_helpers import commit_instance

    isolate_host_config(monkeypatch, tmp_path)
    repo = init_live_repo(tmp_path / "repo")
    attach_bare_remote(repo, tmp_path / "remote.git")
    artifacts = tmp_path / "artifacts"
    prepare_live_env(monkeypatch, artifacts, repo)
    monkeypatch.setenv("SASE_COMMIT_METHOD", "create_proposal")
    capture_dirty_baseline(str(repo), str(artifacts))
    resolve_and_persist_finalizer_plan(PromptDirectives(), artifacts_dir=str(artifacts))
    (repo / "README.md").write_text("recover me\n")
    submit_from_context(artifacts)
    context = FinalizerExecutionContext(
        artifacts_dir=str(artifacts),
        plan_digest="plan",
        run_id="run-1",
        agent_id="agent-1",
        turn_nonce="nonce-1",
    )
    (dirty,) = collect_dirty_state(str(repo), artifact_root=artifacts).repos
    result = run_stitch_create(dirty, "fix(final): live acceptance commit", (), context)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not run_git(repo, "status", "--porcelain").stdout
    (marker,) = json.loads((artifacts / "commit_results.json").read_text())
    path = Path(marker["diff_path"])
    # The legacy singleton can be missing or belong to another repository.
    (artifacts / "commit_result.json").unlink()

    provider = MagicMock()
    stitch = MagicMock(side_effect=AssertionError("must not create another stitch"))

    def recover() -> None:
        execution = execute_commit_finalizer(
            commit_instance(),
            context,
            provider=provider,
            invoke_result=InvokeResult(content="done"),
            model_tier="large",
            suppress_output=True,
            model_override=None,
            stitch_runner=stitch,
        )
        assert execution.result.status == "success"
        assert any(
            e.kind == "diff_sha256" and e.value == marker["diff_sha256"]
            for e in execution.result.evidence
        )

    recover()
    provider.invoke.assert_not_called()
    stitch.assert_not_called()
    original = path.read_bytes()
    path.write_bytes(b"corrupt")
    with pytest.raises(BuiltinCommitFinalizerError, match="discarded|vanished"):
        recover()
    (artifacts / "commit_results.json").write_text(
        json.dumps([{**marker, "pushed": False}])
    )
    with pytest.raises(BuiltinCommitFinalizerError, match="discarded|vanished"):
        recover()
    path.write_bytes(original)
    for key in ("repository_digest", "run_id", "cwd", "repo_name"):
        (artifacts / "commit_results.json").write_text(
            json.dumps([{**marker, key: "other"}])
        )
        with pytest.raises(BuiltinCommitFinalizerError, match="discarded|vanished"):
            recover()


def test_proposal_readback_and_record_required_before_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.vcs_provider.plugins.bare_git import BareGitPlugin
    from sase.workflows.commit_utils import workspace

    isolate_host_config(monkeypatch, tmp_path)
    repo = init_live_repo(tmp_path / "repo")
    artifacts = tmp_path / "artifacts"
    prepare_live_env(monkeypatch, artifacts, repo)
    (repo / "README.md").write_text("valuable\n")
    (repo / "new.bin").write_bytes(b"\x00\xff")
    before = run_git(repo, "status", "--porcelain").stdout
    plugin = BareGitPlugin()

    def corrupt(name: str, patch: bytes) -> Path:
        path = artifacts / "corrupted.diff"
        path.write_bytes(patch[:-1])
        return path

    with monkeypatch.context() as scoped:
        scoped.setattr(workspace, "save_diff_bytes", corrupt)
        ok, error = plugin.vcs_create_proposal({}, str(repo))
        assert not ok and error and "verification" in error
        assert not (artifacts / "commit_results.json").exists()
        assert run_git(repo, "status", "--porcelain").stdout == before

    with monkeypatch.context() as scoped:
        scoped.setattr(
            "sase.workflows.commit.commit_tracking.write_result_marker",
            lambda *a, **kw: False,
        )
        ok, error = plugin.vcs_create_proposal({}, str(repo))
        assert not ok and error and "record" in error
        assert run_git(repo, "status", "--porcelain").stdout == before
    assert (repo / "README.md").read_text() == "valuable\n"
    assert (repo / "new.bin").read_bytes() == b"\x00\xff"


def test_retry_after_record_before_cleanup_reuses_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.vcs_provider.plugins.bare_git import BareGitPlugin
    from sase.workflows.commit import commit_tracking

    isolate_host_config(monkeypatch, tmp_path)
    repo = init_live_repo(tmp_path / "repo")
    artifacts = tmp_path / "artifacts"
    prepare_live_env(monkeypatch, artifacts, repo)
    (repo / "README.md").unlink()
    (repo / "new").write_text("file\n")
    run_git(repo, "add", "-A")
    plugin = BareGitPlugin()
    ledger = artifacts / "commit_results.json"
    unpushed = {
        "method": "create_commit",
        "pushed": False,
        "run_id": "run-1",
        "cwd": str(repo),
        "commit_sha": "deadbeef",
        "result": "deadbeef",
    }
    ledger.write_text(json.dumps([unpushed]))
    write = commit_tracking.write_result_marker

    def crash(*args: object, **kwargs: object) -> bool:
        assert write(*args, **kwargs)  # type: ignore[arg-type]
        raise OSError("interrupted before cleanup")

    with monkeypatch.context() as scoped:
        scoped.setattr(commit_tracking, "write_result_marker", crash)
        ok, error = plugin.vcs_create_proposal({}, str(repo))
        assert not ok and error and "interrupted" in error
    assert (repo / "new").is_file()
    failed_push, marker = json.loads(ledger.read_text())
    assert failed_push == unpushed
    assert marker["run_id"] == unpushed["run_id"]
    expected = (True, marker["diff_path"])
    assert plugin.vcs_create_proposal({}, str(repo)) == expected
    assert not run_git(repo, "status", "--porcelain").stdout
    assert plugin.vcs_create_proposal({}, str(repo)) == expected
    assert json.loads(ledger.read_text()) == [unpushed, marker]
    run_git(repo, "apply", marker["diff_path"])
    assert not (repo / "README.md").exists()
    assert (repo / "new").read_text() == "file\n"
