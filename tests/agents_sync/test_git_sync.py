from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest
import sase_core_rs

from sase.agents_sync import git_sync
from sase.agents_sync.git import _noninteractive_git_env, run_git
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import (
    apply_payload_atomic,
    content_digest,
    owner_manifest_path,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import (
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    V2PublicationCounts,
    V2RunRecord,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.retryability_wire import (
    RETRYABILITY_VERDICT_CREDENTIAL_UNCONFIRMED,
    RETRYABILITY_VERDICT_TRANSIENT,
    RETRYABILITY_WIRE_SCHEMA_VERSION,
    RetryabilityVerdictWire,
)
from sase.git_credential_retry import CredentialRetryBudget
from sase.sdd._git_network import run_sdd_network_git_with_retries
from sase.git_lock_retry import STALE_GIT_INDEX_LOCK_MIN_AGE_SECONDS

from tests.agents_sync.git_sync_fixtures import (
    git,
    patch_payload_pass,
    setup_repo,
    target,
)


def test_default_sync_lock_timeout_waits_briefly() -> None:
    assert git_sync.DEFAULT_SYNC_LOCK_TIMEOUT_SECONDS == 10.0


def test_full_sync_reuses_one_name_registry_load_session_for_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_target = target(tmp_path, tmp_path / "remote.git", tmp_path / "sidecar")
    events: list[str] = []

    class _Session:
        def __enter__(self) -> None:
            events.append("enter")

        def __exit__(self, *_args: object) -> None:
            events.append("exit")

    monkeypatch.setattr(git_sync, "name_registry_load_session", _Session)

    def build_inventory(
        _target: ProjectTarget,
        _identity: object,
        **_kwargs: object,
    ) -> ProjectHoodInventory:
        events.append("inventory")
        return ProjectHoodInventory(AgentOwnerIdentity("alice", "athena"), "proj", ())

    def reconcile(
        *_args: object,
        **_kwargs: object,
    ) -> V2PublicationCounts:
        events.append("reconcile")
        return V2PublicationCounts()

    monkeypatch.setattr(
        git_sync,
        "build_project_hood_inventory",
        build_inventory,
    )
    monkeypatch.setattr(
        git_sync,
        "reconcile_agent_hoods",
        reconcile,
    )

    git_sync._integrate_export_pass(
        sync_target,
        sync_target.sidecar_path,
        AgentOwnerIdentity("alice", "athena"),
        run_git,
    )

    assert events == ["enter", "inventory", "reconcile", "exit"]


def test_full_sync_transaction_commits_and_pushes_only_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    patch_payload_pass(monkeypatch)

    outcome = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert outcome.error is None
    assert outcome.pulled and outcome.committed and outcome.pushed
    assert outcome.hoods_published == 1
    verify = tmp_path / "verify"
    git(tmp_path, "clone", str(remote), str(verify))
    assert (
        verify / "agents" / "local.athena.worker" / "chat.md"
    ).read_text() == "chat\n"
    assert git(verify, "log", "-1", "--format=%s").stdout.strip() == (
        "chore(agents): sync from local.athena"
    )
    assert json.loads((verify / "manifest.json").read_text()) == {
        "schema_version": 1,
        "agents": {},
    }


def _object_relpath(content: bytes) -> str:
    return sase_core_rs.artifact_object_relpath(hashlib.sha256(content).hexdigest())


def _patch_object_writing_pass(
    monkeypatch: pytest.MonkeyPatch,
    contents: list[bytes],
    *,
    fail_after_write: bool = False,
) -> list[int]:
    """Patch the export pass to also write content-addressed archive objects."""

    calls = patch_payload_pass(monkeypatch)
    payload_pass = git_sync.reconcile_agent_hoods

    def reconcile(target: ProjectTarget, repo: Path, **kwargs: object):
        counts = payload_pass(target, repo, **kwargs)
        for content in contents:
            path = repo / _object_relpath(content)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        if fail_after_write:
            raise RuntimeError("publication failed after object write")
        return counts

    monkeypatch.setattr(git_sync, "reconcile_agent_hoods", reconcile)
    return calls


def test_full_sync_commits_objects_written_by_the_export_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    contents = [b"object one", b"object two"]
    _patch_object_writing_pass(monkeypatch, contents)

    outcome = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert outcome.error is None
    assert outcome.pushed
    assert git(sidecar, "status", "--porcelain", "-uall").stdout == ""
    verify = tmp_path / "verify"
    git(tmp_path, "clone", str(remote), str(verify))
    for content in contents:
        assert (verify / _object_relpath(content)).read_bytes() == content
    assert git(verify, "log", "--format=%s").stdout.splitlines()[:2] == [
        "chore(agents): sync from local.athena",
        "chore(agents): publish pending prompt-archive objects",
    ]


def test_full_sync_failure_keeps_objects_and_the_next_sync_publishes_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    content = b"object written before the failure"
    relpath = _object_relpath(content)
    _patch_object_writing_pass(monkeypatch, [content], fail_after_write=True)

    failed = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert failed.error == "publication failed after object write"
    assert (sidecar / relpath).read_bytes() == content
    assert git(sidecar, "status", "--porcelain", "-uall").stdout == f"?? {relpath}\n"

    _patch_object_writing_pass(monkeypatch, [])
    recovered = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert recovered.error is None and recovered.pushed
    assert git(sidecar, "status", "--porcelain", "-uall").stdout == ""
    assert git(sidecar, "ls-files", "--", relpath).stdout.strip() == relpath
    assert git(remote, "cat-file", "-e", f"HEAD:{relpath}").returncode == 0


def test_full_sync_push_race_retry_keeps_committed_objects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    content = b"object that survives the retry"
    relpath = _object_relpath(content)
    _patch_object_writing_pass(monkeypatch, [content])
    intruder = tmp_path / "intruder"
    git(tmp_path, "clone", str(remote), str(intruder))
    git(intruder, "config", "user.name", "Intruder")
    git(intruder, "config", "user.email", "intruder@example.test")
    push_calls = 0

    def rejecting_runner(
        cwd: Path, args: list[str], *, network: bool = False, op: str = ""
    ) -> subprocess.CompletedProcess[str]:
        nonlocal push_calls
        if args == ["push"]:
            push_calls += 1
            if push_calls == 1:
                (intruder / "remote.txt").write_text("remote\n")
                git(intruder, "add", "remote.txt")
                git(intruder, "commit", "-m", "remote race")
                git(intruder, "push")
        return run_git(cwd, args, network=network, op=op)

    outcome = git_sync._sync_project(sync_target, "athena", git_runner=rejecting_runner)

    assert outcome.error is None
    assert outcome.push_attempts == 2
    assert (sidecar / relpath).read_bytes() == content
    assert git(sidecar, "status", "--porcelain", "-uall").stdout == ""
    assert git(sidecar, "rev-list", "--count", "@{upstream}..HEAD").stdout == "0\n"
    assert git(remote, "cat-file", "-e", f"HEAD:{relpath}").returncode == 0


def test_full_sync_recovers_dirty_payload_before_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    patch_payload_pass(monkeypatch)
    (sidecar / "manifest.json").write_text("stranded payload\n")
    stranded = sidecar / "agents" / "stranded" / "README.md"
    stranded.parent.mkdir()
    stranded.write_text("uncommitted payload\n")

    outcome = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert outcome.error is None
    assert outcome.pushed
    assert not stranded.exists()
    assert json.loads((sidecar / "manifest.json").read_text()) == {
        "schema_version": 1,
        "agents": {},
    }
    assert git(sidecar, "status", "--short").stdout == ""


def test_full_sync_clears_stale_index_lock_before_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    patch_payload_pass(monkeypatch)
    lock_path = sidecar / ".git" / "index.lock"
    lock_path.write_text("abandoned\n")
    old = lock_path.stat().st_mtime - STALE_GIT_INDEX_LOCK_MIN_AGE_SECONDS - 1
    os.utime(lock_path, (old, old))

    outcome = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert outcome.error is None
    assert outcome.pushed
    assert not lock_path.exists()
    assert git(sidecar, "status", "--short").stdout == ""


def test_full_sync_failure_after_payload_write_restores_clean_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)

    def fail_after_write(
        _target: ProjectTarget,
        repo: Path,
        **_kwargs: object,
    ) -> V2PublicationCounts:
        apply_payload_atomic(
            repo,
            {
                "README.md": b"# Stranded publication\n",
                "agents/stranded/README.md": b"# Stranded agent\n",
            },
        )
        raise RuntimeError("publication failed after payload write")

    monkeypatch.setattr(git_sync, "reconcile_agent_hoods", fail_after_write)

    outcome = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert outcome.error == "publication failed after payload write"
    assert not (sidecar / "README.md").exists()
    assert not (sidecar / "agents" / "stranded").exists()
    assert git(sidecar, "status", "--short").stdout == ""


def test_payload_commit_force_stages_user_ignored_hood(
    tmp_path: Path,
) -> None:
    _remote, _seed, sidecar = setup_repo(tmp_path)
    (sidecar / "README.md").write_text("# Hoods\n")
    (sidecar / "schema.json").write_text("{}\n")
    for directory in ("users", "families", "sessions"):
        root = sidecar / directory
        root.mkdir()
        (root / ".gitkeep").write_text("")
    git(sidecar, "add", "README.md", "schema.json", "users", "families", "sessions")
    git(
        sidecar,
        "-c",
        "user.name=Tests",
        "-c",
        "user.email=tests@example.test",
        "commit",
        "-m",
        "complete sidecar baseline",
    )
    excludes = tmp_path / "global-excludes"
    excludes.write_text("*.gz\n")
    git(sidecar, "config", "core.excludesFile", str(excludes))
    readme = sidecar / "agents" / "alice.athena.gz" / "README.md"
    readme.parent.mkdir()
    readme.write_text("# Ignored hood\n")
    assert git(sidecar, "check-ignore", "-v", str(readme)).stdout

    owner = AgentOwnerIdentity("alice", "athena")
    assert git_sync.commit_agents_payload_if_dirty(sidecar, owner, run_git) is True
    head = git(sidecar, "rev-parse", "HEAD").stdout.strip()
    assert (
        git(sidecar, "show", "HEAD:agents/alice.athena.gz/README.md").stdout
        == "# Ignored hood\n"
    )

    assert git_sync.commit_agents_payload_if_dirty(sidecar, owner, run_git) is False
    assert git(sidecar, "rev-parse", "HEAD").stdout.strip() == head


def test_non_fast_forward_recomputes_and_retries_push_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    export_calls = patch_payload_pass(monkeypatch)
    intruder = tmp_path / "intruder"
    git(tmp_path, "clone", str(remote), str(intruder))
    git(intruder, "config", "user.name", "Intruder")
    git(intruder, "config", "user.email", "intruder@example.test")
    push_calls = 0

    def rejecting_runner(
        cwd: Path, args: list[str], *, network: bool = False, op: str = ""
    ) -> subprocess.CompletedProcess[str]:
        nonlocal push_calls
        if args == ["push"]:
            push_calls += 1
            if push_calls == 1:
                (intruder / "remote.txt").write_text("remote\n")
                git(intruder, "add", "remote.txt")
                git(intruder, "commit", "-m", "remote race")
                git(intruder, "push")
        return run_git(cwd, args, network=network, op=op)

    outcome = git_sync._sync_project(sync_target, "athena", git_runner=rejecting_runner)

    assert outcome.error is None
    assert outcome.push_attempts == 2
    assert outcome.pushed
    assert push_calls == 2
    assert len(export_calls) == 2
    assert not (sidecar / ".git" / "rebase-merge").exists()
    assert not (sidecar / ".git" / "rebase-apply").exists()


def test_research_migration_retry_preserves_competing_owner_and_tracked_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote, seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    owner = AgentOwnerIdentity("alice", "athena")
    competing_owner = AgentOwnerIdentity("bob", "zeus")
    project = V2ProjectIdentity("proj", "Project")

    def write_snapshot(
        root: Path,
        snapshot_owner: AgentOwnerIdentity,
        hood: str,
        runs: tuple[V2RunRecord, ...],
    ) -> None:
        snapshot = V2HoodSnapshot(
            snapshot_owner,
            project,
            hood,
            f"{snapshot_owner.username}.{snapshot_owner.machine_name}.{hood}",
            (f"{snapshot_owner.username}.{snapshot_owner.machine_name}.{hood}",),
            runs,
        )
        encoded = v2_json_bytes(snapshot.to_json_dict())
        snapshot_rel = snapshot_path(snapshot_owner, hood)
        snapshot_file = root / snapshot_rel
        snapshot_file.parent.mkdir(parents=True, exist_ok=True)
        snapshot_file.write_bytes(encoded)
        manifest = V2OwnerManifest(
            snapshot_owner,
            project,
            ((hood, V2OwnerHoodEntry(content_digest(encoded), None, len(runs), 0)),),
        )
        manifest_file = root / owner_manifest_path(snapshot_owner)
        manifest_file.parent.mkdir(parents=True, exist_ok=True)
        manifest_file.write_bytes(v2_json_bytes(manifest.to_json_dict()))

    legacy_run = V2RunRecord(
        "alice-legacy",
        "research.alpha--legacy",
        "alice.athena.research.alpha--legacy",
        "completed",
    )
    write_snapshot(seed, owner, "research", (legacy_run,))
    legacy_readme = seed / snapshot_path(owner, "research")
    (legacy_readme.parent / "README.md").write_text("# Legacy research\n")
    competing_run = V2RunRecord(
        "bob-original",
        "foo.original",
        "bob.zeus.foo.original",
        "completed",
    )
    write_snapshot(seed, competing_owner, "foo", (competing_run,))
    git(seed, "add", "users")
    git(seed, "commit", "-m", "seed legacy owner snapshots")
    git(seed, "push")

    intruder = tmp_path / "intruder"
    git(tmp_path, "clone", str(remote), str(intruder))
    git(intruder, "config", "user.name", "Intruder")
    git(intruder, "config", "user.email", "intruder@example.test")
    competing_update = V2RunRecord(
        "bob-remote-update",
        "foo.remote-update",
        "bob.zeus.foo.remote-update",
        "completed",
    )
    monkeypatch.setattr(
        git_sync,
        "build_project_hood_inventory",
        lambda *_args, **_kwargs: ProjectHoodInventory(owner, "proj", ()),
    )
    push_calls = 0

    def competing_runner(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        nonlocal push_calls
        if args == ["push"]:
            push_calls += 1
            if push_calls == 1:
                write_snapshot(
                    intruder,
                    competing_owner,
                    "foo",
                    (competing_run, competing_update),
                )
                git(intruder, "add", "users")
                git(intruder, "commit", "-m", "competing owner update")
                git(intruder, "push")
        return run_git(cwd, args, network=network, op=op)

    outcome = git_sync._sync_project(
        sync_target,
        owner,
        git_runner=competing_runner,
    )

    assert outcome.error is None
    assert outcome.pushed and outcome.push_attempts == 2
    verify = tmp_path / "verify-migration-retry"
    git(tmp_path, "clone", str(remote), str(verify))
    legacy_path = snapshot_path(owner, "research")
    assert not (verify / legacy_path).exists()
    assert (verify / snapshot_path(owner, "research.alpha")).is_file()
    assert (
        "D\t" + legacy_path
        in git(
            verify, "diff-tree", "--no-commit-id", "--name-status", "-r", "HEAD"
        ).stdout
    )
    competing_snapshot = json.loads(
        (verify / snapshot_path(competing_owner, "foo")).read_text()
    )
    assert {run["source_run_id"] for run in competing_snapshot["runs"]} == {
        "bob-original",
        "bob-remote-update",
    }


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (" ! [rejected] main -> main (non-fast-forward)", True),
        (" ! [rejected] main -> main (fetch first)", True),
        (" ! [rejected] main -> main (already exists)", True),
        (
            " ! [remote rejected] main -> main (cannot lock ref 'refs/heads/main': "
            "is at bd35e42 but expected b4b58c9)\n"
            "error: failed to push some refs",
            True,
        ),
        (" ! [remote rejected] main -> main (pre-receive hook declined)", False),
        ("fatal: unable to access 'https://github.com/x/y.git/'", False),
    ],
)
def test_is_agents_non_fast_forward_classifies_push_races(
    stderr: str, expected: bool
) -> None:
    result = subprocess.CompletedProcess(
        ["git", "push"], returncode=1, stdout="", stderr=stderr
    )

    assert git_sync.is_agents_non_fast_forward(result) is expected


def test_bounded_lock_contention_is_a_benign_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    patch_payload_pass(monkeypatch)
    lock_path = sidecar / ".git" / "sase-agents-sync.lock"
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        outcome = git_sync._sync_project(
            sync_target,
            "athena",
            git_runner=run_git,
            lock_timeout_seconds=0,
        )
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)

    assert outcome.error is None
    assert outcome.skip_reason == "agents sync lock is busy"


def test_missing_configured_remote_is_not_created(tmp_path: Path) -> None:
    missing = tmp_path / "missing.git"
    sync_target = target(tmp_path, missing, tmp_path / "sidecar")

    outcome = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert outcome.error is not None
    assert "could not clone" in outcome.error
    assert not missing.exists()


def test_pull_rebase_conflict_is_aborted_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    remote, _seed, sidecar = setup_repo(tmp_path)
    sync_target = target(tmp_path, remote, sidecar)
    git(sidecar, "config", "user.name", "Local")
    git(sidecar, "config", "user.email", "local@example.test")
    (sidecar / "conflict.txt").write_text("local\n")
    git(sidecar, "add", "conflict.txt")
    git(sidecar, "commit", "-m", "local ahead")

    intruder = tmp_path / "conflict-intruder"
    git(tmp_path, "clone", str(remote), str(intruder))
    git(intruder, "config", "user.name", "Remote")
    git(intruder, "config", "user.email", "remote@example.test")
    (intruder / "conflict.txt").write_text("remote\n")
    git(intruder, "add", "conflict.txt")
    git(intruder, "commit", "-m", "remote ahead")
    git(intruder, "push")
    outcome = git_sync._sync_project(sync_target, "athena", git_runner=run_git)

    assert outcome.error is not None
    assert "pull --rebase failed" in outcome.error
    assert git(sidecar, "log", "-1", "--format=%s").stdout.strip() == "local ahead"
    assert (sidecar / "conflict.txt").read_text() == "local\n"
    assert not (sidecar / ".git" / "rebase-merge").exists()
    assert not (sidecar / ".git" / "rebase-apply").exists()


def test_network_git_environment_is_noninteractive() -> None:
    original = {"PATH": "/bin", "GIT_TERMINAL_PROMPT": "1"}

    env = _noninteractive_git_env(original)

    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]
    assert original["GIT_TERMINAL_PROMPT"] == "1"


def test_network_git_retries_transient_classifier_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    sleeps: list[float] = []

    def fake_run_sdd_git(
        args: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                ["git", *args],
                128,
                stdout="",
                stderr="fatal: unable to access remote: HTTP 502",
            )
        return subprocess.CompletedProcess(["git", *args], 0, stdout="ok", stderr="")

    monkeypatch.setattr("sase.sdd._git_network.run_sdd_git", fake_run_sdd_git)
    monkeypatch.setattr("sase.sdd._git_network.time.sleep", sleeps.append)
    monkeypatch.setattr(
        "sase.sdd._git_network.classify_failure_retryability",
        lambda *_args, **_kwargs: RetryabilityVerdictWire(
            schema_version=RETRYABILITY_WIRE_SCHEMA_VERSION,
            verdict=RETRYABILITY_VERDICT_TRANSIENT,
            reason="test transient",
            retryable=True,
            retry_after_seconds=None,
        ),
    )

    result = run_git(tmp_path, ["fetch", "origin"], network=True)

    assert result.returncode == 0
    assert result.stdout == "ok"
    assert calls == [["fetch", "origin"], ["fetch", "origin"]]
    assert sleeps == [0.25]


def test_network_git_credential_retry_does_not_consume_transient_attempts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    denial = "git@github.com: Permission denied (publickey)."

    def fake_run_once(
        args: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if len(calls) == 1:
            return subprocess.CompletedProcess(args, 128, "", denial)
        return subprocess.CompletedProcess(args, 0, "ok", "")

    monkeypatch.setattr(
        "sase.sdd._git_network.classify_failure_retryability",
        lambda *_args, **_kwargs: RetryabilityVerdictWire(
            schema_version=RETRYABILITY_WIRE_SCHEMA_VERSION,
            verdict=RETRYABILITY_VERDICT_CREDENTIAL_UNCONFIRMED,
            reason="authentication: ssh publickey denied",
            retryable=False,
            retry_after_seconds=None,
        ),
    )
    monkeypatch.setattr("sase.git_credential_retry._EXHAUSTED_HOSTS", {})

    result = run_sdd_network_git_with_retries(
        fake_run_once,
        ["fetch", "origin"],
        cwd=tmp_path,
        op="test",
        check=False,
        capture_output=True,
        env={"GIT_SSH_COMMAND": "ssh shim"},
        max_attempts=1,
        credential_budget=CredentialRetryBudget("test", (0.0,)),
    )

    assert result.returncode == 0
    assert calls == [["fetch", "origin"], ["fetch", "origin"]]


def test_network_git_persistent_credential_denial_returns_original_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    denial = "git@github.com: Permission denied (publickey)."

    def fake_run_once(
        args: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(args, 128, "", denial)

    monkeypatch.setattr(
        "sase.sdd._git_network.classify_failure_retryability",
        lambda *_args, **_kwargs: RetryabilityVerdictWire(
            schema_version=RETRYABILITY_WIRE_SCHEMA_VERSION,
            verdict=RETRYABILITY_VERDICT_CREDENTIAL_UNCONFIRMED,
            reason="authentication: ssh publickey denied",
            retryable=False,
            retry_after_seconds=None,
        ),
    )
    monkeypatch.setattr("sase.git_credential_retry._EXHAUSTED_HOSTS", {})

    result = run_sdd_network_git_with_retries(
        fake_run_once,
        ["push", "origin"],
        cwd=tmp_path,
        op="test",
        check=False,
        capture_output=True,
        env={"GIT_SSH_COMMAND": "ssh shim"},
        max_attempts=1,
        credential_budget=CredentialRetryBudget("test", (0.0,)),
    )

    assert calls == 2
    assert result.returncode == 128
    assert result.stderr == denial


def test_run_git_retries_transient_local_index_lock_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_GIT_LOCK_RETRY_DELAYS", "0")
    calls: list[list[str]] = []

    def fake_run_sdd_git(
        args: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                ["git", *args],
                128,
                stdout="",
                stderr=(
                    f"error: unable to create '{tmp_path}/.git/index.lock': "
                    "File exists."
                ),
            )
        return subprocess.CompletedProcess(["git", *args], 0, stdout="ok", stderr="")

    monkeypatch.setattr("sase.agents_sync.git.run_sdd_git", fake_run_sdd_git)

    result = run_git(tmp_path, ["status"])

    assert result.returncode == 0
    assert result.stdout == "ok"
    assert calls == [["status"], ["status"]]


def test_run_git_does_not_retry_network_index_lock_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_GIT_LOCK_RETRY_DELAYS", "0")
    calls: list[list[str]] = []

    def fake_run_sdd_network_git(
        args: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(
            ["git", *args],
            128,
            stdout="",
            stderr=(
                f"error: unable to create '{tmp_path}/.git/index.lock': File exists."
            ),
        )

    monkeypatch.setattr(
        "sase.agents_sync.git.run_sdd_network_git", fake_run_sdd_network_git
    )

    result = run_git(tmp_path, ["push"], network=True)

    assert result.returncode == 128
    assert calls == [["push"]]
