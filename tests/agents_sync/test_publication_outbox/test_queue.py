"""Enqueue, acknowledge, quarantine, terminal, and concurrent-outbox tests."""

from __future__ import annotations

import json
import threading
from dataclasses import replace

from sase.agents_sync.publication_outbox import (
    PUBLICATION_OUTBOX_SCHEMA_VERSION,
    PUBLICATION_SCOPE_LINKED,
    PUBLICATION_SCOPE_REVISION,
    acknowledge_agent_publications,
    clear_quarantined_agent_publications,
    enqueue_agent_publication,
    list_agent_publications,
    park_agent_publications,
    publication_quarantine_diagnostics,
    revive_agent_publications,
    select_and_revive_agent_publications,
    update_agent_publications,
)
from tests.agents_sync.test_publication_outbox._helpers import make_outbox_item


def _concurrent_enqueue(index: int) -> None:
    enqueue_agent_publication(make_outbox_item(revision="f" * 40))
    enqueue_agent_publication(
        make_outbox_item(
            local_agent=f"worker-{index}",
            global_agent=f"alice.athena.worker-{index}",
            revision=f"{index:040x}",
        )
    )


def test_outbox_is_idempotent_updates_digest_and_acknowledges(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    first = enqueue_agent_publication(make_outbox_item())
    repeated = enqueue_agent_publication(make_outbox_item())

    assert first.logical_key == repeated.logical_key
    assert len(list_agent_publications("proj")) == 1

    updated = update_agent_publications(
        "proj",
        (first.logical_key,),
        hood_digest="digest-v2",
        error="push rejected",
        increment_attempts=True,
    )
    assert len(updated) == 1
    assert updated[0].hood_digest == "digest-v2"
    assert updated[0].attempts == 1
    assert updated[0].last_error == "push rejected"
    assert updated[0].id != first.id

    assert acknowledge_agent_publications("proj", (first.logical_key,)) == ()
    assert list_agent_publications("proj") == ()


def test_enqueue_keeps_revision_when_either_side_has_it(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    revision = enqueue_agent_publication(
        make_outbox_item(scope=PUBLICATION_SCOPE_REVISION)
    )
    linked_over_revision = enqueue_agent_publication(
        make_outbox_item(scope=PUBLICATION_SCOPE_LINKED)
    )
    assert linked_over_revision.scope == PUBLICATION_SCOPE_REVISION
    assert linked_over_revision.logical_key == revision.logical_key

    other_key = "b" * 40
    linked = enqueue_agent_publication(
        make_outbox_item(revision=other_key, scope=PUBLICATION_SCOPE_LINKED)
    )
    revision_over_linked = enqueue_agent_publication(
        make_outbox_item(revision=other_key, scope=PUBLICATION_SCOPE_REVISION)
    )
    assert linked.scope == PUBLICATION_SCOPE_LINKED
    assert revision_over_linked.scope == PUBLICATION_SCOPE_REVISION

    third_key = "c" * 40
    first_linked = enqueue_agent_publication(
        make_outbox_item(revision=third_key, scope=PUBLICATION_SCOPE_LINKED)
    )
    second_linked = enqueue_agent_publication(
        make_outbox_item(revision=third_key, scope=PUBLICATION_SCOPE_LINKED)
    )
    assert first_linked.scope == PUBLICATION_SCOPE_LINKED
    assert second_linked.scope == PUBLICATION_SCOPE_LINKED


def test_reenqueue_fills_commit_context_without_resetting_failure_state(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    first = enqueue_agent_publication(make_outbox_item())
    failed = update_agent_publications(
        "proj",
        (first.logical_key,),
        error="sidecar unavailable",
        increment_attempts=True,
        quarantine_threshold=3,
    )[0]

    refreshed = enqueue_agent_publication(
        replace(
            make_outbox_item(),
            commit_cwd="/work/project",
            artifacts_dir="/runs/run-1",
            run_id="run-1",
        )
    )

    assert refreshed.commit_cwd == "/work/project"
    assert refreshed.artifacts_dir == "/runs/run-1"
    assert refreshed.run_id == "run-1"
    assert refreshed.attempts == failed.attempts
    assert refreshed.last_error == failed.last_error
    assert refreshed.quarantined == failed.quarantined


def test_repeated_item_failure_is_quarantined_and_manually_clearable(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    item = enqueue_agent_publication(make_outbox_item())

    update_agent_publications(
        "proj",
        (item.logical_key,),
        error="bad history",
        increment_attempts=True,
        quarantine_threshold=2,
    )
    assert len(list_agent_publications("proj", include_quarantined=False)) == 1

    quarantined = update_agent_publications(
        "proj",
        (item.logical_key,),
        error="bad history",
        increment_attempts=True,
        quarantine_threshold=2,
    )[0]
    assert quarantined.quarantined
    assert quarantined.quarantined_at is not None
    assert quarantined.attempts == 2
    assert (
        list_agent_publications(
            "proj",
            include_quarantined=False,
        )
        == ()
    )

    cleared = clear_quarantined_agent_publications("proj")[0]
    assert not cleared.quarantined
    assert cleared.quarantined_at is None
    assert cleared.attempts == 0
    assert cleared.last_error is None


def test_repeated_terminal_failure_retires_without_quarantining(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    item = enqueue_agent_publication(make_outbox_item())
    error = "hood 'foo' has no publishable runs"

    first = update_agent_publications(
        "proj",
        (item.logical_key,),
        error=error,
        increment_attempts=True,
        quarantine_threshold=2,
        terminal_reason=error,
    )[0]

    assert first.attempts == 1
    assert not first.terminal
    assert first.terminal_reason is None
    assert list_agent_publications("proj", include_quarantined=False) == (first,)

    retired = update_agent_publications(
        "proj",
        (item.logical_key,),
        error=error,
        increment_attempts=True,
        quarantine_threshold=2,
        terminal_reason=error,
    )[0]

    assert retired.attempts == 2
    assert retired.terminal
    assert retired.terminal_reason == error
    assert not retired.quarantined
    assert retired.quarantined_at is None
    assert list_agent_publications("proj", include_quarantined=False) == ()


def test_retry_quarantined_keeps_terminal_retired(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    retired_item = enqueue_agent_publication(make_outbox_item())
    quarantined_item = enqueue_agent_publication(
        make_outbox_item(
            local_agent="bar--code",
            global_agent="alice.athena.bar--code",
            revision="b" * 40,
        )
    )
    terminal_error = "hood 'foo' has no publishable runs"
    for _ in range(2):
        update_agent_publications(
            "proj",
            (retired_item.logical_key,),
            error=terminal_error,
            increment_attempts=True,
            quarantine_threshold=2,
            terminal_reason=terminal_error,
        )
    update_agent_publications(
        "proj",
        (quarantined_item.logical_key,),
        error="malformed history",
        increment_attempts=True,
        quarantine_threshold=1,
    )

    retried = clear_quarantined_agent_publications("proj")
    retired = next(
        item for item in retried if item.logical_key == retired_item.logical_key
    )
    active = next(
        item for item in retried if item.logical_key == quarantined_item.logical_key
    )
    assert retired.terminal and retired.terminal_reason == terminal_error
    assert retired.attempts == 2
    assert not active.quarantined and active.attempts == 0
    assert active.last_error is None

    assert list_agent_publications("proj") == retried


def test_diagnostics_separate_retryable_quarantine_from_retired_requests(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    retired_item = enqueue_agent_publication(make_outbox_item())
    quarantined_item = enqueue_agent_publication(
        make_outbox_item(
            local_agent="bar--code",
            global_agent="alice.athena.bar--code",
            revision="b" * 40,
        )
    )
    terminal_error = "hood 'foo' has no publishable runs"
    for _ in range(2):
        update_agent_publications(
            "proj",
            (retired_item.logical_key,),
            error=terminal_error,
            increment_attempts=True,
            quarantine_threshold=3,
            terminal_reason=terminal_error,
        )
    update_agent_publications(
        "proj",
        (quarantined_item.logical_key,),
        error="malformed history",
        increment_attempts=True,
        quarantine_threshold=1,
    )

    retired_line, quarantined_line = publication_quarantine_diagnostics("proj")

    assert "retired as unpublishable" in retired_line
    assert terminal_error in retired_line
    assert "`sase agent sync --drop-retired` to drop it" in retired_line
    assert "--retry-quarantined" not in retired_line

    assert "quarantined after 1 attempts" in quarantined_line
    assert "`sase agent sync --retry-quarantined` to retry" in quarantined_line
    assert "--drop-retired" not in quarantined_line


def test_two_workers_enqueue_without_lost_or_duplicate_requests(
    tmp_path,
    monkeypatch,
) -> None:
    state_path = str(tmp_path / "state")
    monkeypatch.setenv("SASE_HOME", state_path)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def enqueue(index: int) -> None:
        try:
            barrier.wait(timeout=10)
            _concurrent_enqueue(index)
        except BaseException as exc:  # noqa: BLE001 - re-raised in test thread
            errors.append(exc)

    threads = tuple(
        threading.Thread(target=enqueue, args=(index,), name=f"enqueue-{index}")
        for index in range(2)
    )
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive(), f"{thread.name} did not finish"

    assert not errors
    queued = list_agent_publications("proj")
    assert len(queued) == 3
    assert len({item.logical_key for item in queued}) == 3


def test_legacy_research_row_preserves_key_id_dedup_and_lifecycle_until_digest_update(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    path = tmp_path / "projects" / "proj" / "agents-publication-outbox.json"
    path.parent.mkdir(parents=True)

    parked_raw = replace(
        make_outbox_item(
            local_agent="research.9o.parked",
            global_agent="alice.athena.research.9o.parked",
            revision="1" * 40,
            local_hood="research",
            scope=PUBLICATION_SCOPE_LINKED,
        ),
        attempts=1,
        last_error="run withheld by publication protection",
        parked_reason="run withheld by publication protection",
        parked_since=10.0,
        parked_checked_at=20.0,
        parked_rules_version=3,
    )
    quarantined_raw = replace(
        make_outbox_item(
            local_agent="research.9o.quar",
            global_agent="alice.athena.research.9o.quar",
            revision="2" * 40,
            local_hood="research",
        ),
        attempts=3,
        last_error="old hood failure",
        quarantined=True,
        quarantined_at=30.0,
    )
    retired_raw = replace(
        make_outbox_item(
            local_agent="research.9o.ret",
            global_agent="alice.athena.research.9o.ret",
            revision="3" * 40,
            local_hood="research",
        ),
        attempts=2,
        last_error="hood 'research' has no publishable runs",
        terminal=True,
        terminal_reason="hood 'research' has no publishable runs",
    )
    path.write_text(
        json.dumps(
            {
                "schema_version": PUBLICATION_OUTBOX_SCHEMA_VERSION,
                "items": [
                    parked_raw.to_json_dict(),
                    quarantined_raw.to_json_dict(),
                    retired_raw.to_json_dict(),
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = {item.logical_key: item for item in list_agent_publications("proj")}
    assert loaded[parked_raw.logical_key].local_hood == "research.9o"
    assert loaded[parked_raw.logical_key].id == parked_raw.id
    assert loaded[quarantined_raw.logical_key].id == quarantined_raw.id
    assert loaded[retired_raw.logical_key].id == retired_raw.id

    # Re-enqueuing against the normalized legacy row deduplicates by logical_key,
    # preserves quarantined/retired/attempts/digest, and upgrades scope to revision.
    deduped = enqueue_agent_publication(
        make_outbox_item(
            local_agent="research.9o.quar",
            global_agent="alice.athena.research.9o.quar",
            revision="2" * 40,
            local_hood="research.9o",
            scope=PUBLICATION_SCOPE_REVISION,
        )
    )
    assert deduped.logical_key == quarantined_raw.logical_key
    assert deduped.id == quarantined_raw.id
    assert deduped.local_hood == "research.9o"
    assert deduped.attempts == 3
    assert deduped.quarantined and deduped.quarantined_at == 30.0
    assert deduped.last_error == "old hood failure"
    assert len(list_agent_publications("proj")) == 3

    # Uncharged error/parked updates keep id identical until hood_digest changes.
    reparked = {
        item.logical_key: item
        for item in park_agent_publications(
            "proj",
            {parked_raw.logical_key: "run withheld by publication protection"},
            now=40.0,
            rules_version=3,
        )
    }
    assert reparked[parked_raw.logical_key].id == parked_raw.id
    assert reparked[parked_raw.logical_key].parked_since == 10.0
    assert reparked[retired_raw.logical_key].terminal

    # Updating hood_digest changes id while keeping logical_key stable.
    rekeyed = {
        item.logical_key: item
        for item in update_agent_publications(
            "proj",
            (parked_raw.logical_key,),
            hood_digest="digest-shard-v2",
            error=reparked[parked_raw.logical_key].last_error,
        )
    }
    assert rekeyed[parked_raw.logical_key].logical_key == parked_raw.logical_key
    assert rekeyed[parked_raw.logical_key].id != parked_raw.id
    assert rekeyed[parked_raw.logical_key].is_parked
    assert rekeyed[quarantined_raw.logical_key].quarantined
    assert rekeyed[retired_raw.logical_key].terminal

    # Revive/clear helpers still target normalized rows accurately.
    revive_agent_publications("proj", retry_retired=True, retry_quarantined=False)
    after_revive = {item.logical_key: item for item in list_agent_publications("proj")}
    assert not after_revive[retired_raw.logical_key].terminal
    assert after_revive[quarantined_raw.logical_key].quarantined
    assert after_revive[parked_raw.logical_key].is_parked

    clear_quarantined_agent_publications("proj")
    after_clear = {item.logical_key: item for item in list_agent_publications("proj")}
    assert not after_clear[quarantined_raw.logical_key].quarantined
    assert after_clear[parked_raw.logical_key].is_parked

    # Bounded selection also works on normalized legacy rows.
    batch = select_and_revive_agent_publications(
        "proj",
        limit=1,
        retry_retired=True,
        retry_quarantined=True,
        exact_key=retired_raw.logical_key,
    )
    assert batch.logical_keys == (retired_raw.logical_key,)
