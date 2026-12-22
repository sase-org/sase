"""Shared update-state builders for the UpdatesAvailableIndicator tests."""

from __future__ import annotations


def make_running_update(
    label: str = "comprehensive update",
    identity: str = "run-1",
    *,
    profile: str = "comprehensive-update|sase + agent CLIs",
    stage: str = "apply",
    started_at: float = 1000.0,
) -> object:
    from sase.ace.tui.update_stopwatch import RunningUpdate

    return RunningUpdate(
        identity=identity,
        label=label,
        profile=profile,
        stage=stage,
        started_at=started_at,
    )


def make_pending_restart(
    labels: tuple[str, ...] = ("sync", "mail"),
    identities: tuple[str, ...] = ("sync-1", "mail-1"),
) -> object:
    from sase.ace.tui.update_gear import PendingUpdateRestart

    return PendingUpdateRestart(
        blocker_labels=labels,
        blocker_identities=identities,
        queued_at=1700000000.0,
        restart_by=1700000060.0,
    )
