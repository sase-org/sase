"""Planners and repairs reject snapshots past the 4 MiB write guard."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync._publication_state_repair_payload import plan_state_payload
from sase.agents_sync._publication_state_repair_types import (
    ResolvedWindow,
    StateRepairAffected,
)
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.models import CommitRecord, ProjectTarget
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.publication_planning import plan_hoods, plan_targeted_hoods
from sase.agents_sync.publication_repair import repair_owner_hood_digests
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import (
    MAX_CONTAINERS,
    MAX_FILES,
    MAX_JSON_BYTES,
    MAX_MANIFEST_HOODS,
    MAX_MANIFEST_JSON_BYTES,
    MAX_PAYLOAD_BYTES,
    MAX_RELATIONSHIPS,
    MAX_RUNS,
    MAX_SNAPSHOT_READ_BYTES,
    check_snapshot_write_size,
    owner_manifest_path,
    read_hood_snapshot,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_publication_recovery import classify_publication_error
from tests.agents_sync._snapshot_size_guard_helpers import OWNER
from tests.agents_sync.publication_fixtures import _identity, _run, _target


def _oversize_inventory(
    owner: AgentOwnerIdentity,
    *,
    hood: str = "foo",
    extra_subject_bytes: int = 0,
) -> ProjectHoodInventory:
    """Build a valid multi-run inventory near 4 MiB in serialized snapshot size."""

    runs: list[InventoryRun] = []
    # 5 runs each with ~837.5 KiB commit subject yields a snapshot right below 4 MiB,
    # keeping every per-run commits.json (~837.5 KiB) and run count (5) well under caps.
    base_subject_len = 837_500
    for index in range(5):
        subject_len = base_subject_len + (extra_subject_bytes if index == 4 else 0)
        name = f"{hood}.w{index}"
        runs.append(
            InventoryRun(
                f"run-big-{index}",
                name,
                f"{owner.username}.{owner.machine_name}.{name}",
                "completed",
                "2026-07-23T12:00:00+00:00",
                "2026-07-23T12:01:00+00:00",
                None,
                (("model", "gpt"),),
                (CommitRecord(f"{index + 1:040x}", "a" * subject_len, index + 1),),
                f"prompt {index}\n".encode(),
                b"chat\n",
                None,
                None,
                (),
                f"2026072312000{index}",
            )
        )
    return ProjectHoodInventory(owner, "proj", tuple(runs))


def _exact_threshold_delta(
    target: ProjectTarget,
    repo: Path,
    owner: AgentOwnerIdentity,
    *,
    hood: str = "foo",
) -> tuple[int, int]:
    """Measure serialized bytes for base oversize inventory and compute delta to 4 MiB."""

    base_inv = _oversize_inventory(owner, hood=hood, extra_subject_bytes=0)
    payload, _ = plan_hoods(target, repo, base_inv, (hood,), owner)
    snap_len = len(payload[snapshot_path(owner, hood)])
    return snap_len, MAX_JSON_BYTES - snap_len


def test_limits_unchanged_and_write_guard_exact_boundary() -> None:
    assert MAX_JSON_BYTES == 4 * 1024 * 1024
    assert MAX_SNAPSHOT_READ_BYTES == 16 * 1024 * 1024
    assert MAX_MANIFEST_JSON_BYTES == 16 * 1024 * 1024
    assert MAX_MANIFEST_HOODS == 16_384
    assert MAX_RUNS == 4_096
    assert MAX_CONTAINERS == 2_048
    assert MAX_RELATIONSHIPS == 16_384
    assert MAX_FILES == 32_768
    assert MAX_PAYLOAD_BYTES == 128 * 1024 * 1024

    check_snapshot_write_size("foo", b"x" * MAX_JSON_BYTES)
    with pytest.raises(AgentsSyncFormatError) as exc_info:
        check_snapshot_write_size("foo", b"x" * (MAX_JSON_BYTES + 1))
    message = str(exc_info.value)
    assert "foo" in message
    assert "exceeds the byte limit" in message
    assert str(MAX_JSON_BYTES + 1) in message
    assert str(MAX_JSON_BYTES) in message
    assert classify_publication_error(message) == "manifest_mismatch"


def test_planners_digest_repair_and_state_repair_enforce_4mib_write_guard(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    _base_len, delta = _exact_threshold_delta(target, repo, OWNER, hood="foo")
    assert -1000 < delta < 1000

    # 1. Both planners: in-limit control succeeds; +1 byte over 4 MiB fails cleanly.
    in_limit_inv = _oversize_inventory(OWNER, hood="foo", extra_subject_bytes=delta)
    over_limit_inv = _oversize_inventory(
        OWNER, hood="foo", extra_subject_bytes=delta + 1
    )

    full_ok, _ = plan_hoods(target, repo, in_limit_inv, ("foo",), OWNER)
    assert len(full_ok[snapshot_path(OWNER, "foo")]) == MAX_JSON_BYTES
    targeted_ok, _ = plan_targeted_hoods(target, repo, in_limit_inv, ("foo",), OWNER)
    assert len(targeted_ok[snapshot_path(OWNER, "foo")]) == MAX_JSON_BYTES

    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        plan_hoods(target, repo, over_limit_inv, ("foo",), OWNER)
    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        plan_targeted_hoods(target, repo, over_limit_inv, ("foo",), OWNER)
    assert not (repo / snapshot_path(OWNER, "foo")).exists()
    assert not (repo / owner_manifest_path(OWNER)).exists()

    # 2. Seed an in-limit near-boundary snapshot on disk for digest & state repair.
    near_inv = _oversize_inventory(OWNER, hood="foo", extra_subject_bytes=delta - 4)
    small_inv = ProjectHoodInventory(
        OWNER,
        "proj",
        (*near_inv.runs, _run("bar.job", "99", state="active", commit=True)),
    )
    reconcile_agent_hoods(target, repo, identity=_identity(), inventory=small_inv)
    foo_snap_path = repo / snapshot_path(OWNER, "foo")
    foo_snap_before = foo_snap_path.read_bytes()
    assert MAX_JSON_BYTES - 10 <= len(foo_snap_before) <= MAX_JSON_BYTES

    # Digest repair: growing chat.md size_bytes digits pushes repaired snapshot past 4 MiB.
    chat_path = repo / "agents" / "alice.athena.foo.w0" / "chat.md"
    orig_chat = chat_path.read_bytes()
    chat_path.write_bytes(b"z" * 100_000)
    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        repair_owner_hood_digests(target, repo, OWNER)
    assert foo_snap_path.read_bytes() == foo_snap_before
    # In-limit digest repair control (same digit count) succeeds.
    chat_path.write_bytes(b"y" * len(orig_chat))
    repair_payload, resigned = repair_owner_hood_digests(target, repo, OWNER)
    assert (
        resigned and len(repair_payload[snapshot_path(OWNER, "foo")]) <= MAX_JSON_BYTES
    )
    # Restore original chat bytes for state repair test.
    chat_path.write_bytes(orig_chat)

    # 3. State repair: active -> completed adds finished_at timestamp, crossing 4 MiB.
    # Use a fresh repo so previous completed foo snapshot state isn't preserved on disk.
    state_root = tmp_path / "state"
    state_root.mkdir()
    state_target = _target(state_root)
    state_repo = state_target.sidecar_path
    state_repo.mkdir()
    active_foo_runs = list(
        _oversize_inventory(OWNER, hood="foo", extra_subject_bytes=0).runs
    )
    r0 = active_foo_runs[0]
    active_foo_runs[0] = InventoryRun(
        r0.source_run_id,
        r0.local_name,
        r0.global_name,
        "active",
        r0.started_at,
        None,
        None,
        r0.metadata,
        r0.commits,
        r0.prompt_bytes,
        r0.chat_bytes,
        None,
        None,
        (),
        r0.timestamp,
    )
    active_base_inv = ProjectHoodInventory(OWNER, "proj", tuple(active_foo_runs))
    active_base_payload, _ = plan_hoods(
        state_target, state_repo, active_base_inv, ("foo",), OWNER
    )
    active_delta = MAX_JSON_BYTES - len(
        active_base_payload[snapshot_path(OWNER, "foo")]
    )
    r4 = active_foo_runs[4]
    active_foo_runs[4] = InventoryRun(
        r4.source_run_id,
        r4.local_name,
        r4.global_name,
        r4.state,
        r4.started_at,
        r4.finished_at,
        r4.dismissed_at,
        r4.metadata,
        (
            CommitRecord(
                r4.commits[0].sha,
                "a" * (len(r4.commits[0].subject) + active_delta - 10),
                5,
            ),
        ),
        r4.prompt_bytes,
        r4.chat_bytes,
        None,
        None,
        (),
        r4.timestamp,
    )
    active_inv = ProjectHoodInventory(
        OWNER,
        "proj",
        (*active_foo_runs, _run("bar.job", "99", state="active", commit=True)),
    )
    reconcile_agent_hoods(
        state_target, state_repo, identity=_identity(), inventory=active_inv
    )
    active_snap_target = state_repo / snapshot_path(OWNER, "foo")
    assert MAX_JSON_BYTES - 16 <= len(active_snap_target.read_bytes()) <= MAX_JSON_BYTES

    snap_foo = read_hood_snapshot(active_snap_target)
    snap_bar = read_hood_snapshot(state_repo / snapshot_path(OWNER, "bar"))
    foo_r0 = snap_foo.runs[0]
    bar_r0 = snap_bar.runs[0]
    resolved = ResolvedWindow(
        changed={
            ("foo", foo_r0.source_run_id): StateRepairAffected(
                "foo", foo_r0.source_run_id, foo_r0.global_name, "completed"
            ),
            ("bar", bar_r0.source_run_id): StateRepairAffected(
                "bar", bar_r0.source_run_id, bar_r0.global_name, "completed"
            ),
        },
        pending={
            ("foo", foo_r0.source_run_id): (
                foo_r0,
                foo_r0.started_at,
                "2026-07-23T12:01:00+00:00",
            ),
            ("bar", bar_r0.source_run_id): (
                bar_r0,
                bar_r0.started_at,
                "2026-07-23T12:01:00+00:00",
            ),
        },
    )
    state_payload, updated, _wh, _wh_d, failed, diags, _budget = plan_state_payload(
        state_target,
        OWNER,
        resolved,
        deadline=1e18,
        hood_snapshots={"foo": snap_foo, "bar": snap_bar},
    )
    assert failed == 1
    assert any("foo" in d and "exceeds the byte limit" in d for d in diags)
    assert snapshot_path(OWNER, "foo") not in state_payload
    assert f"agents/{foo_r0.global_name}/state.json" not in state_payload
    assert ("foo", foo_r0.source_run_id) not in updated
    # Sibling hood bar still repairs cleanly!
    assert ("bar", bar_r0.source_run_id) in updated
    assert snapshot_path(OWNER, "bar") in state_payload
    assert f"agents/{bar_r0.global_name}/state.json" in state_payload
