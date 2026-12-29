"""Draining, replaying and fingerprinting what a former project key left behind."""

from __future__ import annotations

from io import StringIO
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from sase.artifact_links.derive import DerivedLinkCandidate
from sase.bead.model import IssueType
from sase.bead.project import BeadProject
from sase.core.paths import sase_projects_dir
from sase.sdd._artifact_link_event_canonical import (
    canonical_artifact_link_event_object,
)
from sase.sdd._artifact_link_event_local_store import artifact_link_local_event_root
from sase.sdd._artifact_link_incremental import reconcile_input_fingerprint
from sase.sdd._artifact_link_outbox_drain_support import AgentTerminalTimes
from sase.sdd._artifact_link_outbox_parked import (
    append_artifact_link_parked_entries,
    parked_entry_from_outbox,
    read_artifact_link_parked_entries,
)
from sase.sdd._artifact_link_renames import (
    _alias_operation_id,
    _ArtifactLinkRename,
    _queue_alias_events,
)
from sase.sdd.artifact_link_derivation import (
    _derived_operation_id,
    persist_derived_link_candidates,
)
from sase.sdd.artifact_link_event_publisher import (
    artifact_link_derived_producer_id,
    publish_artifact_link_events,
)
from sase.sdd.artifact_link_import_indexes import import_artifact_link_indexes
from sase.sdd.artifact_link_outbox import (
    drain_artifact_link_outbox,
    read_artifact_link_outbox_entries,
)
from sase.sdd.artifact_link_release_evidence import (
    record_artifact_link_release_evidence,
)
from sase.sdd.artifact_link_store import ArtifactLinkStore
import sase.scripts._artifact_link_backfill_jobs as jobs
from sase.scripts._artifact_link_backfill_schedule import BackfillSchedule
from tests._axe_chop_artifact_link_backfill_helpers import _runtime_with_logs
from tests.sdd._artifact_link_event_store_test_helpers import write_event
from tests.sdd._artifact_link_rename_helpers import (
    A,
    B,
    CURRENT,
    FORMER,
    adopted_clones,
    confirm_locally,
    plain_store,
    put_event,
    queue_event,
    register_project,
    write_local_event,
    write_record,
)
from tests.sdd_store._helpers import commit_all, git

AGENT = "event.athena.worker"
DOCUMENT = put_event("a" * 32)
OWNERLESS = put_event(
    "b" * 32, source="agent:reader", relation="related", target="agent:planner"
)


def _drain(store: ArtifactLinkStore, **kwargs: object):  # type: ignore[no-untyped-def]
    kwargs.setdefault("drop_stale_terminal", False)
    kwargs.setdefault("push_after_commit", True)
    return drain_artifact_link_outbox(
        store=store,
        former_project_key=FORMER,
        **kwargs,  # type: ignore[arg-type]
    )


def _evidence(key: str) -> None:
    record_artifact_link_release_evidence(
        project_key=key, run_id="run-1", agent_id=AGENT, qualifying_repo_ids=("/r",)
    )


def test_former_queue_publishes_original_events_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    queue_event(DOCUMENT)
    queue_event(OWNERLESS)
    _evidence(FORMER)

    report = _drain(clones.store)

    assert (report.drained, report.retained, report.blocked) == (2, 0, False)
    assert read_artifact_link_outbox_entries(FORMER) == ()
    document = canonical_artifact_link_event_object(DOCUMENT)
    ownerless = canonical_artifact_link_event_object(OWNERLESS)
    assert document.relative_path.as_posix() in clones.remote_paths("plans")
    assert document.relative_path.as_posix() not in clones.remote_paths("research")
    stored = clones.store.sidecar_roots["plan"] / document.relative_path
    assert stored.read_bytes() == document.payload
    former_root = artifact_link_local_event_root(FORMER)
    assert (former_root / ownerless.relative_path).read_bytes() == ownerless.payload
    assert not (
        artifact_link_local_event_root(CURRENT) / ownerless.relative_path
    ).exists()

    head = git(["rev-parse", "main"], clones.remotes["plans"]).stdout
    assert _drain(clones.store).drained == 0
    assert git(["rev-parse", "main"], clones.remotes["plans"]).stdout == head


def test_evidence_counts_only_under_the_queue_s_own_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    queue_event(DOCUMENT)
    queue_event(put_event("c" * 32, origin="derived"), agent="machine")
    _evidence(CURRENT)

    report = _drain(clones.store)

    assert report.drained == 1  # only the trusted machine producer's row
    [kept] = read_artifact_link_outbox_entries(FORMER)
    assert kept.id == "a" * 32


def test_former_queue_waits_for_a_published_adoption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch, publish=False)
    queue_event(DOCUMENT)
    _evidence(FORMER)

    report = _drain(clones.store)

    assert report.blocked
    assert "published adoption" in report.skip_diagnostics[0]
    assert len(read_artifact_link_outbox_entries(FORMER)) == 1
    with pytest.raises(RuntimeError, match="published adoption"):
        publish_artifact_link_events(clones.store, (DOCUMENT,))
    assert not (clones.store.sidecar_roots["plan"] / "link-events" / "v1").exists()


def test_publisher_refuses_an_unadopted_key_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)

    with pytest.raises(RuntimeError, match="adopt-project"):
        publish_artifact_link_events(store, (DOCUMENT, OWNERLESS))

    assert not (store.sidecar_roots["plan"] / "link-events").exists()
    assert not (artifact_link_local_event_root(FORMER) / "link-events").exists()


def test_deadline_defers_the_former_queue_and_a_retry_finishes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    queue_event(DOCUMENT)
    _evidence(FORMER)

    assert _drain(clones.store, deadline=time.monotonic() - 1).deferred
    assert len(read_artifact_link_outbox_entries(FORMER)) == 1
    assert _drain(clones.store).drained == 1


def test_stale_rows_drop_from_the_former_queue_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    queue_event(DOCUMENT, now=1.0)
    queue_event(put_event("d" * 32, CURRENT), now=1.0)
    times = AgentTerminalTimes()
    monkeypatch.setattr(
        times, "finished_times", lambda names: dict.fromkeys(names, 2.0)
    )
    times.ok = True

    report = _drain(clones.store, drop_stale_terminal=True, terminal_times=times)

    assert (report.dropped, report.stale_checked) == (1, True)
    assert read_artifact_link_outbox_entries(FORMER) == ()
    assert len(read_artifact_link_outbox_entries(CURRENT)) == 1


def test_parked_entries_park_and_return_under_the_former_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    with BeadProject.init(tmp_path / "beads") as project:
        kept = project.create("Kept", IssueType.PLAN)
        gone = project.create("Gone", IssueType.PLAN)
        project.remove(gone.id)
        store = ArtifactLinkStore(
            CURRENT, clones.store.sidecar_roots, beads_dir=project.beads_dir
        )
        queue_event(
            put_event("e" * 32, target=f"bead:{gone.id}", origin="derived"),
            agent="machine",
        )
        assert _drain(store).parked_new == 1
        assert [p.entry.id for p in read_artifact_link_parked_entries(FORMER)] == [
            "e" * 32
        ]
        assert read_artifact_link_parked_entries(CURRENT) == ()

        queue_event(
            put_event("f" * 32, target=f"bead:{kept.id}", origin="derived"),
            agent="machine",
        )
        [entry] = read_artifact_link_outbox_entries(FORMER)
        append_artifact_link_parked_entries(
            FORMER, [parked_entry_from_outbox(entry, reasons=("absent",), now=1.0)]
        )
        report = _drain(store)

    assert report.drained == 1
    assert [p.entry.id for p in read_artifact_link_parked_entries(FORMER)] == ["e" * 32]


def _derived(target: str = B) -> DerivedLinkCandidate:
    return DerivedLinkCandidate(
        source_ref=A,
        relation="implements",
        target_ref=target,
        description="derived",
        origin="derived",
    )


def _derived_id(key: str) -> str:
    return _derived_operation_id(
        {
            "source_ref": A,
            "relation": "implements",
            "target_ref": B,
            "description": "derived",
            "origin": "derived",
        },
        key,
    )


@pytest.mark.parametrize("held", ["durable", "queued", "parked"])
def test_a_derived_fact_is_not_recorded_again_under_the_new_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    event = put_event(
        _derived_id(FORMER),
        description="derived",
        origin="derived",
        created_by=artifact_link_derived_producer_id(),
    )
    if held == "durable":
        write_event(clones.store.sidecar_roots["plan"], event)
    else:
        queue_event(event)
    if held == "parked":
        [entry] = read_artifact_link_outbox_entries(FORMER)
        append_artifact_link_parked_entries(
            FORMER, [parked_entry_from_outbox(entry, reasons=("absent",))]
        )
        (sase_projects_dir() / FORMER / "artifact-link-outbox.jsonl").unlink()

    persist_derived_link_candidates(clones.store, (_derived(),), created_by="sase")

    assert read_artifact_link_outbox_entries(CURRENT) == ()
    snapshot = clones.store.artifact_link_event_snapshot(strict=False)
    assert {e["project_key"] for e in snapshot.durable_events} <= {FORMER}


def test_a_new_derived_fact_is_written_under_the_current_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)

    outcome = persist_derived_link_candidates(
        clones.store, (_derived(),), created_by="sase"
    )

    assert outcome.persisted == 1
    [event] = clones.store.artifact_link_event_snapshot().durable_events
    assert (event["project_key"], event["operation_id"]) == (
        CURRENT,
        _derived_id(CURRENT),
    )


def test_an_alias_is_not_recorded_again_under_the_new_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    rename = _ArtifactLinkRename(A, B)
    fresh = _ArtifactLinkRename(A, "plan:202608/c.md")
    queue_event(put_event(_alias_operation_id(rename, FORMER)))

    assert _queue_alias_events(clones.store, (rename,)) == (1, ())
    assert read_artifact_link_outbox_entries(CURRENT) == ()
    assert _queue_alias_events(clones.store, (fresh,)) == (1, ())
    assert len(read_artifact_link_outbox_entries(CURRENT)) == 1


def test_former_inputs_change_the_reconcile_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    beads = tmp_path / "beads"
    beads.mkdir()
    store = ArtifactLinkStore(CURRENT, store.sidecar_roots, beads_dir=beads)
    monkeypatch.setattr(
        ArtifactLinkStore, "_iter_reconciliation_stores", lambda self: iter((self,))
    )
    monkeypatch.setattr(
        ArtifactLinkStore, "_legacy_indexes_imported", lambda self: True
    )
    for root in store.sidecar_roots.values():
        write_record(root)
    write_local_event(OWNERLESS)
    seen = [reconcile_input_fingerprint(store)]
    steps = (
        confirm_locally,
        lambda: queue_event(DOCUMENT),
        lambda: write_local_event(
            put_event("9" * 32, source="agent:x", relation="related", target="agent:y")
        ),
        lambda: register_project(FORMER, "enabled", tmp_path / "old-ws"),
    )
    for step in steps:
        step()
        seen.append(reconcile_input_fingerprint(store))

    assert None not in seen
    # Re-enabling the former project returns to the first, unconfirmed inputs.
    assert len(set(seen)) == len(seen) - 1
    assert seen[-1] == seen[0]


def test_a_repeated_import_keeps_the_former_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    roots = clones.store.sidecar_roots
    for root in roots.values():
        (root / "link-events" / "PROJECT.json").unlink()
        commit_all(root, "before the rename")
    first = import_artifact_link_indexes(
        ArtifactLinkStore(FORMER, roots), apply=True, push_after_commit=False
    )
    for root in roots.values():
        write_record(root)
        commit_all(root, "after the rename")
    heads = [git(["rev-parse", "HEAD"], root).stdout for root in roots.values()]

    preview = import_artifact_link_indexes(clones.store)
    again = import_artifact_link_indexes(
        clones.store, apply=True, push_after_commit=False
    )

    assert preview.already_imported and again.already_imported
    assert again.plan.import_id == first.plan.import_id
    assert again.plan.baseline_event == first.plan.baseline_event
    assert [git(["rev-parse", "HEAD"], root).stdout for root in roots.values()] == heads


def _run_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ArtifactLinkStore,
    reports: dict[str | None, dict[str, object]],
) -> tuple[tuple[bool, bool], list[str | None], BackfillSchedule, StringIO, object]:
    calls: list[str | None] = []

    def _fake_drain(**kwargs: object) -> SimpleNamespace:
        key = kwargs.get("former_project_key")
        assert key is None or isinstance(key, str)
        calls.append(key)
        fields = {
            "drained": 1,
            "dropped": 0,
            "stale_checked": True,
            "phase_seconds": (),
        }
        return SimpleNamespace(**(fields | reports.get(key, {})))

    monkeypatch.setattr(jobs, "drain_artifact_link_outbox", _fake_drain)
    runtime, stdout, _stderr = _runtime_with_logs(tmp_path)
    schedule = BackfillSchedule()
    totals = jobs.BackfillTotals()
    result = jobs._drain_project(
        CURRENT,
        store,
        schedule=schedule,
        totals=totals,
        chop_deadline=time.monotonic() + 60,
        runtime=runtime,
        terminal_times=AgentTerminalTimes(),
    )
    return result, calls, schedule, stdout, totals


@pytest.mark.parametrize(
    ("reports", "expected_calls", "deferred", "stale_done"),
    [
        ({}, [None, FORMER], False, True),
        ({None: {"deferred": True, "stale_checked": False}}, [None], True, False),
        (
            {FORMER: {"deferred": True, "stale_checked": False}},
            [None, FORMER],
            True,
            False,
        ),
        (
            {
                FORMER: {
                    "blocked": True,
                    "stale_checked": False,
                    "skip_diagnostics": ("waits",),
                }
            },
            [None, FORMER],
            False,
            False,
        ),
    ],
)
def test_hourly_job_drains_own_then_former_queue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reports: dict[str | None, dict[str, object]],
    expected_calls: list[str | None],
    deferred: bool,
    stale_done: bool,
) -> None:
    clones = adopted_clones(tmp_path, monkeypatch)
    queue_event(DOCUMENT)

    result, calls, schedule, stdout, totals = _run_job(
        tmp_path, monkeypatch, clones.store, reports
    )

    assert calls == expected_calls
    assert result[0] is deferred
    assert (CURRENT in schedule.stale_checked_at) is stale_done
    assert (f"former queue {FORMER}" in stdout.getvalue()) is (FORMER in calls)
    if any(report.get("blocked") for report in reports.values()):
        assert result == (False, False)
        assert any("waits" in item for item in totals.warnings)  # type: ignore[attr-defined]
