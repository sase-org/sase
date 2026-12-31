"""Tests for deferred artifact-index maintenance scheduling."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from sase.ace.tui.actions.agents import _index_maintenance as maintenance_mod
from sase.ace.tui.actions.agents._index_maintenance import (
    _ACTIVE_TIER_MAINTENANCE_MIN_INTERVAL_S,
    AgentIndexMaintenanceMixin,
)
from sase.ace.tui.models.agent import AgentType
from sase.ace.tui.util.nav_gate import NavigationGate
from sase.core.agent_artifact_index_lifecycle import DismissedProjectionSyncReport

_ID1 = (AgentType.RUNNING, "one", "20260601010101")
_ID2 = (AgentType.RUNNING, "two", "20260602020202")


class _FakeApp(AgentIndexMaintenanceMixin):
    def __init__(self) -> None:
        self._artifact_index_maintenance_running = False
        self._artifact_index_maintenance_pending = False
        self._artifact_index_maintenance_pending_request = None
        self._artifact_index_maintenance_last_mono = 0.0
        self._artifact_index_tier_maintenance_requested = False
        self._artifact_index_schema_bypass = False
        self._nav_gate = NavigationGate(window_s=0.25)
        self._scheduled: list[Callable[[], Any]] = []
        self._timer_calls: list[tuple[float, Callable[[], Any]]] = []

    def _spawn_artifact_index_maintenance_task(self) -> None:
        """Record scheduling without starting a task in narrow unit tests."""
        callback = self._run_artifact_index_maintenance
        self._scheduled.append(callback)

    def set_timer(self, delay: float, callback: Callable[[], Any]) -> None:
        self._timer_calls.append((delay, callback))


def test_scheduler_defers_while_schema_index_is_bypassed() -> None:
    app = _FakeApp()
    app._artifact_index_schema_bypass = True

    app._schedule_artifact_index_maintenance(dismissed={_ID1}, source="startup")

    assert app._scheduled == []
    assert app._artifact_index_maintenance_running is False
    assert app._artifact_index_maintenance_pending is True
    assert app._artifact_index_maintenance_pending_request is not None

    app._artifact_index_schema_bypass = False
    app._resume_artifact_index_maintenance_after_schema_rebuild()
    assert app._scheduled == [app._run_artifact_index_maintenance]
    assert app._artifact_index_maintenance_running is True


@pytest.mark.asyncio
async def test_scheduler_runs_latest_snapshot_and_or_force(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp()
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    async def fake_to_thread(
        func: object, /, *args: object, **kwargs: object
    ) -> DismissedProjectionSyncReport:
        assert func is maintenance_mod.sync_dismissed_agent_artifact_index_report
        calls.append((args, kwargs))
        return DismissedProjectionSyncReport(synced=True)

    monkeypatch.setattr(maintenance_mod.asyncio, "to_thread", fake_to_thread)

    app._schedule_artifact_index_maintenance(
        dismissed={_ID1},
        added={_ID1},
        force=True,
        source="first",
    )
    app._schedule_artifact_index_maintenance(
        dismissed={_ID2},
        added={_ID2},
        force=False,
        source="second",
    )

    await app._scheduled.pop(0)()

    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == ({_ID2},)
    assert kwargs["added"] == {_ID2}
    assert kwargs["force"] is True
    assert kwargs["run_active_tier_maintenance"] is False
    assert app._artifact_index_maintenance_running is False


@pytest.mark.asyncio
async def test_scheduler_rearms_when_request_arrives_during_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp()
    dismissed_calls: list[set[object]] = []

    async def fake_to_thread(
        func: object, /, *args: object, **kwargs: object
    ) -> DismissedProjectionSyncReport:
        del func, kwargs
        dismissed_calls.append(set(args[0]))  # type: ignore[arg-type]
        if len(dismissed_calls) == 1:
            app._schedule_artifact_index_maintenance(
                dismissed={_ID2},
                source="during_worker",
            )
        return DismissedProjectionSyncReport(synced=True)

    monkeypatch.setattr(maintenance_mod.asyncio, "to_thread", fake_to_thread)

    app._schedule_artifact_index_maintenance(dismissed={_ID1}, source="first")
    await app._scheduled.pop(0)()

    assert dismissed_calls == [{_ID1}]
    assert app._scheduled == [app._run_artifact_index_maintenance]
    assert app._artifact_index_maintenance_running is True

    await app._scheduled.pop(0)()

    assert dismissed_calls == [{_ID1}, {_ID2}]
    assert app._artifact_index_maintenance_running is False
    assert app._artifact_index_maintenance_pending_request is None


@pytest.mark.asyncio
async def test_scheduler_defers_behind_navigation_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp()
    to_thread_calls = 0

    async def fake_to_thread(
        func: object, /, *args: object, **kwargs: object
    ) -> DismissedProjectionSyncReport:
        del func, args, kwargs
        nonlocal to_thread_calls
        to_thread_calls += 1
        return DismissedProjectionSyncReport(synced=True)

    monkeypatch.setattr(maintenance_mod.asyncio, "to_thread", fake_to_thread)
    app._schedule_artifact_index_maintenance(dismissed={_ID1}, source="first")
    app._nav_gate.record()

    await app._scheduled.pop(0)()

    assert to_thread_calls == 0
    assert len(app._timer_calls) == 1
    delay, callback = app._timer_calls[0]
    assert 0.05 < delay <= 0.30
    assert callback == app._spawn_artifact_index_maintenance_task
    assert app._artifact_index_maintenance_running is True
    assert app._artifact_index_maintenance_pending_request is not None


def test_terminalize_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _FakeApp()
    monkeypatch.setattr(maintenance_mod.time, "monotonic", lambda: 5000.0)

    assert app._should_run_active_tier_terminalize() is False

    app._artifact_index_maintenance_last_mono = 4999.0
    assert app._should_run_active_tier_terminalize() is False

    app._artifact_index_maintenance_last_mono = (
        5000.0 - _ACTIVE_TIER_MAINTENANCE_MIN_INTERVAL_S
    )
    assert app._should_run_active_tier_terminalize() is True


@pytest.mark.asyncio
async def test_terminalize_runs_only_after_throttle_interval_and_stamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp()
    kwargs_seen: list[dict[str, object]] = []
    monkeypatch.setattr(maintenance_mod.time, "monotonic", lambda: 5000.0)

    async def fake_to_thread(
        func: object, /, *args: object, **kwargs: object
    ) -> DismissedProjectionSyncReport:
        del func, args
        kwargs_seen.append(kwargs)
        return DismissedProjectionSyncReport(synced=True)

    monkeypatch.setattr(maintenance_mod.asyncio, "to_thread", fake_to_thread)

    app._schedule_artifact_index_maintenance(dismissed={_ID1}, source="startup_gap")
    await app._scheduled.pop(0)()

    assert kwargs_seen[-1]["run_active_tier_maintenance"] is False
    assert app._artifact_index_maintenance_last_mono == 0.0

    app._artifact_index_maintenance_last_mono = 1000.0
    app._schedule_artifact_index_maintenance(dismissed={_ID1}, source="aged")
    await app._scheduled.pop(0)()

    assert kwargs_seen[-1]["run_active_tier_maintenance"] is True
    assert app._artifact_index_maintenance_last_mono == 5000.0


def _record_worker_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, tuple[object, ...], dict[str, object]]]:
    """Replace the worker thread with a recorder of what it would run."""
    calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    async def fake_to_thread(
        func: Callable[..., object], /, *args: object, **kwargs: object
    ) -> DismissedProjectionSyncReport:
        calls.append((func.__name__, args, kwargs))
        return DismissedProjectionSyncReport(synced=True)

    monkeypatch.setattr(maintenance_mod.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(maintenance_mod.time, "monotonic", lambda: 5000.0)
    return calls


_MAINTAIN = "maintain_agent_artifact_index_active_tier"
_SYNC = "sync_dismissed_agent_artifact_index_report"


@pytest.mark.parametrize("last_mono", [0.0, 4999.0])
def test_cleanup_maintenance_is_skipped_until_the_interval_passed(
    monkeypatch: pytest.MonkeyPatch, last_mono: float
) -> None:
    """Before the startup sync (0.0) or within the hour, nothing is queued."""
    app = _FakeApp()
    _record_worker_calls(monkeypatch)
    app._artifact_index_maintenance_last_mono = last_mono

    app._schedule_active_tier_maintenance()

    assert app._scheduled == []
    assert app._artifact_index_tier_maintenance_requested is False


@pytest.mark.asyncio
async def test_cleanup_maintenance_runs_alone_and_once_for_a_burst(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp()
    calls = _record_worker_calls(monkeypatch)
    app._artifact_index_maintenance_last_mono = 1000.0

    for _ in range(3):
        app._schedule_active_tier_maintenance()
    assert len(app._scheduled) == 1
    await app._scheduled.pop(0)()

    assert calls == [(_MAINTAIN, (), {})]
    assert app._artifact_index_maintenance_last_mono == 5000.0
    assert app._artifact_index_maintenance_running is False
    app._schedule_active_tier_maintenance()
    assert app._scheduled == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sync_first", [True, False])
async def test_cleanup_maintenance_keeps_a_pending_forced_sync(
    monkeypatch: pytest.MonkeyPatch, sync_first: bool
) -> None:
    """The queued sync keeps its own request and does the maintenance itself."""
    app = _FakeApp()
    calls = _record_worker_calls(monkeypatch)
    app._artifact_index_maintenance_last_mono = 1000.0
    if not sync_first:
        app._schedule_active_tier_maintenance()
    app._schedule_artifact_index_maintenance(
        dismissed={_ID1}, force=True, source="loader_cleanup"
    )
    if sync_first:
        app._schedule_active_tier_maintenance()
    assert app._artifact_index_maintenance_pending_request == (
        {_ID1},
        None,
        True,
        "loader_cleanup",
    )

    await app._scheduled.pop(0)()

    assert calls == [
        (
            _SYNC,
            ({_ID1},),
            {"added": None, "force": True, "run_active_tier_maintenance": True},
        )
    ]
    assert app._scheduled == []
    assert app._artifact_index_maintenance_running is False


@pytest.mark.asyncio
async def test_cleanup_maintenance_waits_for_navigation_and_the_schema_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp()
    calls = _record_worker_calls(monkeypatch)
    app._artifact_index_maintenance_last_mono = 1000.0
    app._artifact_index_schema_bypass = True

    app._schedule_active_tier_maintenance()
    assert app._scheduled == []

    app._artifact_index_schema_bypass = False
    app._resume_artifact_index_maintenance_after_schema_rebuild()
    navigating = [True]
    monkeypatch.setattr(app._nav_gate, "is_navigating", lambda: navigating[0])
    await app._scheduled.pop(0)()
    assert calls == []
    assert len(app._timer_calls) == 1

    navigating[0] = False
    app._timer_calls.pop()[1]()
    await app._scheduled.pop(0)()
    assert [name for name, _args, _kwargs in calls] == [_MAINTAIN]


@pytest.mark.asyncio
async def test_cleanup_during_a_running_sync_does_not_repeat_the_maintenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp()
    calls = _record_worker_calls(monkeypatch)
    app._artifact_index_maintenance_last_mono = 1000.0
    worker = maintenance_mod.asyncio.to_thread

    async def cleanup_finishes_meanwhile(
        func: Callable[..., object], /, *args: object, **kwargs: object
    ) -> object:
        app._schedule_active_tier_maintenance()
        return await worker(func, *args, **kwargs)

    monkeypatch.setattr(
        maintenance_mod.asyncio, "to_thread", cleanup_finishes_meanwhile
    )
    app._schedule_artifact_index_maintenance(dismissed={_ID1}, source="apply")
    while app._scheduled:
        await app._scheduled.pop(0)()

    assert [name for name, _args, _kwargs in calls] == [_SYNC]
    assert app._artifact_index_maintenance_running is False
