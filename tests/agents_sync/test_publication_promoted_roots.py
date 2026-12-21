"""Redirect stubs for promoted session roots' pre-promotion pages."""

from __future__ import annotations

from pathlib import Path

from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.inventory_models import InventoryRun
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_planning import (
    plan_hoods,
    plan_targeted_hoods,
)
from sase.agents_sync.publication_promoted_roots import plan_promoted_root_redirects
from sase.agents_sync.rendering_agent_session_page import (
    render_promoted_root_redirect_stub,
)
from sase.agents_sync.v2_io import apply_payload_atomic, v2_json_bytes
from sase.core.agent_identity_facade import AgentOwnerIdentity

OWNER = AgentOwnerIdentity("alice", "athena")


def _target(tmp_path: Path) -> ProjectTarget:
    primary = tmp_path / "primary"
    primary.mkdir()
    return ProjectTarget(
        "proj",
        "Project",
        primary,
        (primary.resolve(),),
        tmp_path / "sidecar",
        "unused",
    )


def _k5_inventory() -> ProjectHoodInventory:
    plan_run = InventoryRun(
        "run-k5-plan",
        "k5--plan",
        "alice.athena.k5--plan",
        "completed",
        "2026-07-23T12:00:00+00:00",
        "2026-07-23T12:01:00+00:00",
        None,
        (("model", "gpt"), ("agent_session_role", "root")),
        (),
        b"prompt for k5--plan\n",
        b"chat\n",
        None,
        None,
        (),
        "20260723120001",
    )
    review_run = InventoryRun(
        "run-k5-review",
        "k5--review",
        "alice.athena.k5--review",
        "completed",
        "2026-07-23T12:00:00+00:00",
        "2026-07-23T12:01:00+00:00",
        None,
        (("model", "gpt"),),
        (),
        b"prompt for k5--review\n",
        b"chat\n",
        None,
        None,
        (),
        "20260723120002",
    )
    return ProjectHoodInventory(OWNER, "proj", (plan_run, review_run))


def test_render_promoted_root_redirect_stub_links() -> None:
    page = render_promoted_root_redirect_stub(
        "alice.athena.k5", "alice.athena.k5--plan"
    )
    assert "# Moved to sessions/alice.athena.k5.md" in page
    assert "../../sessions/alice.athena.k5.md" in page
    assert "../alice.athena.k5--plan/README.md" in page
    assert "became an agent session after it committed" in page
    assert "Historical" not in page or "historical" in page.lower()
    assert page.endswith("\n")
    assert page.count("First turn:") == 1

    no_member = render_promoted_root_redirect_stub("alice.athena.k5", None)
    assert "First turn:" not in no_member
    assert "../../sessions/alice.athena.k5.md" in no_member
    # Byte-stable: same inputs give identical output.
    assert (
        render_promoted_root_redirect_stub("alice.athena.k5", "alice.athena.k5--plan")
        == page
    )


def test_promotion_after_commit_emits_stub_full_and_targeted(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inventory = _k5_inventory()

    full_payload, _ = plan_hoods(target, repo, inventory, ("k5",), OWNER)
    stub_key = "agents/alice.athena.k5/README.md"
    assert stub_key in full_payload
    page = full_payload[stub_key].decode()
    assert "../../sessions/alice.athena.k5.md" in page
    assert "../alice.athena.k5--plan/README.md" in page

    targeted_payload, _ = plan_targeted_hoods(target, repo, inventory, ("k5",), OWNER)
    assert stub_key in targeted_payload
    assert targeted_payload[stub_key] == full_payload[stub_key]


def test_run_named_like_session_wins_no_stub(tmp_path: Path) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    solo = InventoryRun(
        "run-k5-solo",
        "k5",
        "alice.athena.k5",
        "completed",
        "2026-07-23T12:00:00+00:00",
        "2026-07-23T12:01:00+00:00",
        None,
        (("model", "gpt"),),
        (),
        b"prompt solo\n",
        b"chat\n",
        None,
        None,
        (),
        "20260723120000",
    )
    inventory = ProjectHoodInventory(OWNER, "proj", (*_k5_inventory().runs, solo))
    payload, _ = plan_hoods(target, repo, inventory, ("k5",), OWNER)
    stub_key = "agents/alice.athena.k5/README.md"
    assert stub_key in payload
    page = payload[stub_key].decode()
    # Real run page wins: no redirect sentence.
    assert "became an agent session after it committed" not in page


def _plant_ghost(
    repo: Path,
    source_run_id: str,
    extra_files: tuple[str, ...] = ("state.json",),
    raw_meta: bytes | None = None,
) -> None:
    ghost_dir = repo / "agents" / "alice.athena.k5"
    ghost_dir.mkdir(parents=True, exist_ok=True)
    if raw_meta is None:
        meta = {
            "schema_version": 2,
            "owner": {"username": "alice", "machine_name": "athena"},
            "project": {"key": "proj", "name": "Project"},
            "source_run_id": source_run_id,
            "local_name": "k5",
            "global_name": "alice.athena.k5",
            "metadata": {"model": "gpt"},
        }
        (ghost_dir / "meta.json").write_bytes(v2_json_bytes(meta))
    else:
        (ghost_dir / "meta.json").write_bytes(raw_meta)
    for name in extra_files:
        (ghost_dir / name).write_bytes(b'{"old":true}\n')
    (ghost_dir / "README.md").write_text("# old ghost\n", encoding="utf-8")


def test_ghost_matching_member_is_replaced(tmp_path: Path) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inventory = _k5_inventory()
    _plant_ghost(repo, "run-k5-plan")

    payload, counts = plan_hoods(target, repo, inventory, ("k5",), OWNER)
    stub_key = "agents/alice.athena.k5/README.md"
    assert stub_key in payload
    page = payload[stub_key].decode()
    assert "../alice.athena.k5--plan/README.md" in page
    assert "agents/alice.athena.k5/meta.json" in counts.deleted_paths
    assert "agents/alice.athena.k5/state.json" in counts.deleted_paths
    assert stub_key not in counts.deleted_paths


def test_ghost_owned_by_unrelated_run_is_untouched(tmp_path: Path) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inventory = _k5_inventory()
    _plant_ghost(repo, "run-unrelated")

    payload, counts = plan_hoods(target, repo, inventory, ("k5",), OWNER)
    assert "agents/alice.athena.k5/README.md" not in payload
    assert not counts.deleted_paths


def test_ghost_unreadable_meta_is_untouched(tmp_path: Path) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inventory = _k5_inventory()
    _plant_ghost(repo, "run-k5-plan", raw_meta=b"not json")

    payload, counts = plan_hoods(target, repo, inventory, ("k5",), OWNER)
    assert "agents/alice.athena.k5/README.md" not in payload
    assert not counts.deleted_paths


def test_second_plan_over_applied_stub_is_noop(tmp_path: Path) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inventory = _k5_inventory()

    payload, counts = plan_hoods(target, repo, inventory, ("k5",), OWNER)
    stub_key = "agents/alice.athena.k5/README.md"
    assert stub_key in payload
    apply_payload_atomic(repo, payload, deletions=counts.deleted_paths)
    assert (repo / stub_key).is_file()

    second_payload, second_counts = plan_hoods(target, repo, inventory, ("k5",), OWNER)
    assert stub_key in second_payload
    assert second_payload[stub_key] == payload[stub_key]
    assert (repo / stub_key).read_bytes() == second_payload[stub_key]
    assert stub_key not in second_counts.deleted_paths
    assert not [
        path
        for path in second_counts.deleted_paths
        if path.startswith("agents/alice.athena.k5/")
    ]


def test_planner_helper_respects_payload_ownership(tmp_path: Path) -> None:
    from sase.agents_sync.v2_models import (
        V2ContainerRecord,
        V2HoodSnapshot,
        V2ProjectIdentity,
        V2RunRecord,
    )

    project = V2ProjectIdentity("proj", "Project")
    run = V2RunRecord(
        "run-k5-plan",
        "k5--plan",
        "alice.athena.k5--plan",
        "completed",
        metadata=(("agent_session_role", "root"),),
    )
    snapshot = V2HoodSnapshot(
        OWNER,
        project,
        "k5",
        "alice.athena.k5",
        ("alice.athena.k5",),
        (run,),
        (V2ContainerRecord("session", "alice.athena.k5", ("run-k5-plan",)),),
    )
    snapshots = {("alice", "athena", "k5"): snapshot}
    # Rule 1: payload already owns the directory.
    payload = {"agents/alice.athena.k5/README.md": b"# run page\n"}
    stubs, deleted = plan_promoted_root_redirects(tmp_path, snapshots, payload)
    assert stubs == {}
    assert deleted == ()
