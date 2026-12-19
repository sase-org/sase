"""Research layout and relationship retention replay recovery tests."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from sase.agents_sync.git import run_git, run_git_bytes
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.inventory_models import (
    InventoryLaneCommitHistory,
    InventoryRelationship,
)
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.publication import publish_agent_hood
from sase.agents_sync.publication_replay_recovery import (
    PROGRESS_NAME,
    recover_stale_replay,
)
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    snapshot_path,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    REPLAY_APPLY_ACTION_APPLY,
    REPLAY_APPLY_ACTION_REFUSE,
)
from sase.sase_agent import agent_session_page_path

from tests.agents_sync._publication_replay_recovery_helpers import (
    ALPHA_CHAT,
    BETA_CHAT,
    EXTERNAL_WAIT,
    EXTRA_CHAT,
    RESEARCH_SESSION_COMMIT,
    clone_peer,
    commit,
    hood_snapshot,
    move_run_between_shards,
    publish_research_pair,
    reassemble_legacy_research_root,
    replace_snapshot_runs,
    research_inventory,
    research_pair,
    research_run,
    snapshot_edge_targets,
    write_hood_snapshots,
)
from tests.agents_sync.git_sync_fixtures import git, setup_repo, target


def test_apply_replays_preserved_only_legacy_root_losslessly(
    tmp_path: Path,
) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import verify_backup

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = research_inventory(owner)
    publish_research_pair(sync_target, sidecar, owner, inventory)
    reassemble_legacy_research_root(sidecar, owner)
    alpha_chat = (
        sidecar / "agents" / "alice.athena.research.alpha--code" / "chat.md"
    ).read_bytes()
    beta_chat = (
        sidecar / "agents" / "alice.athena.research.beta.agent" / "chat.md"
    ).read_bytes()
    assert alpha_chat == ALPHA_CHAT
    assert beta_chat == BETA_CHAT
    head = commit(sidecar, "unpublished two-run legacy research root")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    applied = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    assert applied.outcome is not None
    assert applied.outcome.committed and applied.outcome.pushed
    assert verify_backup(backup) == (True, None)
    alpha = hood_snapshot(sidecar, owner, "research.alpha")
    beta = hood_snapshot(sidecar, owner, "research.beta")
    assert {run.global_name for run in alpha.runs} == {
        "alice.athena.research.alpha--code"
    }
    assert {run.global_name for run in beta.runs} == {
        "alice.athena.research.beta.agent"
    }
    assert (
        sidecar / "agents" / "alice.athena.research.alpha--code" / "chat.md"
    ).read_bytes() == alpha_chat
    assert (
        sidecar / "agents" / "alice.athena.research.beta.agent" / "chat.md"
    ).read_bytes() == beta_chat
    edges = snapshot_edge_targets(alpha)
    assert ("parent", "alice.athena.research.beta.agent") in edges
    assert ("wait", EXTERNAL_WAIT) in edges
    sessions = [item for item in alpha.containers if item.kind == "session"]
    assert len(sessions) == 1
    assert [commit_rec.sha for commit_rec in sessions[0].commits] == [
        RESEARCH_SESSION_COMMIT.sha
    ]
    clans = [item for item in alpha.containers if item.kind == "clan"]
    assert {item.global_name for item in clans} == {"alice.athena.alpha-clan"}
    session_page = sidecar / agent_session_page_path("alice.athena.research.alpha")
    assert session_page.is_file()
    assert "research.alpha session work" in session_page.read_text(encoding="utf-8")
    verify = tmp_path / "verify"
    git(tmp_path, "clone", str(remote), str(verify))
    load_validated_publication(verify)


def test_apply_replays_dotted_research_selection_without_touching_sibling(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = research_inventory(owner)
    publish_research_pair(sync_target, sidecar, owner, inventory)
    commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")
    beta_before = (sidecar / snapshot_path(owner, "research.beta")).read_bytes()

    extra = research_run(owner, "run-extra-1", "research.alpha.extra", chat=EXTRA_CHAT)
    dotted_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (*research_pair(owner), extra),
        lane_commits=inventory.lane_commits,
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=dotted_inventory,
    )
    head = commit(sidecar, "unpublished dotted research.alpha change")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    applied = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    assert applied.preserved_hoods == ("research.alpha",)
    alpha = hood_snapshot(sidecar, owner, "research.alpha")
    assert {run.global_name for run in alpha.runs} == {
        "alice.athena.research.alpha--code",
        "alice.athena.research.alpha.extra",
    }
    sessions = [item for item in alpha.containers if item.kind == "session"]
    assert [commit_rec.sha for commit_rec in sessions[0].commits] == [
        RESEARCH_SESSION_COMMIT.sha
    ]
    assert ("wait", EXTERNAL_WAIT) in snapshot_edge_targets(alpha)
    assert (sidecar / snapshot_path(owner, "research.beta")).read_bytes() == beta_before


def test_moved_research_run_between_shards_refuses_before_reset(
    tmp_path: Path,
) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import verify_backup

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = research_inventory(owner)
    publish_research_pair(sync_target, sidecar, owner, inventory)
    commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    peer = clone_peer(tmp_path, remote, "peer")
    move_run_between_shards(peer, owner, "run-alpha-1", "research.beta")
    git(peer, "add", "-A")
    git(peer, "commit", "-m", "upstream moves alpha run into beta")
    git(peer, "push", "origin", "HEAD")

    lone = research_run(
        owner, "run-local-1", "research.alpha.local", chat=b"local chat\n"
    )
    moved_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (*research_pair(owner), lone),
        lane_commits=inventory.lane_commits,
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=moved_inventory,
    )
    head = commit(sidecar, "unpublished local research.alpha change")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    refused = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert refused.refused_divergences
    assert any(
        "alice.athena.research.alpha--code" in entry
        for entry in refused.refused_divergences
    )
    assert git(sidecar, "rev-parse", "HEAD").stdout.strip() == head
    assert verify_backup(backup) == (True, None)
    progress = json.loads((backup / PROGRESS_NAME).read_text(encoding="utf-8"))
    assert progress["stage"] != "complete"
    assert not refused.already_complete


def test_duplicate_identity_across_shards_refuses_before_reset(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = research_inventory(owner)
    publish_research_pair(sync_target, sidecar, owner, inventory)
    alpha = hood_snapshot(sidecar, owner, "research.alpha")
    beta = hood_snapshot(sidecar, owner, "research.beta")
    duplicated = replace_snapshot_runs(
        beta,
        tuple(
            sorted(
                (*beta.runs, alpha.runs[0]),
                key=lambda item: item.source_run_id,
            )
        ),
    )
    write_hood_snapshots(
        sidecar, owner, {"research.alpha": alpha, "research.beta": duplicated}
    )
    head = commit(sidecar, "unpublished duplicated research run")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    refused = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert refused.refused_divergences
    assert any("run-alpha-1" in entry for entry in refused.refused_divergences)
    assert git(sidecar, "rev-parse", "HEAD").stdout.strip() == head


def test_upstream_layout_change_between_report_and_apply_refuses(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = research_inventory(owner)
    publish_research_pair(sync_target, sidecar, owner, inventory)
    commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    extra = research_run(
        owner, "run-extra-1", "research.alpha.extra", chat=b"extra chat\n"
    )
    changed_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (*research_pair(owner), extra),
        lane_commits=inventory.lane_commits,
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=changed_inventory,
    )
    head = commit(sidecar, "unpublished dotted research.alpha change")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    reported = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=False,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )
    assert reported.error is None

    peer = clone_peer(tmp_path, remote, "peer")
    move_run_between_shards(peer, owner, "run-beta-1", "research.alpha")
    git(peer, "add", "-A")
    git(peer, "commit", "-m", "upstream moves beta run into alpha")
    git(peer, "push", "origin", "HEAD")

    refused = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert refused.refused_divergences
    assert any(
        "alice.athena.research.beta.agent" in entry
        for entry in refused.refused_divergences
    )
    assert git(sidecar, "rev-parse", "HEAD").stdout.strip() == head
    assert not refused.already_complete


def test_verify_preserved_replayed_requires_every_preserved_run(
    tmp_path: Path,
) -> None:
    from sase.agents_sync._publication_replay_recovery_apply import (
        _verify_preserved_replayed,
    )

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = research_inventory(owner)
    publish_research_pair(sync_target, sidecar, owner, inventory)
    preserved = inventory.runs

    _verify_preserved_replayed(
        sidecar, owner, ("research.alpha", "research.beta"), preserved
    )

    ghost = research_run(owner, "run-ghost-1", "research.alpha.ghost", chat=b"ghost\n")
    with pytest.raises(AgentsSyncFormatError):
        _verify_preserved_replayed(
            sidecar,
            owner,
            ("research.alpha", "research.beta"),
            (*preserved, ghost),
        )


def test_apply_replays_cross_owner_external_global_name_relationship(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    bob = AgentOwnerIdentity("bob", "apollo")
    sync_target = target(tmp_path, remote, sidecar)
    publish_research_pair(sync_target, sidecar, owner, research_inventory(owner))
    commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    bob_target = "bob.apollo.research.gamma.agent"
    cross_owner_alpha = research_run(
        owner,
        "run-alpha-1",
        "research.alpha--code",
        chat=ALPHA_CHAT,
        agent_session="research.alpha",
        clan="alpha-clan",
        relationships=(
            InventoryRelationship("parent", "run-beta-1", "source_run_id", True),
            InventoryRelationship("wait", bob_target, "global_name", target_owner=bob),
        ),
    )
    cross_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (cross_owner_alpha, research_pair(owner)[1]),
        lane_commits=(
            InventoryLaneCommitHistory(
                "research.alpha", True, (RESEARCH_SESSION_COMMIT,)
            ),
        ),
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=cross_inventory,
    )
    head = commit(sidecar, "unpublished cross-owner wait edge")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    applied = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    alpha = hood_snapshot(sidecar, owner, "research.alpha")
    waits = [
        rel
        for rel in alpha.relationships
        if rel.kind == "wait" and rel.target.global_name == bob_target
    ]
    assert len(waits) == 1
    assert waits[0].target.owner == bob
    verify = tmp_path / "verify"
    git(tmp_path, "clone", str(remote), str(verify))
    load_validated_publication(verify)


def test_merge_relationship_rows_refuses_conflicting_target_owner() -> None:
    from sase.agents_sync._publication_replay_recovery_apply import (
        _merge_relationship_rows,
    )

    bob = AgentOwnerIdentity("bob", "apollo")
    carol = AgentOwnerIdentity("carol", "mars")

    merged = _merge_relationship_rows(
        (InventoryRelationship("wait", "bob.apollo.x", "global_name"),),
        (
            InventoryRelationship(
                "wait", "bob.apollo.x", "global_name", target_owner=bob
            ),
        ),
        "alice.athena.a",
    )
    assert merged[0].target_owner == bob

    with pytest.raises(AgentsSyncFormatError, match="target owner"):
        _merge_relationship_rows(
            (
                InventoryRelationship(
                    "wait", "bob.apollo.x", "global_name", target_owner=bob
                ),
            ),
            (
                InventoryRelationship(
                    "wait", "bob.apollo.x", "global_name", target_owner=carol
                ),
            ),
            "alice.athena.a",
        )


def test_unreadable_listed_research_blobs_fail_closed(tmp_path: Path) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import (
        _research_layout_divergences,
    )
    from sase.agents_sync._publication_replay_recovery_support import (
        read_merge_base_runs,
    )

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    publish_research_pair(sync_target, sidecar, owner, research_inventory(owner))
    base_commit = commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    def failing_show_runner(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
    ) -> subprocess.CompletedProcess[bytes]:
        if args and args[0] == "show" and args[1].endswith("snapshot.json"):
            return subprocess.CompletedProcess(args, 128, b"", b"corrupt blob")
        return run_git_bytes(cwd, args, network=network, op=op)

    diagnostics = _research_layout_divergences(
        sidecar, owner, ("research.alpha",), failing_show_runner
    )
    assert diagnostics
    assert any(
        "could not read listed upstream research snapshot" in d for d in diagnostics
    )

    with pytest.raises(
        AgentsSyncFormatError,
        match="could not read listed merge-base research snapshot",
    ):
        read_merge_base_runs(
            sidecar,
            owner,
            ("research.alpha",),
            base_commit,
            failing_show_runner,
        )


def test_rejected_push_retry_rechecks_research_layout_and_refuses(
    tmp_path: Path,
) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import verify_backup

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = research_inventory(owner)
    publish_research_pair(sync_target, sidecar, owner, inventory)
    commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    extra = research_run(
        owner, "run-extra-1", "research.alpha.extra", chat=b"extra chat\n"
    )
    changed_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (*research_pair(owner), extra),
        lane_commits=inventory.lane_commits,
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=changed_inventory,
    )
    head = commit(sidecar, "unpublished dotted research.alpha change")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    peer = clone_peer(tmp_path, remote, "competing-peer")
    pushed_once = False

    def racing_git_runner(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
    ) -> subprocess.CompletedProcess[str]:
        nonlocal pushed_once
        if cwd == sidecar and args == ["push"] and not pushed_once:
            pushed_once = True
            move_run_between_shards(peer, owner, "run-alpha-1", "research.beta")
            git(peer, "add", "-A")
            git(peer, "commit", "-m", "peer moves alpha run to beta")
            git(peer, "push", "origin", "HEAD")
        return run_git(cwd, args, network=network, op=op)

    refused = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=racing_git_runner,
        lock_timeout_seconds=2.0,
    )

    assert pushed_once
    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert "alice.athena.research.alpha--code" in refused.error
    assert verify_backup(backup) == (True, None)
    progress = json.loads((backup / PROGRESS_NAME).read_text(encoding="utf-8"))
    assert progress["stage"] != "complete"
    assert not refused.already_complete
