"""Publishing a recovery-record move with real clones and the real core."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sase.bead.recovery_rekey import _RecoveryRekeyError
from sase.core.recovery_facade import inspect_recovery_store
from tests.test_bead._recovery_rekey_helpers import (
    CLOSED_EPIC,
    CUTOFF,
    NEW,
    OLD,
    REARMED_EPIC,
    RenamedStore,
    add_claim,
    clone,
    commit_all,
    commit_records,
    git,
    preview_of,
    publish,
    renamed_store,
)


@pytest.fixture
def store(tmp_path: Path) -> RenamedStore:
    return renamed_store(tmp_path)


def _assert_published_move(store: RenamedStore, tmp_path: Path) -> None:
    """The remote holds both claims under the new key and nothing else."""
    checkout = clone(store.remote, tmp_path / "verify")
    inspected = inspect_recovery_store(str(checkout), NEW)
    activation = inspected.activation.activation
    assert activation is not None
    assert (activation.armed_at, activation.generation) == (CUTOFF, 3)
    assert {item.epic_id for item in inspected.claims} == {CLOSED_EPIC, REARMED_EPIC}
    assert all(item.state == "present" for item in inspected.claims)
    assert len(store.published_paths()) == 3


def _assert_nothing_published(store: RenamedStore, tip: str, clone_dir: Path) -> None:
    assert store.tip == tip
    assert git(clone_dir, "rev-parse", "HEAD") == tip
    assert git(clone_dir, "status", "--porcelain", "--untracked-files=all") == ""


def test_publish_moves_every_record_in_one_commit(
    store: RenamedStore, tmp_path: Path
) -> None:
    base = store.tip
    preview = preview_of(store.primary)
    assert len(preview.claims) == 2

    result = publish(store, store.lease, preview)

    assert result.by_peer is False
    assert result.commit == store.tip
    assert git(store.remote, "rev-list", f"{base}..main") == result.commit
    changes = git(
        store.remote, "diff", "--no-renames", "--name-status", base, "main"
    ).splitlines()
    assert sorted(line[0] for line in changes) == ["A", "A", "D", "D", "M"]
    _assert_published_move(store, tmp_path)
    moved = inspect_recovery_store(str(store.lease), NEW)
    by_epic = {item.epic_id: item.claim for item in moved.claims}
    for claim in preview.claims:
        assert by_epic[claim.epic_id] == replace(claim, project_id=NEW)


@pytest.mark.parametrize("same_commit", [False, True])
def test_simultaneous_repairs_converge_on_one_commit(
    store: RenamedStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    same_commit: bool,
) -> None:
    # Two repairs in the same second can create the very same commit. Fix the
    # clock and let only the message decide, so neither case depends on timing.
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, "2026-12-26T12:00:00Z")
    preview = preview_of(store.primary)
    peer = clone(store.remote, tmp_path / "peer")
    peer_commits: list[str] = []

    def commit_as_peer(beads_dir: Path, message: str) -> bool:
        return commit_records(beads_dir, message if same_commit else "peer's move")

    def commit_after_peer(beads_dir: Path, message: str) -> bool:
        committed = commit_records(beads_dir, message)
        peer_commits.append(publish(store, peer, preview, commit_as_peer).commit)
        return committed

    # The store lock is per clone, so the peer publishes inside our window.
    result = publish(store, store.lease, preview, commit=commit_after_peer)

    assert result.commit == peer_commits[0] == store.tip
    assert result.by_peer is not same_commit
    _assert_published_move(store, tmp_path)
    again = publish(store, store.lease, preview)
    assert (again.commit, again.by_peer) == (result.commit, True)


def test_competing_old_key_claim_never_mixes_with_the_move(
    store: RenamedStore, tmp_path: Path
) -> None:
    preview = preview_of(store.primary)
    base = git(store.lease, "rev-parse", "HEAD")
    rival = clone(store.remote, tmp_path / "rival")

    def commit_after_rival(beads_dir: Path, message: str) -> bool:
        committed = commit_records(beads_dir, message)
        add_claim(rival, OLD, "demo-3", "demo-3.1:evt-9", "epic-recovery")
        commit_all(rival, "rival claim")
        git(rival, "push", "-q")
        return committed

    with pytest.raises(_RecoveryRekeyError, match="changed during the repair"):
        publish(store, store.lease, preview, commit=commit_after_rival)

    # Only the rival's old-key records are published, and our commit is gone.
    assert store.tip == git(rival, "rev-parse", "HEAD")
    assert git(store.lease, "rev-parse", "HEAD") == base
    checkout = clone(store.remote, tmp_path / "verify")
    inspected = inspect_recovery_store(str(checkout), OLD)
    assert inspected.activation.recovery_enabled
    assert [item.state for item in inspected.claims] == ["present"] * 3

    with pytest.raises(_RecoveryRekeyError, match="changed after the preview"):
        publish(store, store.lease, preview)
    publish(store, store.lease, preview_of(rival))
    assert len(store.published_paths()) == 4


def test_peer_activation_without_every_claim_is_not_success(
    store: RenamedStore, tmp_path: Path
) -> None:
    preview = preview_of(store.primary)
    publish(store, store.lease, preview)
    peer = clone(store.remote, tmp_path / "peer")
    next((peer / "recovery" / "claims").iterdir()).unlink()
    commit_all(peer, "lose a claim")
    git(peer, "push", "-q")

    with pytest.raises(_RecoveryRekeyError):
        publish(store, store.primary, preview)


def test_dirty_or_ahead_lease_is_refused(store: RenamedStore) -> None:
    preview = preview_of(store.primary)
    tip = store.tip
    stray = store.lease / "stray.txt"
    stray.write_text("someone's work\n", encoding="utf-8")
    with pytest.raises(_RecoveryRekeyError, match="uncommitted changes"):
        publish(store, store.lease, preview)
    assert stray.read_text(encoding="utf-8") == "someone's work\n"

    commit_all(store.lease, "unpublished work")
    ahead = git(store.lease, "rev-parse", "HEAD")
    with pytest.raises(_RecoveryRekeyError, match="not published"):
        publish(store, store.lease, preview)
    assert git(store.lease, "rev-parse", "HEAD") == ahead
    assert store.tip == tip


def test_changed_claim_with_the_same_count_is_refused(
    store: RenamedStore, tmp_path: Path
) -> None:
    preview = preview_of(store.primary)
    changed = (replace(preview.claims[0], owner_machine="apollo"), preview.claims[1])
    with pytest.raises(_RecoveryRekeyError, match="changed after the preview"):
        publish(store, store.lease, replace(preview, claims=changed))
    _assert_nothing_published(
        store, git(store.primary, "rev-parse", "HEAD"), store.lease
    )


def test_commit_with_unrelated_changes_is_dropped(store: RenamedStore) -> None:
    preview = preview_of(store.primary)
    tip = store.tip

    def commit_more(beads_dir: Path, _message: str) -> bool:
        (beads_dir / "config.json").write_text("{}\n", encoding="utf-8")
        commit_all(beads_dir, "move and migrate")
        return True

    with pytest.raises(_RecoveryRekeyError, match="unrelated files: config.json"):
        publish(store, store.lease, preview, commit=commit_more)
    _assert_nothing_published(store, tip, store.lease)


def test_failed_commit_restores_the_records(store: RenamedStore) -> None:
    preview = preview_of(store.primary)
    tip = store.tip

    def refuse(_beads_dir: Path, _message: str) -> bool:
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        publish(store, store.lease, preview, commit=refuse)
    _assert_nothing_published(store, tip, store.lease)
    assert preview_of(store.lease) == preview


def test_unreachable_remote_after_the_commit_leaves_no_local_commit(
    store: RenamedStore,
) -> None:
    preview = preview_of(store.primary)
    base = git(store.lease, "rev-parse", "HEAD")
    hidden = store.remote.with_name("hidden.git")

    def commit_then_disconnect(beads_dir: Path, message: str) -> bool:
        committed = commit_records(beads_dir, message)
        store.remote.rename(hidden)
        return committed

    with pytest.raises(_RecoveryRekeyError, match="could not confirm the push"):
        publish(store, store.lease, preview, commit=commit_then_disconnect)
    assert git(store.lease, "rev-parse", "HEAD") == base
    hidden.rename(store.remote)
    assert publish(store, store.lease, preview).by_peer is False


def test_clone_of_another_repository_is_refused(
    store: RenamedStore, tmp_path: Path
) -> None:
    preview = preview_of(store.primary)
    git(store.lease, "remote", "set-url", "--push", "origin", str(tmp_path / "x.git"))
    with pytest.raises(_RecoveryRekeyError, match="configured beads repository"):
        publish(store, store.lease, preview)
