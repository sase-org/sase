"""Repository-scoped format failure handling across prepare, retry, drain, and job."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from sase.agents_sync import (
    _commit_publication_drain as publication_drain,
    _commit_publication_locked as publication_locked,
    _commit_publication_support as publication_support,
    _publication_job_drain as job_drain,
    _publication_job_shared as job_shared,
    publication_doorbell,
)
from sase.agents_sync._commit_publication_transaction_engine import (
    publish_queued_transaction,
)
from sase.agents_sync._commit_publication_transaction_retry import (
    retry_rejected_publication,
)
from sase.agents_sync._commit_publication_transaction_steps import prepare_publications
from sase.agents_sync._commit_publication_transaction_types import (
    PublicationTransactionHooks,
    REPOSITORY_FAILURE_SCOPE,
)
from sase.agents_sync.git import run_git
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.io import (
    AgentsSyncFormatError,
    AgentsSyncRepositoryFormatError,
)
from sase.agents_sync.models import CommitRecord, ProjectTarget, TargetSelection
from sase.agents_sync.publication import publish_agent_hood, reconcile_agent_hoods
from sase.agents_sync.publication_outbox import (
    AgentPublicationOutboxItem,
    acknowledge_agent_publications,
    configured_publication_max_attempts,
    enqueue_agent_publication,
    list_agent_publications,
    update_agent_publications,
)
from sase.agents_sync.publication_planning import plan_targeted_hoods
from sase.agents_sync.publication_timing import DrainTiming
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import (
    MAX_SNAPSHOT_READ_BYTES,
    owner_manifest_path,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import (
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests._conftest_environment import redirect_sase_home
from tests.agents_sync.commit_publication_fixtures import (
    fulfilled_completion,
    git,
    setup_target,
)
from tests.agents_sync.publication_fixtures import _identity, _inventory, _run, _target


def _bob_inventory() -> tuple[AgentIdentitySnapshot, ProjectHoodInventory]:
    bob_owner = AgentOwnerIdentity("bob", "zeus")
    bob_run = InventoryRun(
        "run-bob",
        "other",
        "bob.zeus.other",
        "completed",
        None,
        None,
        None,
        (),
        (CommitRecord("b" * 40, "other", 2),),
        b"other\n",
        b"chat\n",
        None,
        None,
        (),
        "20260723130000",
    )
    return (
        AgentIdentitySnapshot(bob_owner),
        ProjectHoodInventory(bob_owner, "proj", (bob_run,)),
    )


def _outbox_item(hood: str, revision_char: str) -> AgentPublicationOutboxItem:
    return AgentPublicationOutboxItem(
        project_key="proj",
        project="Project",
        local_agent=f"{hood}--code",
        global_agent=f"alice.athena.{hood}--code",
        primary_revision=revision_char * 40,
        local_hood=hood,
    )


def _plant_broken_foreign_snapshot(
    repo: Path,
    *,
    kind: str = "missing",
) -> None:
    bob = AgentOwnerIdentity("bob", "zeus")
    project = V2ProjectIdentity("proj", "Project")
    snap_rel = snapshot_path(bob, "other")
    snap_file = repo / snap_rel
    snap_file.parent.mkdir(parents=True, exist_ok=True)
    digest = "a" * 64
    if kind == "malformed":
        snap_file.write_bytes(b"{corrupt json")
        digest = "b" * 64
    manifest = V2OwnerManifest(
        bob,
        project,
        (("other", V2OwnerHoodEntry(digest, None, 1, 0)),),
    )
    manifest_file = repo / owner_manifest_path(bob)
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_bytes(v2_json_bytes(manifest.to_json_dict()))


@pytest.mark.parametrize(
    ("fault_owner", "fault_hood"),
    [
        (AgentOwnerIdentity("alice", "athena"), "work"),
        (AgentOwnerIdentity("bob", "zeus"), "other"),
    ],
)
@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "malformed",
        "digest_mismatch",
        "oversized",
        "identity_mismatch",
        "explicit_file_mismatch",
    ],
)
def test_unselected_snapshot_failures_raise_repository_error_for_either_owner(
    tmp_path: Path,
    fault_owner: AgentOwnerIdentity,
    fault_hood: str,
    fault: str,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    alice = AgentOwnerIdentity("alice", "athena")
    alice_inv = _inventory(alice)
    reconcile_agent_hoods(target, repo, identity=_identity(), inventory=alice_inv)
    bob_identity, bob_inv = _bob_inventory()
    reconcile_agent_hoods(target, repo, identity=bob_identity, inventory=bob_inv)

    snap_file = repo / snapshot_path(fault_owner, fault_hood)
    if fault == "missing":
        snap_file.unlink()
    elif fault == "malformed":
        raw = b"{not json\n"
        snap_file.write_bytes(raw)
        # Update manifest digest so malformed decode itself is tested too.
        m_path = repo / owner_manifest_path(fault_owner)
        m_data = json.loads(m_path.read_text(encoding="utf-8"))
        import hashlib

        m_data["hoods"][fault_hood]["digest"] = hashlib.sha256(raw).hexdigest()
        m_path.write_text(json.dumps(m_data), encoding="utf-8")
    elif fault == "digest_mismatch":
        snap_file.write_bytes(snap_file.read_bytes() + b" ")
    elif fault == "oversized":
        canonical = snap_file.read_bytes()
        pad = MAX_SNAPSHOT_READ_BYTES + 1 - len(canonical)
        snap_file.write_bytes(canonical[:-1] + (b" " * pad) + b"\n")
    elif fault == "identity_mismatch":
        import hashlib

        data = json.loads(snap_file.read_text(encoding="utf-8"))
        data["project"]["name"] = "Wrong Project"
        raw = v2_json_bytes(data)
        snap_file.write_bytes(raw)
        m_path = repo / owner_manifest_path(fault_owner)
        m_data = json.loads(m_path.read_text(encoding="utf-8"))
        m_data["hoods"][fault_hood]["digest"] = hashlib.sha256(raw).hexdigest()
        m_path.write_text(json.dumps(m_data), encoding="utf-8")
    elif fault == "explicit_file_mismatch":
        m_path = repo / owner_manifest_path(fault_owner)
        m_data = json.loads(m_path.read_text(encoding="utf-8"))
        m_data["hoods"][fault_hood]["files"] = ["agents/bogus/README.md"]
        m_path.write_text(json.dumps(m_data), encoding="utf-8")

    with pytest.raises(AgentsSyncRepositoryFormatError) as exc_info:
        plan_targeted_hoods(target, repo, alice_inv, ("foo",), alice)

    expected_key = f"{fault_owner.username}.{fault_owner.machine_name}.{fault_hood}"
    assert expected_key in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, AgentsSyncFormatError)


def test_local_manifest_errors_are_repository_errors_while_selected_build_error_is_hood_scoped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agents_sync import v2_manifest_io

    alice = AgentOwnerIdentity("alice", "athena")
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    alice_inv = _inventory(alice)
    reconcile_agent_hoods(target, repo, identity=_identity(), inventory=alice_inv)

    # 1. Shared local manifest malformed -> repository error.
    manifest_file = repo / owner_manifest_path(alice)
    saved_manifest = manifest_file.read_bytes()
    manifest_file.write_bytes(b"{}\n")
    with pytest.raises(AgentsSyncRepositoryFormatError):
        plan_targeted_hoods(target, repo, alice_inv, ("foo",), alice)

    # 2. Shared local manifest missing while on-disk hoods exist -> repository error.
    manifest_file.unlink()
    with pytest.raises(AgentsSyncRepositoryFormatError):
        plan_targeted_hoods(target, repo, alice_inv, ("foo",), alice)
    manifest_file.write_bytes(saved_manifest)

    # 3. Manifest write cap -> repository error.
    with monkeypatch.context() as m:
        m.setattr(v2_manifest_io, "MAX_MANIFEST_HOODS", 0)
        with pytest.raises(AgentsSyncRepositoryFormatError):
            plan_targeted_hoods(target, repo, alice_inv, ("foo",), alice)

    # 4. Invalid newly built content for selected hood -> ordinary AgentsSyncFormatError.
    with pytest.raises(AgentsSyncFormatError) as exc_info:
        plan_targeted_hoods(target, repo, alice_inv, ("missing",), alice)
    assert not isinstance(exc_info.value, AgentsSyncRepositoryFormatError)


@pytest.mark.parametrize("timed", [False, True])
def test_prepare_and_engine_preserve_item_diagnostics_and_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    timed: bool,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    target, remote = setup_target(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    bad = enqueue_agent_publication(_outbox_item("bad", "a"))
    good = enqueue_agent_publication(_outbox_item("good", "b"))
    innocent = enqueue_agent_publication(_outbox_item("innocent", "c"))
    requests = (bad, good, innocent)
    identity = AgentIdentitySnapshot(owner)
    inventory = ProjectHoodInventory(owner, "proj", ())

    def fake_publish(
        _t: ProjectTarget, _repo: Path, agent: str, **_k: object
    ) -> object:
        hood = agent.split("--", 1)[0]
        if hood == "bad":
            raise AgentsSyncFormatError("selected build invalid")
        if hood == "innocent":
            raise AgentsSyncRepositoryFormatError(
                "unselected snapshot format error for bob.zeus.other: corrupt"
            )
        return None

    hooks = PublicationTransactionHooks(
        build_inventory=lambda *_a, **_k: inventory,
        publish_hood=fake_publish,
        update_publications=update_agent_publications,
        acknowledge_publications=acknowledge_agent_publications,
        configured_max_attempts=configured_publication_max_attempts,
    )

    with pytest.raises(AgentsSyncRepositoryFormatError) as prep_exc:
        prepare_publications(
            target,
            owner,
            requests,
            identity,
            inventory,
            run_git,
            hooks=hooks,
            timer=DrainTiming(project_key="proj") if timed else None,
        )
    assert prep_exc.value.item_errors == (
        "could not publish agent hood 'bad': selected build invalid",
    )

    # Reset bad attempts to 0 before running through engine + retry.
    rows_before = {item.local_hood: item for item in list_agent_publications("proj")}
    assert rows_before["bad"].attempts == 1
    assert rows_before["good"].attempts == 0
    assert rows_before["innocent"].attempts == 0

    remote_head_before = git(remote, "rev-parse", "HEAD").stdout.strip()
    timer = DrainTiming(project_key="proj") if timed else None
    result = publish_queued_transaction(
        target,
        owner,
        run_git,
        requests,
        hooks=hooks,
        timer=timer,
    )
    assert result.failure_scope == REPOSITORY_FAILURE_SCOPE
    assert result.failure_stage == "prepare"
    assert "bob.zeus.other" in (result.error or "")
    assert result.error_keys == tuple(item.logical_key for item in requests)
    assert len(result.item_errors) == 1
    assert "selected build invalid" in result.item_errors[0]
    assert result.drained == 0
    assert git(remote, "rev-parse", "HEAD").stdout.strip() == remote_head_before

    # Retry path around both timed and untimed preparation.
    peer = tmp_path / "peer"
    git(tmp_path, "clone", str(remote), str(peer))
    git(peer, "config", "user.name", "Tests")
    git(peer, "config", "user.email", "tests@example.test")
    (peer / "peer.txt").write_text("remote ahead\n", encoding="utf-8")
    git(peer, "add", "peer.txt")
    git(peer, "commit", "-m", "peer ahead")
    git(peer, "push", "origin", "HEAD")

    commit_parent = git(target.sidecar_path, "rev-parse", "HEAD").stdout.strip()
    pushed_rejected = subprocess.CompletedProcess(
        ["git", "push"],
        1,
        "",
        " ! [rejected]        master -> master (non-fast-forward)\n",
    )
    prepared_subset = (good, innocent)
    retry_result = retry_rejected_publication(
        target,
        owner,
        run_git,
        identity,
        inventory,
        prepared_subset,
        False,
        commit_parent,
        pushed_rejected,
        ("prior item error",),
        hooks=hooks,
        timer=DrainTiming(project_key="proj") if timed else None,
    )
    assert retry_result.failure_scope == REPOSITORY_FAILURE_SCOPE
    assert retry_result.failure_stage == "retry_prepare"
    assert retry_result.error_keys == tuple(
        item.logical_key for item in prepared_subset
    )
    assert retry_result.item_errors == (
        "prior item error",
        "could not publish agent hood 'bad': selected build invalid",
    ) or retry_result.item_errors == ("prior item error",)
    # Also verify manifest_verify failure in prepare_publications raises repository error.
    monkeypatch.setattr(
        "sase.agents_sync._commit_publication_transaction_steps.read_owner_manifest",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AgentsSyncFormatError("corrupt owner manifest")
        ),
    )
    hooks_ok = PublicationTransactionHooks(
        build_inventory=lambda *_a, **_k: inventory,
        publish_hood=lambda *_a, **_k: None,
        update_publications=update_agent_publications,
        acknowledge_publications=acknowledge_agent_publications,
        configured_max_attempts=configured_publication_max_attempts,
    )
    verify_result = publish_queued_transaction(
        target,
        owner,
        run_git,
        (good, innocent),
        hooks=hooks_ok,
        timer=DrainTiming(project_key="proj") if timed else None,
    )
    assert verify_result.failure_scope == REPOSITORY_FAILURE_SCOPE
    assert verify_result.failure_stage == "prepare"
    assert "corrupt owner manifest" in (verify_result.error or "")

    # Innocent rows were never charged during prepare or retry_prepare.
    rows_after = {item.local_hood: item for item in list_agent_publications("proj")}
    assert rows_after["good"].attempts == 0
    assert rows_after["innocent"].attempts == 0


def test_initial_and_retry_repo_failures_leave_clean_git_and_uncharged_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    monkeypatch.setenv("SASE_AGENTS_PUBLICATION_MAX_ATTEMPTS", "2")
    target, remote = setup_target(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    monkeypatch.setattr(
        publication_support,
        "resolve_sync_targets",
        lambda _projects: TargetSelection((target,), ()),
    )
    monkeypatch.setattr(
        publication_support,
        "require_agent_owner_identity",
        lambda: owner,
    )
    inventory = ProjectHoodInventory(
        owner,
        "proj",
        (
            _run("good--code", "01", commit=True, agent_session="good"),
            _run("second--code", "02", commit=True, agent_session="second"),
            _run("third--code", "03", commit=True, agent_session="third"),
        ),
    )
    monkeypatch.setattr(
        publication_locked,
        "build_project_hood_inventory",
        lambda *_a, **_k: inventory,
    )
    monkeypatch.setattr(
        "sase.agents_sync.inventory_reuse.build_project_hood_inventory",
        lambda *_a, **_k: inventory,
    )
    monkeypatch.setattr(
        "sase.agents_sync.publication_completion.publication_request_completion",
        fulfilled_completion,
    )
    monkeypatch.setattr(
        "sase.agents_sync.prompt_archive.deferred.restore_deferred_prompt_archives",
        lambda *_a, **_k: {},
    )

    good = enqueue_agent_publication(_outbox_item("good", "a"))
    second = enqueue_agent_publication(_outbox_item("second", "b"))
    third = enqueue_agent_publication(_outbox_item("third", "c"))
    for item in (good, second, third):
        publication_doorbell.ring_publication_doorbell(
            "proj",
            {
                "global_agent": item.global_agent,
                "local_agent": item.local_agent,
                "primary_revision": item.primary_revision,
                "run_id": item.run_id or f"run-{item.local_hood}",
                "link_outbox_agent_name": "",
            },
        )

    # First hood applies locally to the worktree; before second runs, a broken
    # foreign snapshot appears on disk so second hits AgentsSyncRepositoryFormatError.
    real_publish = publish_agent_hood
    calls: list[str] = []

    def publish_with_foreign_fault(
        t: ProjectTarget,
        repo: Path,
        agent: str,
        **kwargs: object,
    ) -> object:
        calls.append(agent)
        counts = real_publish(t, repo, agent, **kwargs)
        if agent.startswith("good"):
            _plant_broken_foreign_snapshot(repo, kind="missing")
        return counts

    monkeypatch.setattr(
        publication_locked, "publish_agent_hood", publish_with_foreign_fault
    )
    monkeypatch.setattr(job_drain, "_HOOD_BATCH_LIMIT", 2)
    monkeypatch.setattr(
        job_shared,
        "list_referenced_by_requests",
        lambda *_a, **_k: (),
    )

    # Initial pass via drain_project: batch 1 stops on repository failure, batch 2 never runs.
    job_pass = job_drain.drain_project(
        target,
        deadline=time.monotonic() + 10,
        git_runner=run_git,
    )
    assert job_pass.outcome == "repository_error"
    assert job_pass.hood_drained == 0
    assert calls == ["good--code", "second--code"]
    assert git(target.sidecar_path, "status", "--short").stdout == ""

    # Repeat initial drain: still no charges, quarantine, or retirement.
    second_outcome = publication_drain.drain_agent_publications(
        "proj", git_runner=run_git
    )
    assert second_outcome.failure_scope == REPOSITORY_FAILURE_SCOPE
    assert second_outcome.failure_stage == "prepare"
    assert second_outcome.queued and not second_outcome.published
    assert git(target.sidecar_path, "status", "--short").stdout == ""
    rows = list_agent_publications("proj")
    assert len(rows) == 3
    assert all(
        row.attempts == 0 and not row.quarantined and not row.terminal for row in rows
    )

    # Now exercise retry failure after initial push is rejected non-fast-forward:
    # Repeat retry failures both via remote-pushed broken foreign snapshot and
    # with one hood already applied locally during retry_prepare.
    monkeypatch.setattr(publication_locked, "publish_agent_hood", real_publish)
    real_git = run_git
    pushed_peer = 0

    def push_competing_broken_foreign(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
    ) -> subprocess.CompletedProcess[str]:
        nonlocal pushed_peer
        if args == ["push"] and pushed_peer == 0:
            pushed_peer = 1
            peer = tmp_path / "peer-repo"
            git(tmp_path, "clone", str(remote), str(peer))
            git(peer, "config", "user.name", "Tests")
            git(peer, "config", "user.email", "tests@example.test")
            _plant_broken_foreign_snapshot(peer, kind="malformed")
            git(peer, "add", "-A")
            git(peer, "commit", "-m", "foreign broken snapshot")
            git(peer, "push", "origin", "HEAD")
        return real_git(cwd, args, network=network, op=op)

    for _ in range(2):
        retry_outcome = publication_drain.drain_agent_publications(
            "proj",
            git_runner=push_competing_broken_foreign,
        )
        assert retry_outcome.failure_scope == REPOSITORY_FAILURE_SCOPE
        assert retry_outcome.failure_stage in {"retry_prepare", "prepare"}
        assert "bob.zeus.other" in (retry_outcome.error or "")
        assert git(target.sidecar_path, "status", "--short").stdout == ""
        assert (
            git(target.sidecar_path, "rev-list", "--count", "@{upstream}..HEAD").stdout
            == "0\n"
        )

    # Also test partial retry_prepare where good applies locally before second fails.
    peer_fix = tmp_path / "peer-fix"
    git(tmp_path, "clone", str(remote), str(peer_fix))
    git(peer_fix, "config", "user.name", "Tests")
    git(peer_fix, "config", "user.email", "tests@example.test")
    git(peer_fix, "rm", "-rf", "users/bob")
    git(peer_fix, "commit", "-m", "remove broken foreign snapshot")
    git(peer_fix, "push", "origin", "HEAD")

    peer_ahead_pushed = False
    retry_calls: list[str] = []

    def push_competing_clean_commit(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
    ) -> subprocess.CompletedProcess[str]:
        nonlocal peer_ahead_pushed
        if args == ["push"] and not peer_ahead_pushed:
            peer_ahead_pushed = True
            peer2 = tmp_path / "peer-repo-2"
            git(tmp_path, "clone", str(remote), str(peer2))
            git(peer2, "config", "user.name", "Tests")
            git(peer2, "config", "user.email", "tests@example.test")
            (peer2 / "peer-note.txt").write_text("ahead\n", encoding="utf-8")
            git(peer2, "add", "peer-note.txt")
            git(peer2, "commit", "-m", "peer ahead commit")
            git(peer2, "push", "origin", "HEAD")
        return real_git(cwd, args, network=network, op=op)

    def publish_with_retry_partial_fault(
        t: ProjectTarget,
        repo: Path,
        agent: str,
        **kwargs: object,
    ) -> object:
        retry_calls.append(agent)
        counts = real_publish(t, repo, agent, **kwargs)
        # During retry_prepare (after peer_ahead_pushed), plant foreign fault after good.
        if peer_ahead_pushed and agent.startswith("good"):
            _plant_broken_foreign_snapshot(repo, kind="missing")
        return counts

    monkeypatch.setattr(
        publication_locked, "publish_agent_hood", publish_with_retry_partial_fault
    )
    partial_retry_outcome = publication_drain.drain_agent_publications(
        "proj",
        git_runner=push_competing_clean_commit,
    )
    assert partial_retry_outcome.failure_scope == REPOSITORY_FAILURE_SCOPE
    assert partial_retry_outcome.failure_stage == "retry_prepare"
    assert git(target.sidecar_path, "status", "--short").stdout == ""
    assert (
        git(target.sidecar_path, "rev-list", "--count", "@{upstream}..HEAD").stdout
        == "0\n"
    )

    rows_after_retry = list_agent_publications("proj")
    assert len(rows_after_retry) == 3
    assert all(
        row.attempts == 0 and not row.quarantined and not row.terminal
        for row in rows_after_retry
    )

    # Finally verify two-strike retirement still holds for a genuine selected format failure.
    monkeypatch.setattr(publication_locked, "publish_agent_hood", real_publish)
    bad_selected = enqueue_agent_publication(_outbox_item("badselected", "d"))
    for _ in range(2):
        publication_drain.drain_agent_publications(
            "proj",
            git_runner=run_git,
            selected_keys=(bad_selected.logical_key,),
        )
    by_hood = {row.local_hood: row for row in list_agent_publications("proj")}
    assert by_hood["badselected"].terminal
    assert by_hood["badselected"].attempts == 2
    assert by_hood["good"].attempts == 0
    assert by_hood["second"].attempts == 0
    assert by_hood["third"].attempts == 0
