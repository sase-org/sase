"""Inbox policy regressions for remote bead-gate attention."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.dispatch import attention_inbox
from sase.notifications import delivery
from sase.notifications.store import load_notifications, rewrite_notifications
from tests._dispatch_attention_inbox_helpers import (
    DIGEST,
    OBSERVED_AT,
    attention_contexts,
    bead_context,
    entry,
    inbox_notification_store_file,  # noqa: F401
    response,
)


def _covered(monkeypatch: pytest.MonkeyPatch, *project_ids: str) -> None:
    monkeypatch.setattr(
        attention_inbox,
        "_snapshot_local_bead_coverage",
        lambda: (tuple(project_ids), True),
    )


def _incomplete_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        attention_inbox,
        "_snapshot_local_bead_coverage",
        lambda: ((), False),
    )


def _bead_response(
    *,
    revision: int = 1,
    digest: str = DIGEST,
    identity_coverage: str = "complete",
    omitted_target_count: int = 0,
    extra_targets: list[dict[str, object]] | None = None,
    summary: str | None = None,
    cached: bool = False,
    partial: bool = False,
) -> dict[str, object]:
    payload = entry(revision=revision)
    if summary is not None:
        payload["summary"] = summary
    context = bead_context(
        revision=revision,
        digest=digest,
        identity_coverage=identity_coverage,
        omitted_target_count=omitted_target_count,
        extra_targets=extra_targets,  # type: ignore[arg-type]
    )
    return response(
        [payload],
        cached=cached,
        partial=partial,
        attention_contexts=attention_contexts(context),
    )


def test_covered_echo_is_never_created(
    notification_store_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del notification_store_file
    _covered(monkeypatch, "sase")

    outcome = attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )

    assert outcome.created == 0
    assert load_notifications(include_dismissed=True) == []


def test_existing_echo_is_quietly_auto_dismissed(
    notification_store_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        response([entry()]),
        now_unix=OBSERVED_AT,
    )
    [row] = load_notifications()
    assert row.dismissed is False
    _covered(monkeypatch, "sase")

    outcome = attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )

    assert outcome.dismissed == 1
    [stored] = load_notifications(include_dismissed=True)
    assert stored.dismissed is True
    assert (
        stored.action_data[
            attention_inbox.REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY
        ]
        == "true"
    )
    assert stored.action == attention_inbox.REMOTE_ATTENTION_NOTIFICATION_ACTION


def test_unregistered_disabled_failed_mixed_and_incomplete_are_retained_as_beads(
    notification_store_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del notification_store_file
    _covered(monkeypatch, "bob-cli")
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )
    [unregistered] = load_notifications()
    assert unregistered.action_data["panel"] == "beads"
    assert unregistered.dismissed is False

    rewrite_notifications([])
    _incomplete_inventory(monkeypatch)
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )
    [failed] = load_notifications()
    assert failed.action_data["panel"] == "beads"

    rewrite_notifications([])
    _covered(monkeypatch, "sase")
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(
            extra_targets=[
                {
                    "schema_version": 1,
                    "project_id": "bob-cli",
                    "bead_id": "bob-cli-9zzz",
                }
            ]
        ),
        now_unix=OBSERVED_AT,
    )
    [mixed] = load_notifications()
    assert mixed.action_data["panel"] == "beads"
    assert mixed.dismissed is False

    rewrite_notifications([])
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(
            identity_coverage="incomplete",
            omitted_target_count=4,
        ),
        now_unix=OBSERVED_AT,
    )
    [incomplete] = load_notifications()
    assert incomplete.action_data["panel"] == "beads"
    assert incomplete.dismissed is False


def test_unique_remote_bead_row_is_classified_as_beads(
    notification_store_file: Path,
) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )
    [notification] = load_notifications()
    assert notification.action == attention_inbox.REMOTE_ATTENTION_NOTIFICATION_ACTION
    assert notification.action_data["panel"] == "beads"
    assert (
        notification.action_data[
            attention_inbox.REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY
        ]
        == DIGEST
    )
    assert (
        notification.action_data[
            attention_inbox.REMOTE_ATTENTION_SOURCE_ACTION_ACTION_DATA_KEY
        ]
        == "TaskTriage"
    )


def test_tab_beads_resolves_toast_sound_and_telegram_independently(
    notification_store_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del notification_store_file
    delivery._delivery_rules_for_token.cache_clear()
    monkeypatch.setattr(
        delivery,
        "load_merged_config",
        lambda: {
            "ace": {
                "notification_rules": [
                    {"name": "beads-toast", "match": {"tab": "beads"}, "toast": False},
                    {
                        "name": "beads-sound",
                        "match": {"tab": "beads"},
                        "sound": "none",
                    },
                    {
                        "name": "beads-telegram",
                        "match": {"tab": "beads"},
                        "telegram": False,
                    },
                ]
            }
        },
    )
    monkeypatch.setattr(delivery, "current_config_token", lambda: ("policy",))
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )
    [notification] = load_notifications()
    [resolved] = delivery.resolve_notification_deliveries([notification])
    assert resolved.toast is False
    assert resolved.sound.kind == "none"
    assert resolved.telegram is False
    assert resolved.toast_rule == "beads-toast"
    assert resolved.sound_rule == "beads-sound"
    assert resolved.telegram_rule == "beads-telegram"


def test_ordinary_gate_stays_on_the_attention_panel(
    notification_store_file: Path,
) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        response([entry()]),
        now_unix=OBSERVED_AT,
    )
    [notification] = load_notifications()
    assert notification.action_data["panel"] == "attention"
    assert (
        attention_inbox.REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY
        not in notification.action_data
    )


def test_plus_one_refresh_preserves_browsing_and_updates_raw_revision(
    notification_store_file: Path,
) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )
    [row] = load_notifications()
    row.read = True
    row.dismissed = True
    rewrite_notifications([row])

    outcome = attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(
            revision=2,
            summary="Deployment gate waiting on the owner [+1]",
        ),
        now_unix=OBSERVED_AT + 60,
    )

    assert outcome.created == 0
    stored = load_notifications(include_dismissed=True)[0]
    assert stored.dismissed is True
    assert stored.read is True
    assert stored.timestamp == row.timestamp
    assert stored.resurfaced_at is None
    assert (
        stored.action_data[attention_inbox.REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY]
        == "2"
    )


def test_semantic_edit_resurfaces_once(notification_store_file: Path) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )
    [row] = load_notifications()
    row.read = True
    row.dismissed = True
    rewrite_notifications([row])

    outcome = attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(revision=2, digest="b" * 64, summary="A real edit"),
        now_unix=OBSERVED_AT + 60,
    )

    assert outcome.updated == 1
    stored = load_notifications()[0]
    assert stored.dismissed is False
    assert stored.read is False
    assert stored.resurfaced_at is not None


def test_gaining_context_is_a_quiet_baseline(
    notification_store_file: Path,
) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        response([entry()]),
        now_unix=OBSERVED_AT,
    )
    [row] = load_notifications()
    row.read = True
    row.dismissed = True
    rewrite_notifications([row])

    outcome = attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(),
        now_unix=OBSERVED_AT,
    )

    assert outcome.created == 0
    stored = load_notifications(include_dismissed=True)[0]
    assert stored.dismissed is True
    assert stored.read is True
    assert (
        stored.action_data[
            attention_inbox.REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY
        ]
        == DIGEST
    )


def test_cached_inventory_still_suppresses_a_covered_echo(
    notification_store_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del notification_store_file
    attention_inbox.reconcile_remote_attention_inbox(
        response([entry()]),
        now_unix=OBSERVED_AT,
    )
    _covered(monkeypatch, "sase")
    outcome = attention_inbox.reconcile_remote_attention_inbox(
        _bead_response(cached=True, partial=True),
        now_unix=OBSERVED_AT,
    )
    assert outcome.dismissed == 1
    [stored] = load_notifications(include_dismissed=True)
    assert stored.dismissed is True
