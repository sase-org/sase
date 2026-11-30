"""Direct-toast regressions for followed remote attention.

The durable inbox path and the followed-row direct-toast path must agree:
quiet corroboration stays quiet in both, a reviewable change toasts once per
path, and delivery rules plus local-echo suppression apply to direct toasts
exactly as they do to durable rows.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.ace.tui.actions.agents import _remote_attention_notices as _remote_attention
from sase.ace.tui.models.fleet_agents import FleetRowsProjection, project_fleet_agents
from sase.dispatch import attention_inbox
from sase.notifications import delivery
from sase.notifications.store import load_notifications
from tests._dispatch_attention_inbox_helpers import (
    DIGEST,
    OBSERVED_AT,
    INSTALLATION_ID,
    attention_contexts,
    bead_context,
    entry,
    inbox_notification_store_file,  # noqa: F401
    response,
)
from tests.ace.tui._fleet_response_fixture import (
    fleet_attention_response,
    fleet_host_response,
)
from tests.ace.tui._fleet_summary_fixture import fleet_summary

INSTALLATION_ID_B = "sase_inst_v1_" + "b" * 64


def _pending(
    *,
    alias: str = "apollo",
    origin: str = INSTALLATION_ID,
    request_id: str = "gate-00000001",
    revision: int = 1,
    kind: str = "gate",
    summary: str = "Deployment gate waiting on the owner",
    context: dict[str, Any] | None = None,
) -> Any:
    payload = entry(
        revision=revision,
        request_id=request_id,
        kind=kind,
    )
    payload["request_key"] = {
        "schema_version": payload["request_key"]["schema_version"],
        "origin_installation_id": origin,
        "request_id": request_id,
        "pending_action_prefix": request_id[:8],
    }
    payload["summary"] = summary
    return _remote_attention._FollowedAttentionPending(  # noqa: SLF001
        alias=alias,
        origin_installation_id=origin,
        entry=payload,
        context=context,
        observed_at_unix=OBSERVED_AT,
    )


def _ledger(tmp_path: Path) -> Path:
    return tmp_path / "attention_notices.json"


def _decide(
    pending: list[Any], tmp_path: Path, *, now_unix: float = OBSERVED_AT
) -> list[str]:
    return _remote_attention._decide_followed_attention_toasts(  # noqa: SLF001
        pending, now_unix=now_unix, ledger_path=_ledger(tmp_path)
    )


def _covered(monkeypatch: pytest.MonkeyPatch, *project_ids: str) -> None:
    monkeypatch.setattr(
        attention_inbox,
        "_snapshot_local_bead_coverage",
        lambda: (tuple(project_ids), True),
    )


def _bead_response(
    *,
    revision: int = 1,
    digest: str = DIGEST,
    summary: str | None = None,
) -> dict[str, object]:
    payload = entry(revision=revision)
    if summary is not None:
        payload["summary"] = summary
    context = bead_context(revision=revision, digest=digest)
    return response([payload], attention_contexts=attention_contexts(context))


def test_new_unique_bead_toasts_once_and_repeat_is_quiet(
    notification_store_file: Path, tmp_path: Path
) -> None:
    del notification_store_file
    pending = [_pending(context=bead_context(revision=1))]

    assert _decide(pending, tmp_path) == ["apollo: Approve deploy"]
    assert _decide(pending, tmp_path) == []


def test_semantic_repeat_after_revision_change_is_quiet(
    notification_store_file: Path, tmp_path: Path
) -> None:
    del notification_store_file
    assert _decide([_pending(context=bead_context(revision=1))], tmp_path) == [
        "apollo: Approve deploy"
    ]

    plus_one = _pending(
        revision=2,
        summary="Deployment gate waiting on the owner [+1]",
        context=bead_context(revision=2),
    )
    assert _decide([plus_one], tmp_path) == []


def test_semantic_change_announces_again(
    notification_store_file: Path, tmp_path: Path
) -> None:
    del notification_store_file
    assert _decide([_pending(context=bead_context(revision=1))], tmp_path) == [
        "apollo: Approve deploy"
    ]

    edited = _pending(
        revision=2,
        summary="A real description edit",
        context=bead_context(revision=2, digest="b" * 64),
    )
    assert _decide([edited], tmp_path) == ["apollo: Approve deploy"]
    assert _decide([edited], tmp_path) == []


def test_covered_echo_never_toasts_and_uncover_restores(
    notification_store_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del notification_store_file
    _covered(monkeypatch, "sase")

    assert _decide([_pending(context=bead_context(revision=1))], tmp_path) == []
    # Suppressed echoes are not recorded, so removing local coverage restores
    # the still-pending toast instead of replaying nothing.
    assert not _ledger(tmp_path).exists()

    _covered(monkeypatch)
    assert _decide([_pending(context=bead_context(revision=1))], tmp_path) == [
        "apollo: Approve deploy"
    ]


def test_toast_false_honors_delivery_but_records_observed(
    notification_store_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del notification_store_file
    delivery._delivery_rules_for_token.cache_clear()  # noqa: SLF001
    monkeypatch.setattr(
        delivery,
        "load_merged_config",
        lambda: {
            "ace": {
                "notification_rules": [
                    {"name": "beads-quiet", "match": {"tab": "beads"}, "toast": False},
                ]
            }
        },
    )
    monkeypatch.setattr(delivery, "current_config_token", lambda: ("policy",))

    assert _decide([_pending(context=bead_context(revision=1))], tmp_path) == []
    # The ruled-out arrival is recorded as observed: the ledger holds its
    # revision and a later refresh does not replay it.
    payload = json.loads(_ledger(tmp_path).read_text(encoding="utf-8"))
    assert payload["entries"][0]["announced_revision"] == 1
    assert _decide([_pending(context=bead_context(revision=1))], tmp_path) == []


def test_duplicate_request_ids_on_two_hosts_toast_independently(
    notification_store_file: Path, tmp_path: Path
) -> None:
    del notification_store_file
    both = [
        _pending(origin=INSTALLATION_ID, context=bead_context(revision=1)),
        _pending(
            alias="zeus",
            origin=INSTALLATION_ID_B,
            context={
                **bead_context(revision=1),
                "request_key": {
                    **bead_context(revision=1)["request_key"],
                    "origin_installation_id": INSTALLATION_ID_B,
                },
            },
        ),
    ]
    assert _decide(both, tmp_path) == [
        "apollo: Approve deploy",
        "zeus: Approve deploy",
    ]

    # Repeating only the first host announces nothing for either host.
    assert _decide(both[:1], tmp_path) == []

    # A quiet corroboration on the second host alone stays quiet.
    plus_one_b = _pending(
        alias="zeus",
        origin=INSTALLATION_ID_B,
        revision=2,
        summary="Deployment gate waiting on the owner [+1]",
        context={
            **bead_context(revision=2),
            "request_key": {
                **bead_context(revision=2)["request_key"],
                "origin_installation_id": INSTALLATION_ID_B,
            },
        },
    )
    assert _decide([plus_one_b], tmp_path) == []


def test_non_bead_question_keeps_legacy_announce(
    notification_store_file: Path, tmp_path: Path
) -> None:
    del notification_store_file
    question = _pending(kind="question", summary="Need a decision?")

    assert _decide([question], tmp_path) == ["apollo: Approve deploy"]
    assert _decide([question], tmp_path) == []

    superseded = _pending(kind="question", revision=2, summary="Need a decision?")
    assert _decide([superseded], tmp_path) == ["apollo: Approve deploy"]


def test_inventory_and_followed_paths_agree_on_quiet_repeat(
    notification_store_file: Path, tmp_path: Path
) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(), now_unix=OBSERVED_AT
    )
    assert _decide([_pending(context=bead_context(revision=1))], tmp_path) == [
        "apollo: Approve deploy"
    ]

    # The same corroboration-only refresh flows through both paths: the
    # durable row records the new raw revision but keeps its browsing state
    # without resurfacing (the inbox plus-one contract), and the direct path
    # toasts nothing more for the same semantic event.
    outcome = attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(revision=2, summary="Deployment gate waiting on the owner [+1]"),
        now_unix=OBSERVED_AT + 60,
    )
    assert outcome.created == 0
    assert outcome.updated == 1
    [row] = load_notifications(include_dismissed=True)
    assert row.resurfaced_at is None

    plus_one = _pending(
        revision=2,
        summary="Deployment gate waiting on the owner [+1]",
        context=bead_context(revision=2),
    )
    assert _decide([plus_one], tmp_path) == []


def test_old_ledger_upgrade_with_durable_row_stays_quiet_on_corroboration(
    notification_store_file: Path, tmp_path: Path
) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        response([entry(revision=1)]), now_unix=OBSERVED_AT
    )
    ledger = _ledger(tmp_path)
    record = {
        "schema_version": 7,
        "request_key": {
            "schema_version": 7,
            "origin_installation_id": INSTALLATION_ID,
            "request_id": "gate-00000001",
            "pending_action_prefix": "gate-000",
        },
        "announced_revision": 1,
        "announced_at_unix_ms": 100_000,
    }
    ledger.write_text(
        json.dumps({"schema_version": 1, "entries": [record]}), encoding="utf-8"
    )

    plus_one = _pending(
        revision=2,
        summary="Deployment gate waiting on the owner [+1]",
        context=bead_context(revision=2),
    )
    # The durable row predates semantic baselines, so the corroboration-only
    # refresh compares against its stored entry and stays quiet.
    assert _decide([plus_one], tmp_path) == []
    assert _decide([plus_one], tmp_path, now_unix=OBSERVED_AT + 1) == []
    payload = json.loads(_ledger(tmp_path).read_text(encoding="utf-8"))
    assert payload["schema_version"] == 2
    baseline = next(iter(payload["semantic_baselines"].values()))
    assert baseline == {"revision": 2, "digest": DIGEST}


def test_context_reaches_followed_rows_without_touching_raw_entry(
    notification_store_file: Path,
) -> None:
    del notification_store_file
    summary = fleet_summary(agent_id="agent-a")
    logical_key = summary["logical_key"]
    raw_entry = {
        "schema_version": 1,
        "kind": "gate",
        "state": "pending",
        "logical_key": logical_key,
        "request_key": {
            "schema_version": 7,
            "origin_installation_id": INSTALLATION_ID,
            "request_id": "gate-00000001",
            "pending_action_prefix": "gate-000",
        },
        "revision": 1,
        "title": "Approve deploy",
    }
    context = bead_context(revision=1)
    attention = fleet_attention_response([raw_entry], alias="apollo")
    attention["hosts"][0]["attention_contexts"] = attention_contexts(context)
    catalog = fleet_host_response(
        alias="apollo", installation_id=INSTALLATION_ID, summaries=(summary,)
    )

    projection = project_fleet_agents(
        catalog_response=catalog, attention_response=attention
    )

    assert len(projection.fleet_rows) == 1
    [row] = projection.fleet_rows
    assert row.fleet_attention == raw_entry
    assert row.fleet_attention_context == context


def test_pending_rows_dedupe_by_full_identity() -> None:
    def _row(alias: str, origin: str) -> Any:
        return SimpleNamespace(
            fleet_attention={
                "state": "pending",
                "request_key": {
                    "origin_installation_id": origin,
                    "request_id": "gate-00000001",
                },
                "revision": 1,
            },
            fleet_origin_alias=alias,
            fleet_origin_installation_id=origin,
            fleet_attention_context=None,
            fleet_observed_at_unix=None,
        )

    projection = FleetRowsProjection(
        focus_rows=(
            _row("apollo", INSTALLATION_ID),
            _row("zeus", INSTALLATION_ID_B),
            _row("apollo-dup", INSTALLATION_ID),
        ),
        fleet_rows=(),
    )

    pending = _remote_attention._pending_attention_rows(projection)  # noqa: SLF001

    assert [(item.alias, item.origin_installation_id) for item in pending] == [
        ("apollo", INSTALLATION_ID),
        ("zeus", INSTALLATION_ID_B),
    ]


def test_projected_ledger_entry_drops_volatile_poll_stamps(
    notification_store_file: Path,
) -> None:
    del notification_store_file
    candidate = attention_inbox.FollowedAttentionCandidate(
        alias="apollo",
        origin_installation_id=INSTALLATION_ID,
        entry=dict(entry(revision=1), observed_at_unix=OBSERVED_AT),
        context=bead_context(revision=1),
        observed_at_unix=OBSERVED_AT,
    )
    [projected] = attention_inbox.project_followed_attention_notifications(
        [candidate], now_unix=OBSERVED_AT
    )
    # The ledger-bound copy must stay a valid fleet wire for the strict Rust
    # notice binding; the modal's age label keeps its stamp from the
    # notification's embedded entry JSON instead.
    assert "observed_at_unix" not in projected.entry
    assert projected.entry["schema_version"] == 1
    embedded = json.loads(
        projected.notification.action_data[
            attention_inbox.REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY
        ]
    )
    assert embedded["observed_at_unix"] == OBSERVED_AT
