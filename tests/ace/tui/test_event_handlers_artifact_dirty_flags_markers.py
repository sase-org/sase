"""Artifact marker and pulse dirty-flag routing tests."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from sase.ace.tui.actions._event_refresh import (
    AGENT_ARTIFACT_DELTA_QUEUE_LIMIT,
)

from ._event_handlers_dirty_flags_helpers import (
    _FakeApp,
    _surface_token_snapshot,
    assert_agent_refresh_work_has_runner,
)

__all__ = [
    "test_agent_directory_refresh_pulse_marks_agents_dirty_with_exact_dir",
    "test_agent_directory_refresh_pulse_schedules_exact_delta",
    "test_artifact_change_marks_agents_dirty_for_loader_visible_markers",
    "test_artifact_change_marks_all_surfaces_dirty",
    "test_artifact_change_marks_only_agents_dirty_for_done_marker",
    "test_artifact_day_shard_path_does_not_poison_deltas",
    "test_artifact_day_shard_path_does_not_poison_queued_delta",
    "test_artifact_delta_queue_accepts_large_runner_burst",
    "test_artifact_delta_queue_overflow_uses_broad_fallback",
    "test_artifact_month_shard_path_does_not_poison_deltas",
    "test_delta_dirs_arriving_during_broad_load_survive_acknowledgment",
    "test_exact_delta_ack_waits_for_apply_and_keeps_other_token_drift",
    "test_known_marker_change_schedules_artifact_delta_not_broad_load",
    "test_mixed_unmapped_artifact_path_keeps_mapped_delta",
    "test_project_refresh_pulses_do_not_mark_agents_dirty",
    "test_project_refresh_pulses_do_not_poison_queued_delta",
    "test_project_refresh_pulses_do_not_schedule_agents_load",
]


def test_artifact_change_marks_all_surfaces_dirty() -> None:
    """A coalesced inotify burst flips every dirty flag."""
    app = _FakeApp(watcher_active=True)
    app._on_artifact_change()
    assert app._dirty_patches is True
    assert app._dirty_agents is True
    assert app._dirty_axe is True
    assert app.refresh_calls == ["schedule_patches"]


def test_artifact_change_marks_only_agents_dirty_for_done_marker() -> None:
    app = _FakeApp(watcher_active=True)
    path = Path.home() / ".sase" / "projects" / "sase" / "artifacts" / "a" / "done.json"

    app._on_artifact_change((path,))

    assert app._dirty_agents is True
    assert app._dirty_agent_artifact_dirs == (path.parent,)
    assert app._dirty_agent_artifact_fallback_reason is None
    assert app._dirty_patches is False
    assert app.refresh_calls == []


@pytest.mark.parametrize(
    "marker_name",
    [
        "workflow_state.json",
        "prompt_step_001.json",
        "macros.json",
        "finalizer_result.json",
    ],
)
def test_artifact_change_marks_agents_dirty_for_loader_visible_markers(
    marker_name: str,
) -> None:
    app = _FakeApp(watcher_active=True)
    path = (
        Path.home()
        / ".sase"
        / "projects"
        / "sase"
        / "artifacts"
        / "ace-run"
        / "20260528120000"
        / marker_name
    )

    app._on_artifact_change((path,))

    assert app._dirty_agents is True
    assert app._dirty_agent_artifact_dirs == (path.parent,)
    assert app._dirty_patches is False
    assert app.refresh_calls == []


@pytest.mark.asyncio
async def test_known_marker_change_schedules_artifact_delta_not_broad_load() -> None:
    app = _FakeApp(watcher_active=True)
    path = (
        Path.home()
        / ".sase"
        / "projects"
        / "sase"
        / "artifacts"
        / "ace-run"
        / "20260528120000"
        / "done.json"
    )

    app._on_artifact_change((path,))
    await app._run_auto_refresh()

    assert app.refresh_calls == ["delta:watcher:1"]
    assert app.delta_requests == [("watcher", (path.parent,))]
    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_dirs == ()
    assert app._dirty_agent_artifact_fallback_reason is None


def test_project_refresh_pulses_do_not_mark_agents_dirty() -> None:
    app = _FakeApp(watcher_active=True)
    artifacts_root = Path.home() / ".sase" / "projects" / "sase" / "artifacts"
    project_pulse = artifacts_root / ".ace_refresh_pulse"
    legacy_month_pulse = artifacts_root / "ace-run" / "202605" / ".ace_refresh_pulse"

    app._on_artifact_change((project_pulse, legacy_month_pulse))

    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_dirs == ()
    assert app._dirty_agent_artifact_fallback_reason is None
    assert app._dirty_patches is False
    assert app.refresh_calls == []


@pytest.mark.asyncio
async def test_project_refresh_pulses_do_not_schedule_agents_load() -> None:
    app = _FakeApp(watcher_active=True)
    artifacts_root = Path.home() / ".sase" / "projects" / "sase" / "artifacts"
    project_pulse = artifacts_root / ".ace_refresh_pulse"
    legacy_month_pulse = artifacts_root / "ace-run" / "202605" / ".ace_refresh_pulse"

    app._on_artifact_change((project_pulse, legacy_month_pulse))
    await app._run_auto_refresh()

    assert app.refresh_calls == []
    assert app.delta_requests == []
    assert app._dirty_agents is False


def test_agent_directory_refresh_pulse_marks_agents_dirty_with_exact_dir() -> None:
    app = _FakeApp(watcher_active=True)
    path = (
        Path.home()
        / ".sase"
        / "projects"
        / "sase"
        / "artifacts"
        / "ace-run"
        / "202605"
        / "28"
        / "20260528120000"
        / ".ace_refresh_pulse"
    )

    app._on_artifact_change((path,))

    assert app._dirty_agents is True
    assert app._dirty_agent_artifact_dirs == (path.parent,)
    assert app._dirty_agent_artifact_fallback_reason is None
    assert app.refresh_calls == []


@pytest.mark.asyncio
async def test_agent_directory_refresh_pulse_schedules_exact_delta() -> None:
    app = _FakeApp(watcher_active=True)
    path = (
        Path.home()
        / ".sase"
        / "projects"
        / "sase"
        / "artifacts"
        / "ace-run"
        / "202605"
        / "28"
        / "20260528120000"
        / ".ace_refresh_pulse"
    )

    app._on_artifact_change((path,))
    await app._run_auto_refresh()

    assert app.refresh_calls == ["delta:watcher:1"]
    assert app.delta_requests == [("watcher", (path.parent,))]
    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_dirs == ()


@pytest.mark.asyncio
async def test_project_refresh_pulses_do_not_poison_queued_delta() -> None:
    app = _FakeApp(watcher_active=True)
    artifacts_root = Path.home() / ".sase" / "projects" / "sase" / "artifacts"
    project_pulse = artifacts_root / ".ace_refresh_pulse"
    legacy_month_pulse = artifacts_root / "ace-run" / "202605" / ".ace_refresh_pulse"
    marker = artifacts_root / "ace-run" / "20260528120000" / "done.json"

    app._on_artifact_change((project_pulse, legacy_month_pulse, marker))
    await app._run_auto_refresh()

    assert app.refresh_calls == ["delta:watcher:1"]
    assert app.delta_requests == [("watcher", (marker.parent,))]
    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_dirs == ()
    assert app._dirty_agent_artifact_fallback_reason is None


@pytest.mark.asyncio
async def test_artifact_month_shard_path_does_not_poison_deltas() -> None:
    app = _FakeApp(watcher_active=True)
    path = (
        Path.home() / ".sase" / "projects" / "sase" / "artifacts" / "ace-run" / "202605"
    )

    app._on_artifact_change((path,))
    await app._run_auto_refresh()

    assert app.refresh_calls == []
    assert app.delta_requests == []
    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_dirs == ()
    assert app._dirty_agent_artifact_fallback_reason is None
    assert app._agents_refresh_trace_records == []


@pytest.mark.asyncio
async def test_artifact_day_shard_path_does_not_poison_deltas() -> None:
    app = _FakeApp(watcher_active=True)
    path = (
        Path.home()
        / ".sase"
        / "projects"
        / "sase"
        / "artifacts"
        / "ace-run"
        / "202605"
        / "28"
    )

    app._on_artifact_change((path,))
    await app._run_auto_refresh()

    assert app.refresh_calls == []
    assert app.delta_requests == []
    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_dirs == ()
    assert app._dirty_agent_artifact_fallback_reason is None
    assert app._agents_refresh_trace_records == []


@pytest.mark.asyncio
async def test_artifact_day_shard_path_does_not_poison_queued_delta() -> None:
    app = _FakeApp(watcher_active=True)
    artifacts_root = Path.home() / ".sase" / "projects" / "sase" / "artifacts"
    day_shard = artifacts_root / "ace-run" / "202605" / "28"
    marker = (
        artifacts_root / "ace-run" / "202605" / "28" / "20260528120000" / "done.json"
    )

    app._on_artifact_change((day_shard, marker))
    await app._run_auto_refresh()

    assert app.refresh_calls == ["delta:watcher:1"]
    assert app.delta_requests == [("watcher", (marker.parent,))]
    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_dirs == ()
    assert app._dirty_agent_artifact_fallback_reason is None


@pytest.mark.asyncio
async def test_artifact_delta_queue_overflow_uses_broad_fallback() -> None:
    app = _FakeApp(watcher_active=True)
    paths = tuple(
        Path.home()
        / ".sase"
        / "projects"
        / "sase"
        / "artifacts"
        / "ace-run"
        / f"20260528{i:06d}"
        / "done.json"
        for i in range(AGENT_ARTIFACT_DELTA_QUEUE_LIMIT + 1)
    )

    app._on_artifact_change(paths)
    await app._run_auto_refresh()

    assert app.refresh_calls == ["agents"]
    assert app.delta_requests == []
    assert app._agents_refresh_trace_records[-1].fallback_reason == (
        "dirty_queue_overflow"
    )


@pytest.mark.parametrize("same_dir", [False, True])
@pytest.mark.asyncio
async def test_delta_dirs_arriving_during_broad_load_survive_acknowledgment(
    same_dir: bool,
) -> None:
    app = _FakeApp(watcher_active=True)
    artifacts_root = Path.home() / ".sase" / "projects" / "sase" / "artifacts"
    first_dir = artifacts_root / "ace-run" / "20260528120000"
    second_dir = (
        first_dir if same_dir else artifacts_root / "ace-run" / "20260528120001"
    )
    first_marker = first_dir / "done.json"
    second_marker = second_dir / "done.json"
    app._on_artifact_change((first_marker,))

    async def _load_agents_async() -> None:
        app.refresh_calls.append("agents")
        app._on_artifact_change((second_marker,))

    app._load_agents_async = _load_agents_async  # type: ignore[method-assign]
    reloaded: list[str] = []
    await app._refresh_auto_refresh_agent_surfaces(
        app._probed_surface_tokens,
        watcher_active=True,
        sanity_due=True,
        now_mono=time.monotonic(),
        project_labels_changed=False,
        refresh_counters=None,
        reloaded=reloaded,
        should_refresh=lambda _flag, surface: surface == "agents",
        record_reason=lambda _surface, _reason: None,
    )

    assert app.refresh_calls == ["agents"]
    assert reloaded == ["agents"]
    assert app._dirty_agent_artifact_dirs == (second_dir,)
    assert app._dirty_agents is True
    assert_agent_refresh_work_has_runner(app, retry_armed=True)


@pytest.mark.parametrize(
    ("agents_stamp", "expected_dirty"),
    [(1, False), (2, True)],
)
@pytest.mark.asyncio
async def test_exact_delta_ack_waits_for_apply_and_keeps_other_token_drift(
    agents_stamp: int,
    expected_dirty: bool,
) -> None:
    app = _FakeApp(watcher_active=True)
    app._complete_delta_synchronously = False
    app._probed_surface_tokens = _surface_token_snapshot(agents=agents_stamp)
    marker = (
        Path.home()
        / ".sase"
        / "projects"
        / "sase"
        / "artifacts"
        / "ace-run"
        / "20260528120000"
        / "done.json"
    )
    app._on_artifact_change((marker,))
    previous_token = app._last_completed_surface_tokens["agents"]

    await app._refresh_auto_refresh_agent_surfaces(
        app._probed_surface_tokens,
        watcher_active=True,
        sanity_due=False,
        now_mono=time.monotonic(),
        project_labels_changed=False,
        refresh_counters=None,
        reloaded=[],
        should_refresh=lambda _flag, surface: surface == "agents",
        record_reason=lambda _surface, _reason: None,
    )

    assert app._dirty_agents is True
    assert len(app._delta_callbacks) == 1
    assert app._last_completed_surface_tokens["agents"] is previous_token
    assert_agent_refresh_work_has_runner(app)

    app._delta_callbacks.pop()()

    assert app._dirty_agents is expected_dirty
    assert app._last_completed_surface_tokens["agents"] is previous_token
    if expected_dirty:
        assert "schedule_agents" in app.refresh_calls


@pytest.mark.asyncio
async def test_artifact_delta_queue_accepts_large_runner_burst() -> None:
    app = _FakeApp(watcher_active=True)
    paths = tuple(
        Path.home()
        / ".sase"
        / "projects"
        / "sase"
        / "artifacts"
        / "ace-run"
        / f"20260528{i:06d}"
        / "done.json"
        for i in range(96)
    )

    app._on_artifact_change(paths)
    await app._run_auto_refresh()

    assert AGENT_ARTIFACT_DELTA_QUEUE_LIMIT >= len(paths)
    assert app.refresh_calls == ["delta:watcher:96"]
    assert app.delta_requests == [("watcher", tuple(path.parent for path in paths))]
    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_fallback_reason is None


@pytest.mark.asyncio
async def test_mixed_unmapped_artifact_path_keeps_mapped_delta() -> None:
    app = _FakeApp(watcher_active=True)
    artifacts_root = Path.home() / ".sase" / "projects" / "sase" / "artifacts"
    unmapped_shard = artifacts_root / "ace-run" / "202605"
    mapped_marker = artifacts_root / "ace-run" / "20260528120000" / "done.json"

    app._on_artifact_change((unmapped_shard, mapped_marker))
    await app._run_auto_refresh()

    assert app.refresh_calls == ["delta:watcher:1"]
    assert app.delta_requests == [("watcher", (mapped_marker.parent,))]
    assert app._dirty_agents is False
    assert app._dirty_agent_artifact_dirs == ()
    assert app._dirty_agent_artifact_fallback_reason is None
    assert all(
        record.fallback_reason != "unknown_watcher_path"
        for record in app._agents_refresh_trace_records
    )
