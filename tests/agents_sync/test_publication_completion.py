"""Tests for completion and pre-migration legacy-root fallback."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync import publication_completion
from sase.agents_sync.models import CommitRecord, ProjectTarget
from sase.agents_sync.publication_completion import (
    publication_request_completion,
    snapshot_prompt_file_present,
    stale_requested_revision_rows,
)
from sase.agents_sync.publication_outbox_models import (
    PUBLICATION_SCOPE_LINKED,
    PUBLICATION_SCOPE_REVISION,
    AgentPublicationOutboxItem,
)
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import v2_json_bytes
from sase.agents_sync.v2_models import (
    V2ContainerRecord,
    V2FileReference,
    V2HoodSnapshot,
    V2ProjectIdentity,
    V2RunRecord,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.sase_agent import agent_session_page_path

OWNER = AgentOwnerIdentity("alice", "athena")
PROJECT = V2ProjectIdentity("proj", "Project")


def _target(tmp_path: Path) -> tuple[ProjectTarget, Path]:
    sidecar = tmp_path / "sidecar"
    sidecar.mkdir(parents=True, exist_ok=True)
    primary = tmp_path / "primary"
    primary.mkdir(parents=True, exist_ok=True)
    return (
        ProjectTarget("proj", "Project", primary, (primary,), sidecar, "unused"),
        sidecar,
    )


def _item(
    local_agent: str,
    revision: str,
    *,
    local_hood: str = "research.9o",
    scope: str = PUBLICATION_SCOPE_REVISION,
) -> AgentPublicationOutboxItem:
    return AgentPublicationOutboxItem(
        project_key="proj",
        project="Project",
        local_agent=local_agent,
        global_agent=f"{OWNER.username}.{OWNER.machine_name}.{local_agent}",
        primary_revision=revision,
        local_hood=local_hood,
        scope=scope,
    )


def _write_snapshot(sidecar: Path, snapshot: V2HoodSnapshot) -> Path:
    sorted_snapshot = V2HoodSnapshot(
        owner=snapshot.owner,
        project=snapshot.project,
        local_hood=snapshot.local_hood,
        global_hood=snapshot.global_hood,
        structural_ancestors=tuple(sorted(set(snapshot.structural_ancestors))),
        runs=tuple(sorted(snapshot.runs, key=lambda run: run.source_run_id)),
        containers=tuple(
            sorted(snapshot.containers, key=lambda item: (item.kind, item.global_name))
        ),
        relationships=snapshot.relationships,
    )
    path = sidecar / snapshot_path(sorted_snapshot.owner, sorted_snapshot.local_hood)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(v2_json_bytes(sorted_snapshot.to_json_dict()))
    return path


def _touch_agent_page(sidecar: Path, local_agent: str) -> Path:
    page = (
        sidecar
        / "agents"
        / f"{OWNER.username}.{OWNER.machine_name}.{local_agent}"
        / "README.md"
    )
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"# {local_agent}\n", encoding="utf-8")
    return page


def _touch_session_page(sidecar: Path, local_session: str) -> Path:
    page = sidecar / agent_session_page_path(
        f"{OWNER.username}.{OWNER.machine_name}.{local_session}"
    )
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"# {local_session}\n", encoding="utf-8")
    return page


def test_stale_requested_revision_rows_is_order_independent_across_legacy_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_target, sidecar = _target(tmp_path)
    published_sha = "1" * 40
    stale_sha = "2" * 40
    absent_sha = "3" * 40
    other_sha = "4" * 40
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        runs=(
            V2RunRecord(
                "run-present",
                "research.9o.present",
                "alice.athena.research.9o.present",
                "completed",
                commits=(CommitRecord(published_sha, "published", 1),),
            ),
            V2RunRecord(
                "run-fresh",
                "research.9o.fresh",
                "alice.athena.research.9o.fresh",
                "completed",
                commits=(CommitRecord(other_sha, "fresh", 2),),
            ),
        ),
    )
    _write_snapshot(sidecar, legacy)
    _touch_agent_page(sidecar, "research.9o.present")
    _touch_agent_page(sidecar, "research.9o.absent")
    _touch_agent_page(sidecar, "research.9o.fresh")

    absent = _item("research.9o.absent", absent_sha)
    stale = _item("research.9o.present", stale_sha)
    fresh = _item("research.9o.fresh", other_sha)
    linked = _item(
        "research.9o.present",
        stale_sha,
        scope=PUBLICATION_SCOPE_LINKED,
    )

    read_paths: list[Path] = []
    real_read = publication_completion.read_hood_snapshot

    def counting_read(path: Path) -> V2HoodSnapshot:
        read_paths.append(path)
        return real_read(path)

    monkeypatch.setattr(publication_completion, "read_hood_snapshot", counting_read)

    first_order = stale_requested_revision_rows(
        sync_target, (absent, linked, stale, fresh), OWNER
    )
    second_order = stale_requested_revision_rows(
        sync_target, (fresh, stale, linked, absent), OWNER
    )

    assert [item.logical_key for item in first_order] == [stale.logical_key]
    assert [item.logical_key for item in second_order] == [stale.logical_key]
    # Decoded legacy root is cached once per batch regardless of item order.
    assert len(read_paths) == 2


def test_stale_requested_revision_rows_handles_sessions_and_missing_pages(
    tmp_path: Path,
) -> None:
    sync_target, sidecar = _target(tmp_path)
    published_sha = "1" * 40
    stale_sha = "2" * 40
    missing_page_sha = "3" * 40
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        runs=(
            V2RunRecord(
                "run-sess-member",
                "research.9o.sess--code",
                "alice.athena.research.9o.sess--code",
                "completed",
                commits=(CommitRecord(published_sha, "member commit", 1),),
            ),
            V2RunRecord(
                "run-no-page",
                "research.9o.nopage",
                "alice.athena.research.9o.nopage",
                "completed",
                commits=(CommitRecord(published_sha, "no page", 2),),
            ),
        ),
        containers=(
            V2ContainerRecord(
                "session",
                "alice.athena.research.9o.sess",
                ("run-sess-member",),
                commits=(CommitRecord(published_sha, "session commit", 3),),
            ),
        ),
    )
    _write_snapshot(sidecar, legacy)
    _touch_session_page(sidecar, "research.9o.sess")

    absent_sess = _item("research.9o.missing-sess", stale_sha)
    stale_sess = _item("research.9o.sess", stale_sha)
    no_page = _item("research.9o.nopage", missing_page_sha)

    assert stale_requested_revision_rows(
        sync_target, (absent_sess, no_page, stale_sess), OWNER
    ) == (stale_sess,)
    assert stale_requested_revision_rows(
        sync_target, (stale_sess, no_page, absent_sess), OWNER
    ) == (stale_sess,)


@pytest.mark.parametrize(
    "corrupt_mode",
    ["bad_json", "wrong_owner", "wrong_hood", "directory", "symlink"],
)
def test_invalid_existing_shard_is_not_masked_by_legacy_root(
    tmp_path: Path,
    corrupt_mode: str,
) -> None:
    sync_target, sidecar = _target(tmp_path)
    published_sha = "1" * 40
    stale_sha = "2" * 40
    prompt_ref = V2FileReference(
        "agents/alice.athena.research.9o.present/prompt.md",
        "a" * 64,
        10,
    )
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        runs=(
            V2RunRecord(
                "run-present",
                "research.9o.present",
                "alice.athena.research.9o.present",
                "completed",
                commits=(CommitRecord(published_sha, "published", 1),),
                files=(("prompt", prompt_ref),),
            ),
        ),
    )
    _write_snapshot(sidecar, legacy)
    _touch_agent_page(sidecar, "research.9o.present")

    shard_path = sidecar / snapshot_path(OWNER, "research.9o")
    shard_path.parent.mkdir(parents=True, exist_ok=True)
    if corrupt_mode == "bad_json":
        shard_path.write_text("{not json", encoding="utf-8")
    elif corrupt_mode == "wrong_owner":
        _write_snapshot(
            sidecar,
            V2HoodSnapshot(
                AgentOwnerIdentity("bob", "athena"),
                PROJECT,
                "research.9o",
                "bob.athena.research.9o",
                runs=(),
            ),
        )
        # Put the wrong-owner snapshot directly under alice's shard path.
        wrong_owner_snap = V2HoodSnapshot(
            AgentOwnerIdentity("bob", "athena"),
            PROJECT,
            "research.9o",
            "bob.athena.research.9o",
        )
        shard_path.write_bytes(v2_json_bytes(wrong_owner_snap.to_json_dict()))
    elif corrupt_mode == "wrong_hood":
        wrong_hood_snap = V2HoodSnapshot(
            OWNER,
            PROJECT,
            "research.other",
            "alice.athena.research.other",
        )
        shard_path.write_bytes(v2_json_bytes(wrong_hood_snap.to_json_dict()))
    elif corrupt_mode == "directory":
        shard_path.mkdir()
    elif corrupt_mode == "symlink":
        outside = tmp_path / "outside.json"
        outside.write_bytes(v2_json_bytes(legacy.to_json_dict()))
        shard_path.symlink_to(outside)

    item = _item("research.9o.present", stale_sha)
    assert stale_requested_revision_rows(sync_target, (item,), OWNER) == ()
    assert snapshot_prompt_file_present(sync_target, item, OWNER) is None


def test_prompt_evidence_and_actual_shard_only_completion(tmp_path: Path) -> None:
    sync_target, sidecar = _target(tmp_path)
    sha = "1" * 40
    prompt_ref = V2FileReference(
        "agents/alice.athena.research.9o.present/prompt.md",
        "a" * 64,
        10,
    )
    sess_prompt_ref = V2FileReference(
        "agents/alice.athena.research.9o.sess--code/prompt.md",
        "b" * 64,
        10,
    )
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        runs=(
            V2RunRecord(
                "run-present",
                "research.9o.present",
                "alice.athena.research.9o.present",
                "completed",
                commits=(CommitRecord(sha, "published", 1),),
                files=(("prompt", prompt_ref),),
            ),
            V2RunRecord(
                "run-noprompt",
                "research.9o.noprompt",
                "alice.athena.research.9o.noprompt",
                "completed",
                commits=(CommitRecord(sha, "noprompt", 2),),
                files=(),
            ),
            V2RunRecord(
                "run-sess-member",
                "research.9o.sess--code",
                "alice.athena.research.9o.sess--code",
                "completed",
                commits=(CommitRecord(sha, "sess", 3),),
                files=(("prompt", sess_prompt_ref),),
            ),
        ),
        containers=(
            V2ContainerRecord(
                "session",
                "alice.athena.research.9o.sess",
                ("run-sess-member",),
                commits=(CommitRecord(sha, "sess", 3),),
            ),
        ),
    )
    _write_snapshot(sidecar, legacy)
    _touch_agent_page(sidecar, "research.9o.present")
    _touch_session_page(sidecar, "research.9o.sess")

    present_item = _item("research.9o.present", sha)
    noprompt_item = _item("research.9o.noprompt", sha)
    absent_item = _item("research.9o.absent", sha)
    sess_item = _item("research.9o.sess", sha)

    # Prompt evidence falls back to legacy root only for items in that root.
    assert snapshot_prompt_file_present(sync_target, present_item, OWNER) is True
    assert snapshot_prompt_file_present(sync_target, noprompt_item, OWNER) is False
    assert snapshot_prompt_file_present(sync_target, sess_item, OWNER) is True
    assert snapshot_prompt_file_present(sync_target, absent_item, OWNER) is None

    # Completion must NEVER fall back to the legacy root while shard is missing.
    assert not publication_request_completion(
        sync_target, present_item, OWNER
    ).fulfilled
    assert not publication_request_completion(sync_target, sess_item, OWNER).fulfilled

    # Publishing the actual shard enables completion and keeps legacy-only items off.
    shard = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research.9o",
        "alice.athena.research.9o",
        ("alice.athena.research.9o",),
        runs=legacy.runs,
        containers=legacy.containers,
    )
    _write_snapshot(sidecar, shard)

    assert publication_request_completion(sync_target, present_item, OWNER).fulfilled
    assert publication_request_completion(sync_target, sess_item, OWNER).fulfilled
    assert not publication_request_completion(sync_target, absent_item, OWNER).fulfilled


def test_promoted_root_stub_keeps_session_request_fulfilled(
    tmp_path: Path,
) -> None:
    from sase.agents_sync.rendering_agent_session_page import (
        render_promoted_root_redirect_stub,
    )

    sync_target, sidecar = _target(tmp_path)
    sha = "1" * 40
    session_global = f"{OWNER.username}.{OWNER.machine_name}.k5"
    member_global = f"{session_global}--plan"
    snapshot = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "k5",
        f"{OWNER.username}.{OWNER.machine_name}.k5",
        (f"{OWNER.username}.{OWNER.machine_name}.k5",),
        runs=(
            V2RunRecord(
                "run-k5-plan",
                "k5--plan",
                member_global,
                "completed",
                commits=(CommitRecord(sha, "promoted commit", 1),),
            ),
        ),
        containers=(
            V2ContainerRecord(
                "session",
                session_global,
                ("run-k5-plan",),
                commits=(CommitRecord(sha, "promoted commit", 1),),
            ),
        ),
    )
    _write_snapshot(sidecar, snapshot)
    _touch_session_page(sidecar, "k5")
    stub = sidecar / "agents" / session_global / "README.md"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(
        render_promoted_root_redirect_stub(session_global, member_global),
        encoding="utf-8",
    )

    item = _item("k5", sha, local_hood="k5")
    assert item.global_agent == session_global
    decision = publication_request_completion(sync_target, item, OWNER)
    assert decision.fulfilled


def test_publication_completion_propagates_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_target, sidecar = _target(tmp_path)
    _write_snapshot(
        sidecar,
        V2HoodSnapshot(OWNER, PROJECT, "research.9o", "alice.athena.research.9o"),
    )
    item = _item("research.9o.agent", "1" * 40)

    def raise_timeout(_path: Path) -> V2HoodSnapshot:
        raise PublicationDrainTimedOut("drain expired")

    monkeypatch.setattr(publication_completion, "read_hood_snapshot", raise_timeout)

    with pytest.raises(PublicationDrainTimedOut, match="drain expired"):
        stale_requested_revision_rows(sync_target, (item,), OWNER)
    with pytest.raises(PublicationDrainTimedOut, match="drain expired"):
        publication_request_completion(sync_target, item, OWNER)
    with pytest.raises(PublicationDrainTimedOut, match="drain expired"):
        snapshot_prompt_file_present(sync_target, item, OWNER)
