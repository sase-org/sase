"""Shared helpers for standing publication alert tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync import _commit_publication_queue as publication_queue
from sase.agents_sync import (
    _publication_job_run as job_run,
    _publication_job_shared as job_shared,
)
from sase.notifications.store import load_notifications
from tests.agents_sync._publication_job_helpers import (
    configure_single_project_job,
    publication_target,
)


def freeze_clock(monkeypatch: pytest.MonkeyPatch, start: float = 1_000_000.0):
    clock = [start]
    monkeypatch.setattr(job_run.time, "time", lambda: clock[0])
    return clock


def quiet_refby(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job_shared, "list_referenced_by_requests", lambda *_a, **_k: ())


def run_one_project(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    queue_items: tuple = (),
    drain=None,
) -> None:
    target = publication_target(tmp_path)
    configure_single_project_job(monkeypatch, target)
    monkeypatch.setattr(
        job_shared, "active_agent_publications", lambda _key: tuple(queue_items)
    )
    quiet_refby(monkeypatch)
    if drain is not None:
        monkeypatch.setattr(
            publication_queue, "drain_selected_agent_publications", drain
        )


def standing_rows(*, include_dismissed: bool = False):
    return [
        notification
        for notification in load_notifications(include_dismissed=include_dismissed)
        if (notification.dedup_key or "").startswith("agent-publication-standing:")
    ]
