"""Snapshot and attachment tests for the mobile notification bridge."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from sase.integrations.mobile_notifications import (
    MobileNotificationBridgeRow,
    build_mobile_attachment_manifests,
    read_mobile_notification_snapshot,
    resolve_mobile_notification_detail,
)
from tests._mobile_notifications_bridge_fixtures import (
    fresh_fixture_timestamp,
    notification,
    notification_snapshot,
)


def test_mobile_bridge_filters_orders_and_preserves_counts() -> None:
    rows = [
        notification("old", "2026-05-06T13:00:00+00:00"),
        notification("read", "2026-05-06T14:00:00+00:00", read=True),
        notification("silent", "2026-05-06T15:00:00+00:00", silent=True),
        notification(
            "plan",
            "2026-05-06T16:00:00+00:00",
            action="PlanApproval",
            icon="📋",
        ),
    ]

    with patch(
        "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
        return_value=notification_snapshot(rows),
    ) as read_snapshot:
        snapshot = read_mobile_notification_snapshot(unread_only=True, limit=1)

    read_snapshot.assert_called_once_with(include_dismissed=False)
    assert [row.id for row in snapshot.rows] == ["plan"]
    assert snapshot.rows[0].priority is True
    assert snapshot.rows[0].icon == "📋"
    assert snapshot.counts.priority == 1
    assert snapshot.expired_ids == ["expired-row"]


def test_mobile_bridge_uses_activity_cursor_for_ordering_and_newer_than() -> None:
    activity_at = fresh_fixture_timestamp("2026-05-06T18:00:00+00:00")
    rows = [
        notification("recent", "2026-05-06T17:00:00+00:00"),
        notification(
            "resurfaced-a",
            "2026-05-06T12:00:00+00:00",
            resurfaced_at=activity_at,
        ),
        notification(
            "resurfaced-b",
            "2026-05-06T11:00:00+00:00",
            resurfaced_at=activity_at,
        ),
    ]

    with patch(
        "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
        return_value=notification_snapshot(rows),
    ):
        snapshot = read_mobile_notification_snapshot(
            newer_than=f"{activity_at}|resurfaced-a",
            limit=1,
        )

    assert [row.id for row in snapshot.rows] == ["resurfaced-b"]
    assert snapshot.rows[0].timestamp != snapshot.rows[0].resurfaced_at
    assert snapshot.next_high_water == f"{activity_at}|resurfaced-b"


def test_mobile_bridge_keeps_raw_host_paths_and_safe_display_paths(
    tmp_path: Path,
) -> None:
    home_file = str(Path.home() / ".sase" / "digest.txt")
    rows = [
        notification(
            "detail",
            "2026-05-06T13:00:00+00:00",
            action="PlanApproval",
            files=[home_file, str(tmp_path / "note.md")],
            action_data={"response_dir": home_file, "session_id": "s1"},
        )
    ]

    with patch(
        "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
        return_value=notification_snapshot(rows),
    ):
        detail = resolve_mobile_notification_detail("detail")

    assert detail is not None
    assert detail.display_files[0] == "~/.sase/digest.txt"
    assert detail.host_files[0] == home_file
    assert detail.display_action_data["response_dir"] == "~/.sase/digest.txt"
    assert detail.host_action_data["response_dir"] == home_file
    assert detail.host_action_data["session_id"] == "s1"
    assert detail.action_state == "available"


def test_mobile_bridge_builds_attachment_manifests(tmp_path: Path) -> None:
    markdown = tmp_path / "plan.md"
    pdf = tmp_path / "plan.pdf"
    missing = tmp_path / "missing.diff"
    markdown.write_text("# Plan\n", encoding="utf-8")
    pdf.write_bytes(b"%PDF-1.7\n")
    row = notification(
        "detail",
        "2026-05-06T13:00:00+00:00",
        action="PlanApproval",
        files=[str(markdown), str(missing)],
        action_data={"pdf_path": str(pdf)},
    )

    detail = notification_snapshot([row]).notifications[0]
    # Build directly from the projected row shape so this helper can be used by
    # host bridges that already resolved notifications.
    projected = MobileNotificationBridgeRow(
        id=detail.id,
        timestamp=detail.timestamp,
        sender=detail.sender,
        priority=False,
        host_files=list(detail.files),
        action=detail.action,
        host_action_data=dict(detail.action_data),
    )

    manifests = build_mobile_attachment_manifests(projected)

    assert [manifest.id for manifest in manifests] == [
        "att_000",
        "att_001",
        "att_002",
    ]
    assert manifests[0].kind == "markdown"
    assert manifests[0].content_type == "text/markdown"
    assert manifests[0].byte_size == len("# Plan\n")
    assert manifests[0].downloadable is True
    assert manifests[1].path_available is False
    assert manifests[1].downloadable is False
    assert manifests[2].kind == "pdf"
    assert manifests[2].content_type == "application/pdf"


def test_mobile_bridge_rejects_symlink_traversal_and_large_attachments(
    tmp_path: Path,
) -> None:
    safe = tmp_path / "safe.txt"
    link = tmp_path / "safe-link.txt"
    large = tmp_path / "large.log"
    safe.write_text("ok", encoding="utf-8")
    large.write_text("too large", encoding="utf-8")
    link_is_symlink = False
    try:
        link.symlink_to(safe)
        link_is_symlink = True
    except OSError:
        link.write_text("ok", encoding="utf-8")
    row = notification(
        "detail",
        "2026-05-06T13:00:00+00:00",
        files=[
            str(link),
            str(large),
            str(tmp_path / "child" / ".." / "safe.txt"),
        ],
    )
    projected = MobileNotificationBridgeRow(
        id=row.id,
        timestamp=row.timestamp,
        sender=row.sender,
        priority=False,
        host_files=list(row.files),
    )

    manifests = build_mobile_attachment_manifests(projected, max_attachment_bytes=3)

    assert manifests[0].path_available is True
    assert manifests[0].downloadable is (not link_is_symlink)
    assert manifests[1].downloadable is False
    assert manifests[2].downloadable is False


def test_mobile_bridge_includes_hitl_path_typed_outputs(tmp_path: Path) -> None:
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    output = tmp_path / "output.log"
    output.write_text("hello", encoding="utf-8")
    (artifacts_dir / "hitl_request.json").write_text(
        (
            "{\n"
            '  "output": {"log_path": "' + str(output) + '"},\n'
            '  "output_types": {"log_path": "path"}\n'
            "}\n"
        ),
        encoding="utf-8",
    )
    projected = MobileNotificationBridgeRow(
        id="hitl",
        timestamp="2026-05-06T13:00:00+00:00",
        sender="hitl",
        priority=False,
        action="HITL",
        host_action_data={"artifacts_dir": str(artifacts_dir)},
    )

    manifests = build_mobile_attachment_manifests(projected)

    assert [Path(manifest.display_name).name for manifest in manifests] == [
        "hitl_request.json",
        "output.log",
    ]
