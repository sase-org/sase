"""Best-effort reporting for workspace slot materialization failures."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4


def notify_slot_materialization_failure(
    project: str,
    workspace_num: int,
    error: BaseException,
) -> None:
    """Publish one notification per project, slot, error class, and hour."""
    now = datetime.now(UTC)
    error_class = type(error).__name__
    dedup_key = (
        f"workspace-materialization-failure:{project}:{workspace_num}:"
        f"{error_class}:{now:%Y%m%d%H}"
    )
    try:
        from sase.notifications.models import Notification, normalize_notification_tags
        from sase.notifications.store import upsert_notification

        upsert_notification(
            Notification(
                id=str(uuid4()),
                timestamp=now.isoformat(),
                sender="workspace-materialization",
                icon="!",
                notes=[
                    f"Workspace #{workspace_num} for {project} failed to materialize.",
                    f"{error_class}: {error}",
                ],
                tags=normalize_notification_tags(
                    ["workspace", "materialization", "error"]
                ),
                action_data={
                    "project": project,
                    "workspace_num": str(workspace_num),
                    "error_class": error_class,
                },
                dedup_key=dedup_key,
            ),
            plus_one_note=f"Workspace #{workspace_num} still fails: {error_class}: {error}",
            plus_one_timestamp=now.isoformat(),
        )
    except Exception:  # noqa: BLE001 - notification must not hide allocation failure.
        import logging

        logging.getLogger(__name__).warning(
            "Failed to publish workspace materialization failure notification for %s #%s",
            project,
            workspace_num,
            exc_info=True,
        )
