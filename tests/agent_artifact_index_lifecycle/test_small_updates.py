"""Small dismissal updates, and full syncs that race them."""

from __future__ import annotations

import threading

import pytest

import sase.core.agent_artifact_index_lifecycle as lifecycle
from sase.ace.dismissed_agents import add_dismissed_agents

from .helpers import DismissalStores, forbid, identity

ROOT, CHILD = "20261201090000", "20261201090100"
B, C, D = "20261201090200", "20261201090300", "20261201090400"
ROOT_ROW = identity("root", ROOT)


def _seed(stores: DismissalStores) -> None:
    """A two-member session, a bundle-only dismissal, and two other agents."""
    stores.add_artifact("root", ROOT, agent_session="root")
    stores.add_artifact("child", CHILD, agent_session="root", parent_timestamp=ROOT)
    for name, suffix in (("b", B), ("c", C), ("d", D)):
        stores.add_artifact(name, suffix)
    stores.add_bundle("b", B)
    stores.build_index()


def test_two_fast_updates_match_the_full_sync_that_follows(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    assert stores.full_sync().synced
    assert stores.visible() == {ROOT, CHILD, C, D}

    with monkeypatch.context() as patched:
        forbid(patched, "verify_dismissed_bundle_source")
        forbid(patched, "read_dismissed_projection_inputs")
        forbid(patched, "terminalize_stale_active_agent_artifact_index_rows")
        first = stores.cleanup(ROOT_ROW)
        second = stores.cleanup(identity("c", C))

    assert first.synced and first.changed
    assert first.dismissal_agent_session_rows_backfilled == 1
    assert second.synced and second.changed
    before = (stores.visible(), stores.row_count())
    assert before == ({D}, 4)
    # The archive check is pending, but the starting table is still usable.
    assert stores.proof() is None and stores.state().baseline_ready

    final = stores.full_sync()

    assert final.synced and not final.changed
    assert (stores.visible(), stores.row_count()) == before
    proof = stores.proof()
    assert proof is not None and proof["verified"] is True


def test_removal_also_drops_the_backfill_it_justified(stores: DismissalStores) -> None:
    _seed(stores)
    add_dismissed_agents({ROOT_ROW})
    assert stores.full_sync().synced
    assert stores.visible() == {C, D}

    assert stores.wipe(ROOT_ROW).changed

    assert stores.visible() == {ROOT, CHILD, C, D}
    assert not stores.full_sync().changed


@pytest.mark.parametrize("json_only_table", [False, True])
def test_update_without_a_verified_baseline_runs_one_full_sync(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch, json_only_table: bool
) -> None:
    _seed(stores)
    if json_only_table:
        lifecycle.update_agent_artifact_index_dismissals(
            stores.index,
            {
                "operation": "sync",
                "expected_generation": stores.state().generation,
                "identities": [{"agent_type": "run", "cl_name": "d", "raw_suffix": D}],
                "complete": False,
            },
        )

    report = stores.cleanup(identity("c", C))

    assert report.synced and report.changed
    assert stores.visible() == {ROOT, CHILD, D}
    forbid(monkeypatch, "verify_dismissed_bundle_source")
    assert stores.cleanup(ROOT_ROW).synced
    assert stores.visible() == {D}


def test_empty_update_keeps_the_proof(stores: DismissalStores) -> None:
    _seed(stores)
    assert stores.full_sync().synced
    proof = stores.proof()

    report = lifecycle.update_dismissed_agent_artifact_index(index_path=stores.index)

    assert report.synced and not report.changed
    assert proof is not None and stores.proof() == proof


@pytest.mark.parametrize("paused_in", ["archive_check", "after_source_reads"])
@pytest.mark.parametrize("wipe", [False, True])
def test_paused_startup_sync_cannot_undo_a_cleanup_or_a_wipe(
    stores: DismissalStores,
    monkeypatch: pytest.MonkeyPatch,
    wipe: bool,
    paused_in: str,
) -> None:
    _seed(stores)
    if wipe:
        add_dismissed_agents({ROOT_ROW})
    assert stores.full_sync().synced
    # Make the startup sync do real work, with the TUI's own old snapshot.
    snapshot = {ROOT_ROW} if wipe else set()
    add_dismissed_agents({identity("d", D)})

    paused, resume = threading.Event(), threading.Event()
    seam = (
        "verify_dismissed_bundle_source"
        if paused_in == "archive_check"
        else "read_dismissed_projection_inputs"
    )
    original = getattr(lifecycle, seam)
    calls: list[int] = []

    def pause_first_call() -> object:
        result = original()
        calls.append(1)
        if len(calls) == 1:
            paused.set()
            assert resume.wait(30)
        return result

    monkeypatch.setattr(lifecycle, seam, pause_first_call)
    reports: list[lifecycle.DismissedProjectionSyncReport] = []
    startup = threading.Thread(
        target=lambda: reports.append(stores.full_sync(dismissed=snapshot))
    )
    startup.start()
    try:
        assert paused.wait(30)
        # A paused sync holds no lock, so the cleanup or wipe finishes now.
        change = stores.wipe if wipe else stores.cleanup
        assert change(ROOT_ROW).synced
    finally:
        resume.set()
        startup.join(30)

    assert not startup.is_alive()
    assert reports[0].synced
    assert stores.visible() == ({ROOT, CHILD, C} if wipe else {C})
    assert len(calls) == (1 if paused_in == "archive_check" else 2)
    # Whatever it stamped describes the sources as they are now.
    assert not stores.full_sync(force=True).changed


def test_sources_that_never_settle_are_used_without_a_proof(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    ticks = iter(range(1000))
    original = lifecycle.dismissed_projection_source_signatures
    monkeypatch.setattr(
        lifecycle,
        "dismissed_projection_source_signatures",
        lambda: ((next(ticks), 0), original()[1]),
    )

    assert stores.full_sync().synced

    assert stores.visible() == {ROOT, CHILD, C, D}
    assert stores.proof() is None


def test_sync_that_keeps_losing_races_reports_failure(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(stores)
    assert stores.full_sync().synced
    original = lifecycle.read_dismissed_projection_inputs
    rows = iter(range(1000))

    def read_then_lose() -> object:
        inputs = original()
        lifecycle.update_agent_artifact_index_dismissals(
            stores.index,
            {
                "operation": "update",
                "added": [
                    {"agent_type": "run", "cl_name": f"x{next(rows)}", "raw_suffix": C}
                ],
            },
        )
        return inputs

    monkeypatch.setattr(lifecycle, "read_dismissed_projection_inputs", read_then_lose)

    assert not stores.full_sync(force=True).synced
    assert next(rows) == lifecycle._MAX_SYNC_ATTEMPTS
