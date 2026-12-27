"""A saved workspace must be provable offline, even after a process restart."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sase.workspace_provider import snapshot_readback
from sase.workspace_provider.repo_snapshot import RepoSnapshot
from sase.workspace_provider.snapshot import restore_git_snapshot
from sase.workspace_provider.snapshot_readback import verify_workspace_snapshots
from tests.workspace_provider.test_rescue._helpers import (
    commit_file,
    git,
    init_repo,
    redirect_state,
    seed_remote_clone,
)
from tests.workspace_provider.test_rescue._snapshot_helpers import (
    assert_source_unchanged,
    ls_stage,
    source_probe,
    worktree_map,
)


def _record(root: Path, artifacts: Path, **meta: object) -> dict[str, Any]:
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text(json.dumps(meta))
    return {
        "workspace_dir": str(root),
        "workspace_num": 7,
        "artifacts_dir": str(artifacts),
    }


@pytest.fixture
def dirty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    redirect_state(tmp_path, monkeypatch)
    root = tmp_path / "workspace"
    init_repo(root)
    commit_file(root, "file", "original", "base")
    (root / "file").write_bytes(b"staged\x00")
    git(root, "add", "file")
    (root / "file").write_bytes(b"working\x00")
    (root / "new").write_bytes(b"untracked\x00")
    return _record(root, tmp_path / "turn")


def _save(record: dict[str, Any]) -> Path:
    result = verify_workspace_snapshots(record)
    assert result.work_saved, result.reason
    (saved,) = result.snapshots
    assert saved.manifest
    record["snapshots"] = [json.loads(json.dumps(saved.as_record()))]
    assert RepoSnapshot.from_record(record["snapshots"][0]) == saved
    return Path(saved.manifest)


def test_clean_primary_and_all_siblings_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, sent = redirect_state(tmp_path, monkeypatch)
    root = tmp_path / "workspace"
    linked = root / "sase/repos/linked/library"
    sidecar = root / "sase/repos/plans"
    nested = linked / "sase/repos/external/gh/owner/repo"
    outside = tmp_path / "opened"
    prior = tmp_path / "prior"
    init_repo(root)
    siblings = {linked, sidecar, nested, outside, prior}
    for repo in siblings:
        init_repo(repo)
        (repo / "unsaved").write_text(repo.name)
    alias = tmp_path / "alias"
    alias.symlink_to(linked, target_is_directory=True)
    record = _record(
        root,
        tmp_path / "turn",
        linked_repos=[
            {"workspace_dir": str(alias), "auto_clone": False},
            {"workspace_dir": str(tmp_path / "on-demand"), "auto_clone": False},
        ],
        sidecar_repos=[str(sidecar)],
    )
    launch = tmp_path / "launch"
    _record(root, launch)
    (launch / "opened_siblings.json").write_text(
        json.dumps({"siblings": [{"name": "opened", "workspace_dir": str(outside)}]})
    )
    record["snapshots"] = [{"repo": str(prior), "reference": "legacy"}]
    before = source_probe(root)
    record["interrupted_turn"] = {
        "turn_dir": record["artifacts_dir"],
        "artifacts_dir": str(launch),
    }
    result = verify_workspace_snapshots(record)
    assert result.work_saved, result.reason
    assert result.clean_repos == (str(root.resolve()),)
    assert len(result.snapshots) == len(siblings)
    assert {Path(s.repo) for s in result.snapshots} == {p.resolve() for p in siblings}
    assert all(s.manifest and Path(s.manifest).is_file() for s in result.snapshots)
    assert_source_unchanged(root, before)
    assert not sent


def test_mixed_checkout_read_back_without_a_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_state(tmp_path, monkeypatch)
    root, repo, remote = seed_remote_clone(tmp_path)
    init_repo(root)
    commit_file(repo, "remove", "gone", "local head")
    (repo / "base.txt").write_bytes(b"staged\x00")
    git(repo, "add", "--", "base.txt")
    (repo / "base.txt").write_bytes(b"working\x00")
    (repo / "remove").unlink()
    (repo / "untracked").write_bytes(b"\xff")
    (repo / "link").symlink_to("base.txt")
    before = source_probe(repo)
    record = _record(root, tmp_path / "turn")
    remote.rename(tmp_path / "offline")
    run = subprocess.run

    def offline(args: list[str], **kwargs: Any) -> Any:
        if args[0] == "git":
            assert "fetch" not in args
            assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == ""
        return run(args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", offline)
        manifest = _save(record)
        assert _save(record) == manifest
    assert_source_unchanged(repo, before)
    (tmp_path / "offline").rename(remote)
    dest = tmp_path / "restore"
    restore_git_snapshot(manifest, dest)
    assert worktree_map(dest) == worktree_map(repo)
    assert ls_stage(dest) == ls_stage(repo)


def test_stale_and_legacy_records_need_new_proof(dirty: dict[str, Any]) -> None:
    first = _save(dirty)
    (Path(dirty["workspace_dir"]) / "new").write_bytes(b"changed")
    second = _save(dirty)
    assert first != second
    del dirty["snapshots"][0]["manifest"]
    assert _save(dirty) != second
    assert first.is_file() and second.is_file()


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("manifest", "manifest"),
        ("missing", "manifest"),
        ("index-stage", "index-stage"),
        ("pack", "pack"),
        ("no-pack", "pack"),
        ("snapshot_id", "snapshot_id"),
        ("repo_root", "repo_root"),
        ("workspace_num", "workspace_num"),
        ("source_fingerprint", "source_fingerprint"),
        ("index_tree", "index_tree"),
        ("worktree_tree", "worktree_tree"),
    ],
)
def test_matching_token_cannot_cover_broken_payloads(
    dirty: dict[str, Any], damage: str, reason: str
) -> None:
    manifest = _save(dirty)
    pack = manifest.with_name("snapshot.pack")
    if damage == "manifest":
        manifest.write_text("{")
    elif damage == "missing":
        manifest.unlink()
    elif damage == "index-stage":
        manifest.with_name("index-stage").write_bytes(b"")
    elif damage == "pack":
        pack.write_bytes(b"bad pack")
    elif damage == "no-pack":
        pack.unlink()
    else:
        data = json.loads(manifest.read_text())
        data[damage] = "incorrect"
        manifest.write_text(json.dumps(data))
    result = verify_workspace_snapshots(dirty)
    assert not result.work_saved
    assert result.reason and reason in result.reason
    assert not result.snapshots


def test_valid_pack_missing_required_objects_is_not_filled_from_source(
    dirty: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(dirty["workspace_dir"])
    manifest = _save(dirty)
    # An intact, readable pack, but without the staged blob, trees or HEAD.
    packed = subprocess.run(
        ["git", "pack-objects", "--stdout"],
        cwd=root,
        input=b"",
        capture_output=True,
        check=True,
    )
    manifest.with_name("snapshot.pack").write_bytes(packed.stdout)
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", str(root / ".git/objects"))
    result = verify_workspace_snapshots(dirty)
    assert not result.work_saved
    assert result.reason and "missing" in result.reason


def test_preserve_successful_evidence_across_failed_retry(
    dirty: dict[str, Any], tmp_path: Path
) -> None:
    sibling = tmp_path / "opened"
    dirty["repo_diffs"] = [{"repo": str(sibling)}]
    failed = verify_workspace_snapshots(dirty)
    assert not failed.work_saved
    assert failed.reason and str(sibling) in failed.reason
    (saved,) = failed.snapshots
    init_repo(sibling)
    dirty["save_result"] = json.loads(json.dumps(failed.as_save_result()))
    assert dirty["save_result"]["state"] == "failed"
    assert dirty["save_result"]["reason"] == failed.reason
    assert str(_save(dirty)) == saved.manifest
    verified = verify_workspace_snapshots(dirty).as_save_result()
    assert verified == {
        "state": "verified",
        "reason": None,
        "snapshots": [saved.as_record()],
    }
    dirty["save_result"] = verified
    del dirty["snapshots"]
    assert saved.manifest
    Path(saved.manifest).unlink()
    assert not verify_workspace_snapshots(dirty).work_saved


@pytest.mark.parametrize(
    "bad", ["meta", "marker", "missing_git", "broken_git", "read_error"]
)
def test_incomplete_inventory_never_counts_as_clean(
    dirty: dict[str, Any], bad: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(dirty["workspace_dir"])
    artifacts = Path(dirty["artifacts_dir"])
    if bad == "meta":
        (artifacts / "agent_meta.json").write_text("[]")
    elif bad == "marker":
        (artifacts / "opened_linked_workspaces.json").write_text("broken")
    elif bad == "read_error":

        def fail(*args: object) -> None:
            raise PermissionError("unreadable checkout")

        monkeypatch.setattr(snapshot_readback, "read_snapshot_source", fail)
    else:
        repo = root / "sase/repos/linked/broken"
        repo.mkdir(parents=True)
        if bad == "broken_git":
            (repo / ".git").write_text("gitdir: /missing")
        (artifacts / "agent_meta.json").write_text(
            json.dumps({"linked_repos": [str(repo)]})
        )
    result = verify_workspace_snapshots(dirty)
    assert not result.work_saved
    assert result.reason
    assert not result.clean_repos


@pytest.mark.parametrize("change", ["source", "inventory", "payload", "late_damage"])
def test_changes_during_verification_fail_the_whole_save(
    dirty: dict[str, Any], change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(dirty["workspace_dir"])
    original = snapshot_readback.verify_pack

    def race(pack: Path, *, required_shas: set[str]) -> None:
        if change == "payload":
            pack.write_bytes(b"broken after publication")
        original(pack, required_shas=required_shas)
        if change == "source":
            (root / "new").write_bytes(b"late edit")
        elif change == "inventory":
            init_repo(root / "sase/repos/linked/late")
        elif change == "late_damage":
            pack.write_bytes(b"damaged during verification")

    monkeypatch.setattr(snapshot_readback, "verify_pack", race)
    result = verify_workspace_snapshots(dirty)
    assert not result.work_saved
    assert (
        result.reason
        and ("pack" if change == "payload" else "changed") in result.reason
    )
    if change == "source":
        assert (root / "new").read_bytes() == b"late edit"
    if change != "inventory":
        assert not result.snapshots


def test_conflict_preserves_separate_stage_zero_and_operation_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_state(tmp_path, monkeypatch)
    root = tmp_path / "workspace"
    init_repo(root)
    commit_file(root, "conflict", "base", "base")
    git(root, "checkout", "-b", "side")
    commit_file(root, "conflict", "theirs", "theirs")
    git(root, "checkout", "main")
    commit_file(root, "conflict", "ours", "ours")
    with pytest.raises(subprocess.CalledProcessError):
        git(root, "merge", "side")
    (root / "extra").write_text("staged")
    git(root, "add", "extra")
    (root / "extra").write_text("unstaged")
    record = _record(root, tmp_path / "turn")
    manifest = _save(record)
    dest = tmp_path / "restored"
    restore_git_snapshot(manifest, dest)
    assert ls_stage(dest) == ls_stage(root)
    assert git(dest, "show", ":extra").stdout == "staged"
    assert (dest / "extra").read_text() == "unstaged"
    shutil.rmtree(manifest.parent / "operation")
    assert not verify_workspace_snapshots(record).work_saved
