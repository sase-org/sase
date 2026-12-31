"""Full dismissed-projection syncs against real stores."""

from __future__ import annotations

import pytest

import sase.core.agent_artifact_index_lifecycle as lifecycle
from sase.ace.dismissed_agents import add_dismissed_agents, remove_dismissed_agents
from sase.core.agent_artifact_index_lifecycle import (
    build_dismissed_agent_projection_inputs,
    sync_dismissed_agent_artifact_index,
    sync_dismissed_agent_artifact_index_report,
)
from sase.core.agent_scan_wire import AgentArtifactIndexUpdateWire

from .helpers import DismissalStores, forbid, identity

A, B, C = "20261201090000", "20261201090100", "20261201090200"


def _seed(stores: DismissalStores) -> None:
    """Three finished agents: *a* is dismissed in JSON, *b* only by a bundle."""
    for name, suffix in (("a", A), ("b", B), ("c", C)):
        stores.add_artifact(name, suffix)
    add_dismissed_agents({identity("a", A)})
    stores.add_bundle("b", B)
    stores.build_index()


def test_projection_inputs_combine_json_and_bundle_identities(
    stores: DismissalStores,
) -> None:
    _seed(stores)

    projection = build_dismissed_agent_projection_inputs()

    assert [(row.cl_name, row.raw_suffix) for row in projection.identities] == [
        ("a", A),
        ("b", B),
    ]
    assert projection.bundle_identities_known
    assert projection.dismissed_agents_signature is not None
    assert projection.dismissed_bundle_index_signature is not None


def test_full_sync_hides_both_sources_and_records_a_verified_baseline(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)

    first = stores.full_sync()

    assert first.synced and first.changed
    assert stores.visible() == {C}
    assert stores.state().baseline_ready
    proof = stores.proof()
    assert proof is not None and proof["verified"] is True

    forbid(monkeypatch, "verify_dismissed_bundle_source")
    second = stores.full_sync()
    assert second.synced and not second.changed


def test_full_sync_reads_the_file_instead_of_a_queued_snapshot(
    stores: DismissalStores,
) -> None:
    _seed(stores)
    queued = {identity("a", A)}
    remove_dismissed_agents(queued)
    add_dismissed_agents({identity("c", C)})

    assert stores.full_sync(dismissed=queued).synced

    assert stores.visible() == {A}


def test_quick_sync_keeps_bundle_rows_and_never_reads_the_archive(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    assert stores.full_sync().synced
    forbid(monkeypatch, "verify_dismissed_bundle_source")

    # ``added=`` callers pass a full set, and it can also carry removals.
    remove_dismissed_agents({identity("a", A)})
    assert stores.quick_sync(add_dismissed_agents({identity("c", C)}))

    assert stores.visible() == {A}
    assert stores.state().baseline_ready
    # No bundle changed, so the earlier archive check still counts.
    assert stores.full_sync().synced


def test_quick_sync_after_a_new_bundle_leaves_the_archive_check_pending(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    assert stores.full_sync().synced
    stores.add_bundle("c", C)
    checks: list[int] = []
    verify = lifecycle.verify_dismissed_bundle_source

    def counted() -> object:
        checks.append(1)
        return verify()

    monkeypatch.setattr(lifecycle, "verify_dismissed_bundle_source", counted)

    assert stores.quick_sync(add_dismissed_agents({identity("c", C)}))
    assert checks == []
    proof = stores.proof()
    assert proof is not None and proof["verified"] is False
    assert stores.full_sync().synced
    assert checks == [1]


def test_quick_sync_on_a_new_index_does_not_establish_a_baseline(
    stores: DismissalStores,
) -> None:
    _seed(stores)

    assert stores.quick_sync({identity("a", A)})

    assert not stores.state().baseline_ready


def test_damaged_dismissed_file_fails_the_sync_and_keeps_the_rows(
    stores: DismissalStores,
) -> None:
    _seed(stores)
    assert stores.full_sync().synced
    stores.dismissed_file.write_text("[[")

    assert not stores.full_sync().synced
    assert not stores.quick_sync({identity("a", A)})

    assert stores.visible() == {C}


def test_unreadable_bundle_index_fails_a_full_sync_and_keeps_the_rows(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    assert stores.full_sync().synced
    monkeypatch.setattr(
        "sase.ace.dismissed_bundle_index.query_summary_identities", lambda _root: None
    )

    assert not stores.full_sync(force=True).synced

    assert stores.visible() == {C}


def test_missing_index_is_not_created(stores: DismissalStores) -> None:
    assert not sync_dismissed_agent_artifact_index(index_path=stores.index)
    assert not stores.cleanup(identity("a", A)).synced
    assert not stores.index.exists()


def test_active_tier_maintenance_marks_fast_path_report_changed(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    assert stores.full_sync().synced
    monkeypatch.setattr(
        lifecycle,
        "terminalize_stale_active_agent_artifact_index_rows",
        lambda index, *_args, **_kwargs: AgentArtifactIndexUpdateWire(
            schema_version=1,
            index_path=str(index),
            projects_root="",
            rows_indexed=3,
            hidden_terminal_rows_retained=4096,
            hidden_terminal_rows_pruned=12,
        ),
    )

    report = sync_dismissed_agent_artifact_index_report(index_path=stores.index)

    assert report.synced and report.changed
    assert report.terminalized_active_rows == 3
    assert report.hidden_terminal_rows_retained == 4096
    assert report.hidden_terminal_rows_pruned == 12


def test_projection_sync_can_skip_active_tier_maintenance(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    forbid(monkeypatch, "terminalize_stale_active_agent_artifact_index_rows")

    report = stores.full_sync()

    assert report.synced and report.changed
    assert report.terminalized_active_rows == 0
