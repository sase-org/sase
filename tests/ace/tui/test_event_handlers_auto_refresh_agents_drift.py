"""Event-driven auto-refresh gating tests for Agents index and pulse drift."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.core.agent_artifact_index_cursor import AgentArtifactIndexChangeCursor

from ._event_handlers_dirty_flags_helpers import (
    _FakeApp,
    _axe_kinded_snapshot,
    seed_kinded_surface_tokens,
)


@pytest.mark.asyncio
async def test_agents_index_drift_queues_exact_cursor_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp(watcher_active=True)
    app.current_tab = "agents"
    app._complete_delta_synchronously = False
    app._agent_artifact_index_change_cursor = AgentArtifactIndexChangeCursor(
        "epoch-1", 3
    )
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    bumped: list[str] = []
    app._bump_agents_capacity_generation = lambda: bumped.append("capacity")
    app._probed_surface_tokens = _axe_kinded_snapshot(index=4)
    artifact_dir = Path("/tmp/projects/demo/artifacts/run-a")
    deleted_dir = Path("/tmp/projects/demo/artifacts/run-b")
    scheduled_deleted_dirs: list[tuple[Path, ...]] = []
    schedule_delta = app._schedule_agent_artifact_delta_refresh

    def capture_deleted_dirs(
        artifact_dirs: list[Path],
        *,
        source: str = "unknown",
        on_complete: Callable[[], None] | None = None,
        deleted_artifact_dirs: list[Path] | None = None,
    ) -> None:
        scheduled_deleted_dirs.append(tuple(deleted_artifact_dirs or ()))
        schedule_delta(
            artifact_dirs,
            source=source,
            on_complete=on_complete,
            deleted_artifact_dirs=deleted_artifact_dirs,
        )

    app._schedule_agent_artifact_delta_refresh = capture_deleted_dirs
    from sase.ace.tui.actions.event_refresh import _auto_refresh_surface_agents
    from sase.core.agent_artifact_index_cursor import AgentArtifactIndexChanges

    queried: list[AgentArtifactIndexChangeCursor | None] = []

    def query(
        cursor: AgentArtifactIndexChangeCursor | None,
    ) -> AgentArtifactIndexChanges:
        queried.append(cursor)
        if cursor == AgentArtifactIndexChangeCursor("epoch-1", 8):
            return AgentArtifactIndexChanges(
                cursor=cursor,
                artifact_dirs=(),
                deleted_dirs=(),
                dismissed_changed=False,
                overflow=False,
            )
        return AgentArtifactIndexChanges(
            cursor=AgentArtifactIndexChangeCursor("epoch-1", 8),
            artifact_dirs=(artifact_dir,),
            deleted_dirs=(deleted_dir,),
            dismissed_changed=False,
            overflow=False,
        )

    monkeypatch.setattr(
        _auto_refresh_surface_agents,
        "query_agent_artifact_index_changes_since",
        query,
    )

    await app._run_auto_refresh()

    assert queried == [AgentArtifactIndexChangeCursor("epoch-1", 3)]
    assert "agents" not in app.refresh_calls
    assert app.delta_requests == [("watcher", (artifact_dir, deleted_dir))]
    assert scheduled_deleted_dirs == [(deleted_dir,)]
    assert app._agent_artifact_index_change_cursor == AgentArtifactIndexChangeCursor(
        "epoch-1", 8
    )
    assert bumped == []
    assert app._last_completed_surface_tokens["agents"] == (
        app._probed_surface_tokens.agents
    )

    # A TUI delta load may touch the index file. If the content cursor has no
    # newer row, acknowledge that token movement without another load.
    app._delta_callbacks.pop()()
    app._probed_surface_tokens = _axe_kinded_snapshot(index=5)
    await app._run_auto_refresh()

    assert queried == [
        AgentArtifactIndexChangeCursor("epoch-1", 3),
        AgentArtifactIndexChangeCursor("epoch-1", 8),
    ]
    assert app.refresh_calls.count("agents") == 0
    assert app.delta_requests == [("watcher", (artifact_dir, deleted_dir))]


@pytest.mark.asyncio
async def test_agents_quiet_tick_does_not_query_index_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp(watcher_active=True)
    app._agent_artifact_index_change_cursor = AgentArtifactIndexChangeCursor(
        "epoch-1", 8
    )
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    from sase.ace.tui.actions.event_refresh import _auto_refresh_surface_agents

    def fail_if_queried(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a quiet tick queried the agent index cursor")

    monkeypatch.setattr(
        _auto_refresh_surface_agents,
        "query_agent_artifact_index_changes_since",
        fail_if_queried,
    )

    await app._run_auto_refresh()

    assert "agents" not in app.refresh_calls


@pytest.mark.asyncio
async def test_agents_cursor_overflow_runs_one_broad_load_then_reanchors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp(watcher_active=True)
    app.current_tab = "agents"
    app._agent_artifact_index_change_cursor = AgentArtifactIndexChangeCursor(
        "old-epoch", 3
    )
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    app._probed_surface_tokens = _axe_kinded_snapshot(index=4)
    from sase.ace.tui.actions.event_refresh import _auto_refresh_surface_agents
    from sase.core.agent_artifact_index_cursor import AgentArtifactIndexChanges

    queried: list[AgentArtifactIndexChangeCursor | None] = []

    def query(
        cursor: AgentArtifactIndexChangeCursor | None,
    ) -> AgentArtifactIndexChanges:
        queried.append(cursor)
        if cursor is None:
            return AgentArtifactIndexChanges(
                cursor=AgentArtifactIndexChangeCursor("new-epoch", 20),
                artifact_dirs=(),
                deleted_dirs=(),
                dismissed_changed=False,
                overflow=True,
            )
        return AgentArtifactIndexChanges(
            cursor=AgentArtifactIndexChangeCursor("new-epoch", 21),
            artifact_dirs=(),
            deleted_dirs=(),
            dismissed_changed=False,
            overflow=True,
        )

    monkeypatch.setattr(
        _auto_refresh_surface_agents,
        "query_agent_artifact_index_changes_since",
        query,
    )

    await app._run_auto_refresh()

    assert queried == [
        AgentArtifactIndexChangeCursor("old-epoch", 3),
        None,
    ]
    assert app.refresh_calls.count("agents") == 1
    assert app._agent_artifact_index_change_cursor == AgentArtifactIndexChangeCursor(
        "new-epoch", 20
    )


@pytest.mark.asyncio
async def test_agents_index_only_loads_without_watcher() -> None:
    app = _FakeApp(watcher_active=False)
    app.current_tab = "agents"
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    bumped: list[str] = []
    app._bump_agents_capacity_generation = lambda: bumped.append("capacity")
    app._probed_surface_tokens = _axe_kinded_snapshot(index=4)

    await app._run_auto_refresh()

    assert "agents" in app.refresh_calls
    assert bumped == ["capacity"]
    assert app._last_completed_surface_tokens["agents"] == (
        app._probed_surface_tokens.agents
    )


@pytest.mark.asyncio
async def test_agents_index_only_loads_when_watcher_is_dead() -> None:
    app = _FakeApp(watcher_active=True)
    app.current_tab = "agents"
    app._fs_watcher = SimpleNamespace(is_alive=lambda: False)
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    bumped: list[str] = []
    app._bump_agents_capacity_generation = lambda: bumped.append("capacity")
    app._probed_surface_tokens = _axe_kinded_snapshot(index=4)

    assert app._watcher_active() is False
    await app._run_auto_refresh()

    assert "agents" in app.refresh_calls
    assert bumped == ["capacity"]
    assert app._last_completed_surface_tokens["agents"] == (
        app._probed_surface_tokens.agents
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["artifacts", "membership"])
async def test_agents_non_index_drift_loads_with_watcher(field: str) -> None:
    app = _FakeApp(watcher_active=True)
    app.current_tab = "agents"
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    app._probed_surface_tokens = _axe_kinded_snapshot(**{field: 8})

    await app._run_auto_refresh()

    assert "agents" in app.refresh_calls


@pytest.mark.asyncio
async def test_agents_pulse_only_skips_with_watcher() -> None:
    app = _FakeApp(watcher_active=True)
    app.current_tab = "agents"
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    previous = app._last_completed_surface_tokens["agents"]
    bumped: list[str] = []
    app._bump_agents_capacity_generation = lambda: bumped.append("capacity")
    app._probed_surface_tokens = _axe_kinded_snapshot(pulse=8)

    await app._run_auto_refresh()

    assert "agents" not in app.refresh_calls
    assert bumped == []
    assert app._last_completed_surface_tokens["agents"] == previous


@pytest.mark.asyncio
async def test_agents_pulse_only_loads_without_watcher() -> None:
    app = _FakeApp(watcher_active=False)
    app.current_tab = "agents"
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    bumped: list[str] = []
    app._bump_agents_capacity_generation = lambda: bumped.append("capacity")
    app._probed_surface_tokens = _axe_kinded_snapshot(pulse=8)

    await app._run_auto_refresh()

    assert "agents" in app.refresh_calls
    assert bumped == ["capacity"]
    assert app._last_completed_surface_tokens["agents"] == (
        app._probed_surface_tokens.agents
    )


@pytest.mark.asyncio
async def test_agents_index_and_pulse_use_cursor_and_pulse_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _FakeApp(watcher_active=True)
    app.current_tab = "agents"
    app._agent_artifact_index_change_cursor = AgentArtifactIndexChangeCursor(
        "epoch-1", 1
    )
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    app._probed_surface_tokens = _axe_kinded_snapshot(index=4, pulse=8)
    from sase.ace.tui.actions.event_refresh import _auto_refresh_surface_agents
    from sase.core.agent_artifact_index_cursor import AgentArtifactIndexChanges

    queried: list[AgentArtifactIndexChangeCursor | None] = []

    def query(
        cursor: AgentArtifactIndexChangeCursor | None,
    ) -> AgentArtifactIndexChanges:
        queried.append(cursor)
        return AgentArtifactIndexChanges(
            cursor=AgentArtifactIndexChangeCursor("epoch-1", 1),
            artifact_dirs=(),
            deleted_dirs=(),
            dismissed_changed=False,
            overflow=False,
        )

    monkeypatch.setattr(
        _auto_refresh_surface_agents,
        "query_agent_artifact_index_changes_since",
        query,
    )

    await app._run_auto_refresh()

    assert "agents" not in app.refresh_calls
    assert queried == [AgentArtifactIndexChangeCursor("epoch-1", 1)]
    assert app._last_completed_surface_tokens["agents"] == (
        app._probed_surface_tokens.agents
    )


@pytest.mark.asyncio
async def test_watcher_dirty_agents_still_loads_when_index_also_drifted() -> None:
    """Explicit watcher dirtiness still triggers a broad Agents load."""
    app = _FakeApp(watcher_active=True)
    app.current_tab = "agents"
    seed_kinded_surface_tokens(app, _axe_kinded_snapshot())
    app._dirty_agents = True
    app._probed_surface_tokens = _axe_kinded_snapshot(index=4)

    await app._run_auto_refresh()

    assert "agents" in app.refresh_calls
