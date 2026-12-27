"""Connect runner failure handling to staged-monitor resource cleanup."""

from __future__ import annotations

from pathlib import Path

# Loaded with this module, before the turn starts: the fallback below has to
# work when nothing newer can be imported.
from sase.monitor.stage_held import mark_stage_held_after_failed_cleanup


def cleanup_staged_monitor_handoff(
    artifacts_dir: str, *, held: bool, canceled_reason: str | None = None
) -> None:
    """Unwind an unstarted monitor, retaining held handoffs for recovery.

    Missing, malformed, or already-adopted stages are not cleanup proof.
    The monitor transaction owns reservation release and skips running members.
    With *canceled_reason* the caller holds the adoption lock.

    A held handoff is always marked on its member, even when the cleanup
    itself fails: an unmarked member reads as running forever.
    """
    try:
        from sase.agent.staged_handoff import read_staged_handoff

        staged = read_staged_handoff(artifacts_dir)
    except Exception:  # noqa: BLE001 - cleanup must not mask the original failure.
        return
    if not isinstance(staged, dict) or staged.get("kind") != "monitor":
        return
    staged_id = staged.get("staged_id")
    payload = staged.get("payload")
    if not isinstance(staged_id, str) or not staged_id:
        return
    if not isinstance(payload, dict):
        return
    monitor_id = payload.get("monitor_id")
    if not isinstance(monitor_id, str) or not monitor_id:
        return
    try:
        from sase.monitor.staged_owner import staged_monitor_member_artifacts_dir

        member_dir = staged_monitor_member_artifacts_dir(monitor_id, staged_id, payload)
    except Exception:  # noqa: BLE001 - missing owner evidence means nothing to clean.
        return
    if not member_dir:
        return
    try:
        # Not through ``start_stage``, which also imports the launch code.
        from sase.monitor.start_stage_cleanup import cleanup_staged_monitor

        cleanup_staged_monitor(
            member_dir,
            held=held,
            handoff_lock_held=canceled_reason is not None,
            canceled_reason=canceled_reason,
        )
    except Exception:  # noqa: BLE001 - preserve original failure and held evidence.
        if held:
            mark_stage_held_after_failed_cleanup(
                member_dir, monitor_id=monitor_id, staged_id=staged_id
            )


def discard_canceled_stage_locked(artifacts_dir: str, reason: str) -> None:
    """Drop a handoff whose bead was canceled, the way a user kill drops one.

    A held handoff asks to be adopted again and reports a failure until it is.
    This one must do neither. The caller holds the adoption lock.
    """
    from sase.agent._staged_handoff_store import discard_staged_handoff_locked

    cleanup_staged_monitor_handoff(artifacts_dir, held=False, canceled_reason=reason)
    discard_staged_handoff_locked(Path(artifacts_dir))
