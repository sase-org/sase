"""Local resolution and failed preflight routing acceptance coverage."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.bead.cross_project import BeadStoreOrigin, BeadStoreSnapshot
from sase.bead.model import IssueType, Status
from sase.bead.project import BeadProject
from tests.test_bead.resolution_test_helpers import isolate_bead_store_resolution
from tests.test_bead._cli_command_routing_acceptance_helpers import (
    arrange_ambiguous_update,
    arrange_last_operand_missing,
    arrange_mixed_shorthand_full_update,
    arrange_mixed_store_update,
    arrange_unavailable_update,
    assert_status,
    install_enabled_snapshots,
    route_enabled_projects,
    run_bead_entry,
    seed_issue,
    snapshot,
    tree_state,
)


def test_public_dispatch_local_full_id_hit_does_not_read_project_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    issue = seed_issue(owner, "Local registry avoidance", IssueType.TASK)
    isolate_bead_store_resolution(monkeypatch, owner, project_name="owner")

    def fail_registry() -> tuple[BeadStoreSnapshot, ...]:
        raise AssertionError("local full-ID hit must not read enabled projects")

    monkeypatch.setattr(
        "sase.bead.operation_context.enabled_project_store_snapshots",
        fail_registry,
    )

    code, _out, err = run_bead_entry(
        ["update", issue.id, "--status", "in_progress"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assert_status(owner, issue.id, Status.IN_PROGRESS)


@pytest.mark.parametrize(
    ("name", "arrange", "argv"),
    [
        (
            "mixed foreign stores",
            lambda tmp_path, monkeypatch: arrange_mixed_store_update(
                tmp_path,
                monkeypatch,
            ),
            lambda data: [
                "update",
                data["first_id"],
                data["second_id"],
                "--status",
                "closed",
            ],
        ),
        (
            "last operand missing",
            lambda tmp_path, monkeypatch: arrange_last_operand_missing(
                tmp_path,
                monkeypatch,
            ),
            lambda data: [
                "update",
                data["valid_id"],
                data["missing_id"],
                "--status",
                "closed",
            ],
        ),
        (
            "exact ambiguity",
            lambda tmp_path, monkeypatch: arrange_ambiguous_update(
                tmp_path,
                monkeypatch,
            ),
            lambda data: ["update", data["ambiguous_id"], "--status", "closed"],
        ),
        (
            "relevant unavailable store",
            lambda tmp_path, monkeypatch: arrange_unavailable_update(
                tmp_path,
                monkeypatch,
            ),
            lambda data: ["update", data["unavailable_id"], "--status", "closed"],
        ),
        (
            "mixed shorthand and full",
            lambda tmp_path, monkeypatch: arrange_mixed_shorthand_full_update(
                tmp_path,
                monkeypatch,
            ),
            lambda data: [
                "update",
                data["local_shorthand"],
                data["foreign_id"],
                "--status",
                "closed",
            ],
        ),
    ],
)
def test_rejected_public_dispatch_preflights_leave_every_store_unchanged(
    name: str,
    arrange: Callable[[Path, pytest.MonkeyPatch], dict[str, Any]],
    argv: Callable[[dict[str, Any]], list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del name
    data = arrange(tmp_path, monkeypatch)
    roots = [Path(root) for root in data["snapshot_roots"]]
    before = {str(root): tree_state(root) for root in roots}

    from sase.core import rust as rust_bindings

    real_require = rust_bindings.require_rust_binding

    def fail_binding(name: str) -> object:
        # Ownership probes (and the ID router) never read the store; they
        # are routing, not execution. Anything else must not run.
        if name in {"bead_probe_target_owner", "bead_route_targets"}:
            return real_require(name)
        raise AssertionError("routing failure must not reach Rust executor")

    monkeypatch.setattr("sase.core.rust.require_rust_binding", fail_binding)

    code, out, err = run_bead_entry(
        argv(data),
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 1
    assert out == ""
    assert data["message"] in err
    assert {str(root): tree_state(root) for root in roots} == before


def test_unrelated_unavailable_store_does_not_block_valid_foreign_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    issue = seed_issue(owner, "Valid despite unrelated outage", IssueType.TASK)
    snapshots = (
        snapshot(owner, issue.id),
        BeadStoreSnapshot(
            origin=BeadStoreOrigin(
                project_key="offline",
                project_label="offline",
                primary_workspace=tmp_path / "offline",
                beads_dir=tmp_path / "offline" / "sdd" / "beads",
            ),
            store_key=str(tmp_path / "offline" / "sdd" / "beads"),
            issue_ids=frozenset(),
            issue_prefix="offline",
            project_refs=frozenset({"offline"}),
            unavailable_reason="permission denied",
        ),
    )
    install_enabled_snapshots(monkeypatch, snapshots)
    monkeypatch.chdir(caller)

    code, _out, err = run_bead_entry(
        ["update", issue.id, "--status", "in_progress"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assert_status(owner, issue.id, Status.IN_PROGRESS)
    assert not (caller / "sdd" / "beads").exists()
