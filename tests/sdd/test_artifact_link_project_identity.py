"""Reading a renamed project's link state, and refusing everyone else's."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.core.paths import sase_projects_dir
from sase.sdd._artifact_link_cutover_state import (
    artifact_link_cutover_marker_path,
    read_artifact_link_cutover_marker,
)
from sase.sdd._artifact_link_event_quarantine import (
    persist_artifact_link_quarantine_record,
)
from sase.sdd._artifact_link_event_store import (
    ArtifactLinkEventStoreAdapter,
    reduce_artifact_link_event_inputs,
)
from sase.sdd._artifact_link_outbox_parked import (
    append_artifact_link_parked_entries,
    inspect_artifact_link_parked,
    parked_entry_from_outbox,
)
from sase.sdd._artifact_link_project_identity import (
    resolve_artifact_link_project_identity,
)
from sase.sdd._artifact_link_snapshot_memo import artifact_link_snapshot_memo
from sase.sdd.artifact_link_outbox import (
    inspect_artifact_link_outbox,
    read_artifact_link_outbox_entries,
)
from sase.sdd.artifact_link_store import ArtifactLinkStore
from sase.core.rust import require_rust_binding
from tests.sdd._artifact_link_event_store_test_helpers import write_event
from tests.sdd._artifact_link_rename_helpers import (
    CURRENT,
    FORMER,
    THIRD,
    confirm_locally,
    edges,
    plain_store,
    put_event,
    queue_event,
    record_bytes,
    register_project,
    remove_event,
    write_local_event,
    write_record,
)
from tests.sdd._artifact_link_store_helpers import write_imported_cutover_marker

LINK = ("plan:202608/a.md", "implements", "plan:202608/b.md")
LOCAL = put_event(
    "c" * 32, source="agent:reader", relation="related", target="agent:planner"
)
PENDING = put_event("d" * 32, target="plan:202608/pending.md")


def _adopt(store: ArtifactLinkStore) -> None:
    for root in store.sidecar_roots.values():
        write_record(root)


def _snapshot(store: ArtifactLinkStore, **kwargs: object):  # type: ignore[no-untyped-def]
    return ArtifactLinkEventStoreAdapter(
        store.project_key, store.sidecar_roots
    ).snapshot(strict=False, **kwargs)  # type: ignore[arg-type]


def _local_keys(store: ArtifactLinkStore) -> tuple[str, ...]:
    return resolve_artifact_link_project_identity(
        store.project_key, store.sidecar_roots
    ).local_former_keys


def test_unrecorded_key_is_one_grouped_problem_that_names_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    for operation in ("a" * 32, "b" * 32):
        write_event(store.sidecar_roots["plan"], put_event(operation))

    snapshot = _snapshot(store)

    [finding] = snapshot.validation_findings
    assert finding.kind == "project-mismatch"
    assert "2 event(s)" in finding.message
    assert f"adopt-project {FORMER}`" in finding.message
    assert snapshot.rows == ()
    with pytest.raises(RuntimeError, match="adopt-project"):
        snapshot.assert_healthy()


def test_recorded_key_is_read_and_a_third_key_still_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    plans = store.sidecar_roots["plan"]
    path = write_event(plans, put_event("a" * 32))
    original = path.read_bytes()
    _adopt(store)

    snapshot = _snapshot(store)
    assert snapshot.healthy
    assert edges(snapshot.rows) == {LINK}
    assert snapshot.durable_events[0]["created_by"] == "agent:event.athena.worker"
    assert edges(store.load_durable_rows()) == {LINK}
    assert path.read_bytes() == original

    write_event(plans, put_event("b" * 32, THIRD))
    [finding] = _snapshot(store).validation_findings
    assert THIRD in finding.message


def test_record_covers_only_its_own_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    write_record(store.sidecar_roots["plan"])
    write_event(store.sidecar_roots["research"], put_event("a" * 32))

    assert [f.kind for f in _snapshot(store).validation_findings] == [
        "project-mismatch"
    ]


@pytest.mark.parametrize("fault", ["foreign", "malformed", "symlink"])
def test_unusable_record_is_a_blocking_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    _adopt(store)
    confirm_locally()
    write_local_event(LOCAL)
    plans = store.sidecar_roots["plan"]
    if fault == "foreign":
        write_record(plans, record_bytes(FORMER, THIRD))
    elif fault == "malformed":
        write_record(plans, b"{}\n")
    else:
        path = write_record(plans)
        target = tmp_path / "elsewhere.json"
        path.rename(target)
        path.symlink_to(target)
    write_event(plans, put_event("a" * 32))

    snapshot = _snapshot(store)

    assert {f.kind for f in snapshot.validation_findings} == {
        "invalid-project-identity",
        "project-mismatch",
    }
    assert not snapshot.healthy
    assert _local_keys(store) == ()


@pytest.mark.parametrize("renamed_first", [True, False])
def test_projects_sharing_one_memo_never_share_a_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, renamed_first: bool
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    write_event(store.sidecar_roots["plan"], put_event("a" * 32))
    _adopt(store)
    other = ArtifactLinkStore(THIRD, store.sidecar_roots)
    order = (store, other) if renamed_first else (other, store)

    with artifact_link_snapshot_memo():
        healthy = {item.project_key: _snapshot(item).healthy for item in order * 2}

    assert healthy == {CURRENT: True, THIRD: False}


def test_former_private_state_needs_record_confirmation_and_disabled_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    write_local_event(LOCAL)
    queue_event(PENDING)

    confirm_locally()
    assert _local_keys(store) == ()  # a local confirmation alone
    write_record(store.sidecar_roots["plan"])
    assert _local_keys(store) == ()  # one sidecar of two
    _adopt(store)
    assert _local_keys(store) == (FORMER,)
    snapshot = _snapshot(store)
    assert snapshot.healthy
    assert snapshot.durable_event_count == snapshot.pending_event_count == 1

    register_project(FORMER, "enabled", tmp_path / "old-ws")
    snapshot = _snapshot(store)
    assert snapshot.candidates == ()
    assert snapshot.healthy
    assert "enabled" in snapshot.former_project_diagnostics[0]


def test_pulled_record_alone_gives_no_local_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    write_local_event(LOCAL)
    _adopt(store)

    snapshot = _snapshot(store)

    assert snapshot.candidates == ()
    assert "not confirmed" in snapshot.former_project_diagnostics[0]


def test_failed_registry_lookup_gives_no_local_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    write_local_event(LOCAL)
    _adopt(store)
    confirm_locally()

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("registry offline")

    monkeypatch.setattr(
        "sase.core.project_lifecycle_facade.list_project_records", _fail
    )
    snapshot = _snapshot(store)

    assert snapshot.candidates == ()
    assert "registry offline" in snapshot.former_project_diagnostics[0]


def test_symlinked_former_state_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    _adopt(store)
    confirm_locally()
    write_local_event(LOCAL)
    events = sase_projects_dir() / FORMER / "link-events" / "v1"
    moved = tmp_path / "moved"
    events.rename(moved)
    events.symlink_to(moved)

    assert _local_keys(store) == ()


def test_missing_former_directories_are_skipped_and_never_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    _adopt(store)
    confirm_locally()
    before = sorted((sase_projects_dir() / FORMER).rglob("*"))

    assert _snapshot(store).former_project_diagnostics == ()
    assert sorted((sase_projects_dir() / FORMER).rglob("*")) == before


def test_links_change_across_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    plans = store.sidecar_roots["plan"]
    _adopt(store)
    write_event(plans, put_event("a" * 32, description="old words"))

    write_event(
        plans,
        put_event("b" * 32, CURRENT, description="new words", observed=("a" * 32,)),
    )
    [row] = _snapshot(store).rows
    assert row["description"] == "new words"

    write_event(plans, remove_event("e" * 32, CURRENT, observed=("a" * 32, "b" * 32)))
    snapshot = _snapshot(store)
    assert snapshot.healthy
    assert snapshot.rows == ()


def test_queues_merge_ages_exclusions_and_parked_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    _adopt(store)
    confirm_locally()
    queue_event(PENDING, now=100.0)
    queue_event(put_event("e" * 32, CURRENT, target="plan:202608/own.md"), now=190.0)
    [former] = read_artifact_link_outbox_entries(FORMER)

    stats = _snapshot(store, now=200.0).pending_stats
    assert (stats.count, stats.oldest_age_seconds) == (2, 100.0)
    excluded = _snapshot(store, exclude_pending_event_ids=("d" * 32,))
    assert [event["project_key"] for event in excluded.pending_events] == [CURRENT]

    append_artifact_link_parked_entries(
        FORMER, [parked_entry_from_outbox(former, reasons=("absent",))]
    )
    assert inspect_artifact_link_parked(CURRENT).parked == 0
    assert (
        inspect_artifact_link_parked(CURRENT, former_project_keys=(FORMER,)).parked == 1
    )
    counts = inspect_artifact_link_outbox(CURRENT, former_project_keys=(FORMER,))
    assert (counts.queued, counts.parked) == (2, 1)


def test_quarantine_record_is_read_under_an_accepted_key_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    plans = store.sidecar_roots["plan"]
    pair = (put_event("a" * 32), put_event("a" * 32, target="plan:202608/z.md"))
    [finding] = reduce_artifact_link_event_inputs(
        durable_events=pair
    ).quarantine_findings
    persist_artifact_link_quarantine_record(
        plans,
        finding,
        rejected_canonical_json=str(
            require_rust_binding("artifact_link_event_canonical_json")(
                finding.rejected_event
            )
        ),
    )

    assert [f.kind for f in _snapshot(store).validation_findings] == [
        "invalid-quarantine"
    ]
    _adopt(store)
    snapshot = _snapshot(store)
    assert snapshot.healthy
    assert len(snapshot.quarantine_findings) == 1


def test_completed_cutover_marker_survives_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = plain_store(tmp_path, monkeypatch)
    plans = store.sidecar_roots["plan"]
    write_imported_cutover_marker(ArtifactLinkStore(FORMER, store.sidecar_roots))
    original = artifact_link_cutover_marker_path(plans).read_bytes()

    with pytest.raises(RuntimeError, match="project mismatch"):
        read_artifact_link_cutover_marker(plans, expected_project_key=CURRENT)
    _adopt(store)
    marker = read_artifact_link_cutover_marker(plans, expected_project_key=CURRENT)

    assert marker is not None
    assert marker.project_key == FORMER
    assert artifact_link_cutover_marker_path(plans).read_bytes() == original


def test_adoption_refuses_a_record_for_another_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.sdd._artifact_link_project_identity import adopted_project_identity

    foreign = adopted_project_identity(THIRD, FORMER, None)[0]
    with pytest.raises(RuntimeError, match="names unrelated project"):
        adopted_project_identity(CURRENT, FORMER, foreign)
