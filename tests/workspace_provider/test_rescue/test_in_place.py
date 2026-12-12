"""In-place preparation announces a rescue only when commits really left.

An in-place checkout or reset moves HEAD, the checked-out branch, and the
target branch. Everything else in a pooled workspace (stashes, tags, recovery
refs, other branches) is still there for the next preparation, so bundling it
each time only produced repeat notifications.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sase.axe.runner_workspace import WorkspacePreparationError, prepare_workspace
from sase.vcs_provider import VCS_DEFAULT_REVISION
from sase.workspace_provider import _lease_git, _rescue_in_place
from sase.workspace_provider._lease_git import prepare_from_primary_remote
from sase.workspace_provider._lease_model import OperationalLeaseError
from sase.workspace_provider.rescue import (
    preserve_before_in_place_move,
    settle_in_place_move,
)
from tests.workspace_provider.test_rescue._helpers import (
    bundle_lists_sha,
    clone_and_fetch,
    commit_file,
    git,
    holds_object,
    redirect_state,
    rescue_entries,
    rescue_tmp_refs,
    seed_remote_clone,
)

_WORKSPACE_NUM = 7
_Notes = list[tuple[object, ...]]


def _lease(checkout: Path) -> None:
    prepare_from_primary_remote(
        checkout, workspace_num=_WORKSPACE_NUM, credential_budget=None, env={}
    )


def _launch(checkout: Path, *, self_heal: bool = False) -> None:
    prepare_workspace(
        str(checkout),
        "in-place",
        VCS_DEFAULT_REVISION,
        workspace_num=_WORKSPACE_NUM,
        self_heal=self_heal,
    )


def _head(repo: Path, ref: str = "HEAD") -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


def _unrelated_local_state(checkout: Path) -> str:
    """Every local ref except the prepared branch, plus the whole stash list."""
    refs = git(
        checkout,
        "for-each-ref",
        "--format=%(refname) %(objectname)",
        "refs/heads/side",
        "refs/tags",
        "refs/sase",
        "refs/stash",
    ).stdout
    return refs + git(checkout, "stash", "list", "--format=%H").stdout


def _seed_unrelated_local_refs(checkout: Path) -> str:
    """Leave an unpublished side branch, tag, recovery ref, and two stashes."""
    git(checkout, "checkout", "-q", "-b", "side")
    commit_file(checkout, "side.txt", "side\n", "side branch work")
    git(checkout, "checkout", "-q", "--detach", "origin/main")
    git(checkout, "tag", "only-copy", commit_file(checkout, "t.txt", "t\n", "tagged"))
    git(checkout, "checkout", "-q", "--detach", "origin/main")
    pinned = commit_file(checkout, "r.txt", "r\n", "recovered")
    git(checkout, "update-ref", "refs/sase/recovery/20261206T000000Z-main", pinned)
    git(checkout, "checkout", "-q", "main")
    for index in range(2):
        (checkout / "base.txt").write_text(f"stashed {index}\n", encoding="utf-8")
        git(checkout, "stash", "push", "-m", f"pooled {index}")
    state = _unrelated_local_state(checkout)
    assert len(state.splitlines()) == 6
    return state


def _assert_announced_once(
    home: Path, notified: _Notes, sha: str, remote: Path, fresh: Path
) -> Path:
    """Assert one entry and one notification, and that *sha* is recoverable."""
    entries = rescue_entries(home)
    assert len(entries) == 1
    assert len(notified) == 1
    sender, _cl_name, _success, notes, kwargs = notified[0]
    assert sender == "workspace-rescue"
    assert isinstance(notes, list) and isinstance(kwargs, dict)
    assert any(str(entries[0]) in note for note in notes)
    assert kwargs["extra_files"] == [str(entries[0] / "manifest.json")]
    bundle = entries[0] / "local-commits.bundle"
    assert bundle_lists_sha(bundle, sha)
    assert holds_object(clone_and_fetch(bundle, remote, fresh), sha)
    return entries[0]


def test_repeated_leases_ignore_refs_the_checkout_cannot_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, _remote = seed_remote_clone(tmp_path)
    before = _seed_unrelated_local_refs(checkout)

    for _ in range(2):
        _lease(checkout)

    assert rescue_entries(home) == []
    assert notified == []
    assert _unrelated_local_state(checkout) == before


@pytest.mark.parametrize("self_heal", [False, True])
def test_repeated_launches_ignore_refs_the_checkout_cannot_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, self_heal: bool
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, _remote = seed_remote_clone(tmp_path)
    before = _seed_unrelated_local_refs(checkout)

    for _ in range(2):
        _launch(checkout, self_heal=self_heal)

    assert rescue_entries(home) == []
    assert notified == []
    assert _unrelated_local_state(checkout) == before


@pytest.mark.parametrize("self_heal", [False, True])
def test_unpublished_target_branch_that_stays_put_is_not_announced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, self_heal: bool
) -> None:
    """Checking out the current branch and a no-op rebase lose nothing."""
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, _remote = seed_remote_clone(tmp_path)
    commit_file(checkout, "one.txt", "one\n", "unpublished one")
    local_sha = commit_file(checkout, "two.txt", "two\n", "unpublished two")

    _launch(checkout, self_heal=self_heal)

    assert _head(checkout) == local_sha
    assert rescue_entries(home) == []
    assert notified == []
    assert rescue_tmp_refs(checkout) == ""


def test_leaving_an_unpublished_branch_behind_is_not_announced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, _remote = seed_remote_clone(tmp_path)
    git(checkout, "checkout", "-q", "-b", "topic")
    local_sha = commit_file(checkout, "topic.txt", "topic\n", "topic work")

    _launch(checkout)

    assert _head(checkout) == _head(checkout, "origin/main")
    assert _head(checkout, "topic") == local_sha
    assert rescue_entries(home) == []
    assert notified == []


def test_lease_reset_that_drops_commits_is_announced_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, remote = seed_remote_clone(tmp_path)
    _seed_unrelated_local_refs(checkout)
    local_sha = commit_file(checkout, "local.txt", "local\n", "local-only commit")

    _lease(checkout)

    assert _head(checkout) == _head(checkout, "origin/main")
    entry = _assert_announced_once(
        home, notified, local_sha, remote, tmp_path / "fresh"
    )
    heads = git(checkout, "bundle", "list-heads", str(entry / "local-commits.bundle"))
    assert heads.stdout.split() == [local_sha, "refs/heads/main"]

    _lease(checkout)

    assert rescue_entries(home) == [entry]
    assert len(notified) == 1


def test_launch_that_abandons_a_detached_head_is_announced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, remote = seed_remote_clone(tmp_path)
    git(checkout, "checkout", "-q", "--detach", "origin/main")
    orphan_sha = commit_file(checkout, "orphan.txt", "orphan\n", "orphan commit")

    _launch(checkout)

    assert git(checkout, "symbolic-ref", "--short", "HEAD").stdout.strip() == "main"
    entry = _assert_announced_once(
        home, notified, orphan_sha, remote, tmp_path / "fresh"
    )
    manifest = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["head"] == orphan_sha
    assert rescue_tmp_refs(checkout) == ""


def test_self_heal_conflict_rescue_is_not_announced_again_by_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sync rung pins a recovery ref, so settlement finds the commits held."""
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, _remote = seed_remote_clone(tmp_path)
    commit_file(tmp_path / "seed", "base.txt", "upstream\n", "upstream change")
    git(tmp_path / "seed", "push", "origin", "main")
    local_sha = commit_file(checkout, "base.txt", "local\n", "conflicting change")

    _launch(checkout, self_heal=True)

    assert _head(checkout) == _head(checkout, "origin/main")
    reasons = [
        json.loads((entry / "manifest.json").read_text(encoding="utf-8"))["reason"]
        for entry in rescue_entries(home)
    ]
    assert any("conflicted" in reason for reason in reasons)
    assert not any("workspace preparation" in reason for reason in reasons)
    assert len(notified) == len(reasons)
    assert holds_object(checkout, local_sha)


@pytest.mark.parametrize("drops_commits", [True, False])
def test_failed_lease_checkout_is_settled_and_keeps_its_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drops_commits: bool
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, remote = seed_remote_clone(tmp_path)
    local_sha = commit_file(checkout, "local.txt", "local\n", "local-only commit")
    real_mutation = _lease_git._run_git_mutation

    def failing_mutation(
        args: list[str], cwd: Path
    ) -> subprocess.CompletedProcess[str]:
        if drops_commits:
            assert real_mutation(args, cwd).returncode == 0
        return subprocess.CompletedProcess(args, 1, "", "injected checkout failure")

    monkeypatch.setattr(_lease_git, "_run_git_mutation", failing_mutation)

    with pytest.raises(OperationalLeaseError, match="injected checkout failure"):
        _lease(checkout)

    if drops_commits:
        _assert_announced_once(home, notified, local_sha, remote, tmp_path / "fresh")
    else:
        assert _head(checkout) == local_sha
        assert rescue_entries(home) == []
        assert notified == []


class _FailingProvider:
    """A provider whose checkout fails, optionally after moving the branch."""

    def __init__(self, *, drops_commits: bool, raises: bool) -> None:
        self._drops_commits = drops_commits
        self._raises = raises

    def get_default_parent_revision(self, cwd: str) -> str:
        return "origin/main"

    def checkout(self, revision: str, cwd: str) -> tuple[bool, str | None]:
        if self._drops_commits:
            git(Path(cwd), "reset", "--hard", revision)
        if self._raises:
            raise OSError("injected checkout failure")
        return False, "injected checkout failure"


@pytest.mark.parametrize("raises", [False, True])
@pytest.mark.parametrize("drops_commits", [True, False])
def test_failed_launch_checkout_is_settled_and_keeps_its_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drops_commits: bool, raises: bool
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, remote = seed_remote_clone(tmp_path)
    local_sha = commit_file(checkout, "local.txt", "local\n", "local-only commit")
    monkeypatch.setattr(
        "sase.axe.runner_workspace_prepare.get_vcs_provider",
        lambda _cwd: _FailingProvider(drops_commits=drops_commits, raises=raises),
    )

    expected = OSError if raises else WorkspacePreparationError
    with pytest.raises(expected, match="injected checkout failure"):
        _launch(checkout)

    if drops_commits:
        _assert_announced_once(home, notified, local_sha, remote, tmp_path / "fresh")
    else:
        assert _head(checkout) == local_sha
        assert rescue_entries(home) == []
        assert notified == []


@pytest.mark.parametrize("raises", [False, True])
def test_unprovable_settlement_keeps_and_announces_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raises: bool
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, remote = seed_remote_clone(tmp_path)
    local_sha = commit_file(checkout, "local.txt", "local\n", "local-only commit")

    def failing_probe(_repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if raises:
            raise RuntimeError("injected probe failure")
        return subprocess.CompletedProcess(["git", *args], 128, "", "injected")

    monkeypatch.setattr(_rescue_in_place, "run_git", failing_probe)

    _launch(checkout)

    assert _head(checkout) == local_sha
    _assert_announced_once(home, notified, local_sha, remote, tmp_path / "fresh")


def _preserve(checkout: Path, target: str = "main") -> Any:
    return preserve_before_in_place_move(
        checkout,
        workspace_dir=checkout,
        workspace_num=_WORKSPACE_NUM,
        label="checkout",
        reason="in-place unit test",
        target_branch=target,
    )


def test_settlement_ignores_leftover_rescue_tmp_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A temp ref is about to be deleted, so it cannot prove commits survived."""
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, remote = seed_remote_clone(tmp_path)
    local_sha = commit_file(checkout, "local.txt", "local\n", "local-only commit")

    preserved = _preserve(checkout)
    assert preserved is not None
    assert notified == []
    git(checkout, "update-ref", "refs/sase/rescue-tmp/leftover", local_sha)
    git(checkout, "reset", "--hard", "origin/main")
    settle_in_place_move(preserved)

    _assert_announced_once(home, notified, local_sha, remote, tmp_path / "fresh")


def test_settlement_deletes_only_its_own_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, _remote = seed_remote_clone(tmp_path)
    commit_file(checkout, "local.txt", "local\n", "local-only commit")

    first = _preserve(checkout)
    second = _preserve(checkout)
    assert len(rescue_entries(home)) == 2
    settle_in_place_move(second)

    assert rescue_entries(home) == [first.record.rescue_dir]
    assert notified == []


def test_in_place_scope_covers_current_and_target_branches_by_full_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same-named tags must not hide a branch from the protected set."""
    redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, _remote = seed_remote_clone(tmp_path)
    target_sha = commit_file(checkout, "target.txt", "target\n", "target work")
    git(checkout, "checkout", "-q", "-b", "topic", "origin/main")
    topic_sha = commit_file(checkout, "topic.txt", "topic\n", "topic work")
    git(checkout, "tag", "topic", "origin/main")
    git(checkout, "tag", "main", "origin/main")

    preserved = _preserve(checkout)

    assert preserved is not None
    bundle = preserved.record.bundle_path
    heads = git(checkout, "bundle", "list-heads", str(bundle)).stdout.splitlines()
    assert sorted(heads) == sorted(
        [f"{target_sha} refs/heads/main", f"{topic_sha} refs/heads/topic"]
    )


def test_missing_target_branch_needs_no_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _notified = redirect_state(tmp_path, monkeypatch)
    _workspace, checkout, _remote = seed_remote_clone(tmp_path)

    preserved = _preserve(checkout, target="not-created-yet")
    settle_in_place_move(preserved)

    assert preserved is None
    assert rescue_entries(home) == []
