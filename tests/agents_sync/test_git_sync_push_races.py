"""Tests for recovering an agents sync from rejected, racing pushes."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from sase.agents_sync import git_sync
from sase.agents_sync.git import run_git
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import (
    content_digest,
    owner_manifest_path,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import (
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    V2RunRecord,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity

from tests.agents_sync.git_sync_fixtures import (
    git,
    patch_payload_pass,
    setup_repo,
    target,
)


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
