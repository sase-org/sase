"""Delta-latency phase tests: countdown pump, prompt bounds, close catch-up."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.app import AceApp

from ._event_handlers_dirty_flags_helpers import (
    _FakeApp,
    set_fake_prompt_bar_mounted,
)


async def _wait_for_painted(page: Any, *texts: str, timeout: float = 5.0) -> None:
    """Poll the compositor screenshot until every *texts* entry is painted.

    ``expect_state("agent_count", 1)`` flips as soon as the roster lands, one
    compositor frame before the row is painted, so an immediate screenshot
    assert races the repaint. ``page.screen`` (``render_line``) stays blank
    under the fast test stylesheet, so the SVG export is the observable.
    """
    import asyncio

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        screenshot = page.app.export_screenshot()
        missing = [text for text in texts if text not in screenshot]
        if not missing:
            return
        assert loop.time() < deadline, f"never painted {missing} within {timeout}s"
        await page.pause(0.05)


async def _settled_agents_token_snapshot(
    page: Any,
    cwd_project_dir: Path,
    *,
    appear_timeout: float = 5.0,
    quiet: float = 1.0,
    timeout: float = 15.0,
) -> Any:
    """Return a surface-token snapshot once the Agents token has settled.

    Shortly after first paint, the selected row's detail-header readers
    create read-log lock files under ``projects/<cwd project>/``. That is
    real membership drift, and production correctly gives it a broad load,
    so an index-only baseline taken before those writes races them. Wait for
    the cwd project dir to appear (or give up after *appear_timeout* if no
    reader creates it), then for the token to stay unchanged for *quiet*
    seconds.
    """
    import asyncio

    app = page.app
    loop = asyncio.get_running_loop()
    appear_deadline = loop.time() + appear_timeout
    while not cwd_project_dir.exists() and loop.time() < appear_deadline:
        await page.pause(0.05)
    deadline = loop.time() + timeout
    snapshot = app._probe_surface_tokens()
    stable_since = loop.time()
    while loop.time() - stable_since < quiet:
        assert loop.time() < deadline, f"Agents token never settled in {timeout}s"
        await page.pause(0.1)
        current = app._probe_surface_tokens()
        if current.token_for("agents") != snapshot.token_for("agents"):
            snapshot = current
            stable_since = loop.time()
    return snapshot


def _dirty_dirs(count: int) -> tuple[Path, ...]:
    return tuple(Path(f"/tmp/artifacts/agent-{index}") for index in range(count))


def _seed_dirty(app: _FakeApp, count: int = 1) -> tuple[Path, ...]:
    dirs = _dirty_dirs(count)
    app._dirty_agents = True
    app._dirty_agent_artifact_dirs = dirs
    app._dirty_agent_artifact_fallback_reason = None
    return dirs


def test_auto_refresh_pumps_bounded_delta_while_prompt_active() -> None:
    """A small queued delta still applies while the composer is open."""
    app = _FakeApp(watcher_active=True)
    set_fake_prompt_bar_mounted(app, True)
    dirs = _seed_dirty(app, 1)

    app._on_auto_refresh()

    assert app.delta_requests == [("auto_refresh", dirs)]
    # Broad work stays deferred: no full auto-refresh task was spawned and no
    # broad agents load ran.
    assert "agents" not in app.refresh_calls
    assert "schedule_agents" not in app.refresh_calls


def test_auto_refresh_defers_oversized_delta_while_prompt_active() -> None:
    """An oversized queue waits for the prompt to close instead of typing."""
    app = _FakeApp(watcher_active=True)
    set_fake_prompt_bar_mounted(app, True)
    _seed_dirty(app, 17)

    app._on_auto_refresh()

    assert app.delta_requests == []
    assert app.refresh_calls == []
    assert app._dirty_agent_artifact_dirs != ()


def test_auto_refresh_skips_delta_with_fallback_while_prompt_active() -> None:
    """Fallback state never becomes an exact delta, prompt or not."""
    app = _FakeApp(watcher_active=True)
    set_fake_prompt_bar_mounted(app, True)
    _seed_dirty(app, 1)
    app._dirty_agent_artifact_fallback_reason = "unknown_watcher_path"

    app._on_auto_refresh()

    assert app.delta_requests == []
    assert app.refresh_calls == []


def test_countdown_pump_applies_queued_delta_when_idle() -> None:
    """The 1 s countdown schedules queued exact deltas without a broad load."""
    app = _FakeApp(watcher_active=True)
    dirs = _seed_dirty(app, 2)

    pumped = app._maybe_pump_queued_agent_deltas_from_tick(source="countdown")

    assert pumped is True
    assert app.delta_requests == [("countdown", dirs)]
    assert "agents" not in app.refresh_calls


def test_countdown_pump_skips_while_navigating() -> None:
    """The navigation gate holds the countdown pump until the burst ends."""
    app = _FakeApp(watcher_active=True)
    _seed_dirty(app, 1)
    app._nav_gate.record()

    pumped = app._maybe_pump_queued_agent_deltas_from_tick(source="countdown")

    assert pumped is False
    assert app.delta_requests == []
    assert app._dirty_agent_artifact_dirs != ()


def test_countdown_pump_bounds_delta_while_prompt_active() -> None:
    """The countdown honors the same fast-path row cap while composing."""
    app = _FakeApp(watcher_active=True)
    set_fake_prompt_bar_mounted(app, True)
    _seed_dirty(app, 17)

    pumped = app._maybe_pump_queued_agent_deltas_from_tick(source="countdown")

    assert pumped is False
    assert app.delta_requests == []


def test_countdown_tick_drives_delta_pump() -> None:
    """Wiring: the real 1 s tick reaches the delta pump on the Agents tab."""
    app = _FakeApp(watcher_active=True)
    app.current_tab = "agents"
    app._update_agents_info_panel = lambda: app.refresh_calls.append("info")  # type: ignore[method-assign]
    app._patch_agent_runtime_rows = lambda: None  # type: ignore[method-assign]
    app._poll_starting_agent_transitions = lambda: None  # type: ignore[method-assign]
    _seed_dirty(app, 1)

    app._on_countdown_tick()

    assert [source for source, _dirs in app.delta_requests] == ["countdown"]


def test_prompt_close_catchup_runs_auto_refresh() -> None:
    """A true prompt close (bar unmounted) fires a catch-up tick at once."""
    app = _FakeApp(watcher_active=True)
    set_fake_prompt_bar_mounted(app, False)
    calls: list[str] = []
    app._on_auto_refresh = lambda: calls.append("auto_refresh")  # type: ignore[method-assign]

    AceApp._note_prompt_closed(app)  # type: ignore[arg-type]

    assert calls == ["auto_refresh"]


def test_prompt_blur_with_bar_mounted_does_not_catch_up() -> None:
    """Blur with the bar still mounted stays on the bounded-delta path."""
    app = _FakeApp(watcher_active=True)
    set_fake_prompt_bar_mounted(app, True)
    calls: list[str] = []
    app._on_auto_refresh = lambda: calls.append("auto_refresh")  # type: ignore[method-assign]

    AceApp._note_prompt_closed(app)  # type: ignore[arg-type]

    assert calls == []


async def test_countdown_delta_repaints_row_and_manual_refresh_is_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mounted delta-latency: countdown applies a queued delta, ``rr`` is a noop.

    The startup disk loader is faked so the app installs one RUNNING row
    through the real startup pipeline. Real shortened timers then drive the
    production 1 s countdown pump while only the delta-loader boundary is
    stubbed to converge that row (the backend it stands for already
    recorded DONE). After the painted row converges within the 3 s freshness
    SLO, the real ``rr`` gesture (Refresh panel ``r`` + ``This tab`` ``r``)
    runs a production broad load that must change no visible row.
    """
    import asyncio
    from datetime import datetime
    from types import SimpleNamespace

    from sase.ace.testing import AcePage
    from sase.ace.tui.actions.agents import _loading as agents_loading
    from sase.ace.tui.models.agent import Agent, AgentType
    from sase.ace.tui.models.agent_loader import AgentLoadState

    def _agent(status: str) -> Agent:
        return Agent(
            agent_type=AgentType.RUNNING,
            cl_name="latency-probe-zz",
            project_file="/tmp/latency/project.sase",
            status=status,
            start_time=datetime(2026, 12, 21, 12, 0, 0),
            stop_time=(datetime(2026, 12, 21, 12, 0, 5) if status == "DONE" else None),
            agent_name="latency-probe-zz",
            raw_suffix="20261221120000",
            tribe="epic",
        )

    disk_agents: list[Agent] = [_agent("RUNNING")]
    disk_calls: list[str] = []
    load_state = AgentLoadState(
        tier="tier2",
        complete_history=True,
        artifact_source="source_scan",
        used_artifact_index=False,
    )

    def _fake_load_agents(*_args: object, **_kwargs: object) -> SimpleNamespace:
        disk_calls.append("read")
        return SimpleNamespace(
            all_agents=list(disk_agents),
            dismissed_from_loader=[],
            load_state=load_state,
        )

    monkeypatch.setattr(
        agents_loading, "load_agents_from_disk_with_state", _fake_load_agents
    )

    async with AcePage(query="!!!", size=(120, 40), initial_tab="agents") as page:
        app = page.app
        await page.expect_state("agent_count", 1)
        await _wait_for_painted(page, "latency-probe-zz", "RUNNING")

        applied_sources: list[str] = []

        async def _fake_delta(
            artifact_dirs: list[Path],
            *,
            source: str = "unknown",
            deleted_artifact_dirs: list[Path] | None = None,
        ) -> bool:
            del artifact_dirs, deleted_artifact_dirs
            applied_sources.append(source)
            # The backend this stands for already recorded DONE; converge the
            # fake disk with the painted row so the later broad load agrees.
            disk_agents[:] = [_agent("DONE")]
            for row in app._agents_with_children:
                if row.cl_name == "latency-probe-zz":
                    row.status = "DONE"
                    row.stop_time = datetime(2026, 12, 21, 12, 0, 5)
            # list_changed=True mirrors the production delta apply, which
            # rebuilds row contents (the default only repaints highlight).
            app._refresh_agents_display(list_changed=True)
            return True

        monkeypatch.setattr(app, "_load_agent_artifact_delta_async", _fake_delta)

        # Shortened real timers: the 1 s countdown pump runs every 0.1 s.
        app.set_interval(0.1, app._on_countdown_tick, name="test-countdown")

        # Simulate watcher delivery of one exact dirty dir.
        app._dirty_agents = True
        app._dirty_agent_artifact_dirs = (Path("/tmp/latency-probe-zz"),)
        app._dirty_agent_artifact_fallback_reason = None

        deadline = asyncio.get_running_loop().time() + 3.0
        while "DONE" not in app.export_screenshot():
            assert asyncio.get_running_loop().time() < deadline, (
                "queued delta did not repaint within the 3 s freshness SLO; "
                f"applied={applied_sources}"
            )
            await page.pause(0.1)
        assert applied_sources == ["countdown"]

        before = [(row.identity, row.status) for row in app._agents_with_children]
        reads_before_rr = len(disk_calls)
        await page.press("r")
        await page.pause()
        await page.press("r")
        load_deadline = asyncio.get_running_loop().time() + 10.0
        while len(disk_calls) <= reads_before_rr:
            assert asyncio.get_running_loop().time() < load_deadline, (
                "manual refresh never ran its broad load"
            )
            await page.pause(0.1)
        await page.pause()
        after = [(row.identity, row.status) for row in app._agents_with_children]
        assert after == before
        assert "DONE" in app.export_screenshot()


async def test_mounted_real_timer_routes_index_only_drift_to_delta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An index-only write reaches a mounted row through the real refresh timer."""
    import asyncio
    from datetime import datetime
    from types import SimpleNamespace

    from sase.ace.testing import AcePage
    from sase.ace.tui.actions.agents import _loading as agents_loading
    from sase.ace.tui.actions.event_refresh import _auto_refresh_surface_agents
    from sase.ace.tui.models.agent import Agent, AgentType
    from sase.ace.tui.models.agent_loader import AgentLoadState
    from sase.core.agent_artifact_index_cursor import (
        AgentArtifactIndexChangeCursor,
        AgentArtifactIndexChanges,
    )

    sase_home = tmp_path / "sase-home"
    artifacts_root = sase_home / "projects" / "demo" / "artifacts"
    artifacts_root.mkdir(parents=True)
    (sase_home / "projects" / "demo" / "demo.sase").write_text("name: demo\n")
    index_path = sase_home / "agent_artifact_index.sqlite"
    index_path.write_bytes(b"cursor-one")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SASE_HOME", str(sase_home))

    def _agent(status: str) -> Agent:
        return Agent(
            agent_type=AgentType.RUNNING,
            cl_name="index-only-probe-zz",
            project_file="/tmp/index-only/project.sase",
            status=status,
            start_time=datetime(2026, 12, 21, 12, 0, 0),
            stop_time=(datetime(2026, 12, 21, 12, 0, 5) if status == "DONE" else None),
            agent_name="index-only-probe-zz",
            raw_suffix="20261221120000",
            tribe="epic",
        )

    disk_agents: list[Agent] = [_agent("RUNNING")]
    disk_reads: list[str] = []
    load_state = AgentLoadState(
        tier="tier2",
        complete_history=True,
        artifact_source="source_scan",
        used_artifact_index=False,
    )

    def _fake_load_agents(*_args: object, **_kwargs: object) -> SimpleNamespace:
        disk_reads.append("read")
        return SimpleNamespace(
            all_agents=list(disk_agents),
            dismissed_from_loader=[],
            load_state=load_state,
        )

    monkeypatch.setattr(
        agents_loading, "load_agents_from_disk_with_state", _fake_load_agents
    )

    first_cursor = AgentArtifactIndexChangeCursor(epoch="mounted-epoch", seq=1)
    second_cursor = AgentArtifactIndexChangeCursor(epoch="mounted-epoch", seq=2)
    cursor_queries: list[AgentArtifactIndexChangeCursor | None] = []

    def _cursor_query(
        cursor: AgentArtifactIndexChangeCursor | None,
    ) -> AgentArtifactIndexChanges:
        cursor_queries.append(cursor)
        if cursor is None:
            return AgentArtifactIndexChanges(
                cursor=first_cursor,
                artifact_dirs=(),
                deleted_dirs=(),
                dismissed_changed=False,
                overflow=False,
            )
        return AgentArtifactIndexChanges(
            cursor=second_cursor,
            artifact_dirs=(Path("/tmp/index-only-probe-zz"),),
            deleted_dirs=(),
            dismissed_changed=False,
            overflow=False,
        )

    monkeypatch.setattr(
        _auto_refresh_surface_agents,
        "query_agent_artifact_index_changes_since",
        _cursor_query,
    )

    async with AcePage(query="!!!", size=(120, 40), initial_tab="agents") as page:
        app = page.app
        await page.expect_state("agent_count", 1)
        await _wait_for_painted(page, "index-only-probe-zz", "RUNNING")
        # The mounted harness owns the refresh pump but does not start the
        # host filesystem watcher. Publish its active state while keeping the
        # index-only writer outside any watched path.
        app._fs_watcher = SimpleNamespace(
            is_alive=lambda: True,
            stop=lambda: None,
        )
        assert app._watcher_active()
        app._accept_surface_token(
            "agents",
            await _settled_agents_token_snapshot(
                page, sase_home / "projects" / tmp_path.name
            ),
        )
        app._agent_artifact_index_change_cursor = first_cursor

        applied_sources: list[str] = []

        async def _fake_delta(
            artifact_dirs: list[Path],
            *,
            source: str = "unknown",
            deleted_artifact_dirs: list[Path] | None = None,
        ) -> bool:
            assert artifact_dirs == [Path("/tmp/index-only-probe-zz")]
            assert deleted_artifact_dirs == []
            applied_sources.append(source)
            disk_agents[:] = [_agent("DONE")]
            for row in app._agents_with_children:
                if row.cl_name == "index-only-probe-zz":
                    row.status = "DONE"
                    row.stop_time = datetime(2026, 12, 21, 12, 0, 5)
            app._refresh_agents_display(list_changed=True)
            return True

        monkeypatch.setattr(app, "_load_agent_artifact_delta_async", _fake_delta)
        reads_before = len(disk_reads)
        app.set_interval(0.1, app._on_auto_refresh, name="test-index-only-auto-refresh")

        # Only the index token changes. The artifact watcher does not watch
        # SASE_HOME's index file, so there is no marker/inotify dirty event.
        index_path.write_bytes(b"cursor-two-with-a-different-size")
        deadline = asyncio.get_running_loop().time() + 3.0
        while "DONE" not in app.export_screenshot():
            assert asyncio.get_running_loop().time() < deadline, (
                "index cursor delta did not repaint within the 3 s freshness SLO; "
                f"queries={cursor_queries}, applied={applied_sources}"
            )
            await page.pause(0.1)

        assert cursor_queries == [first_cursor]
        assert app._agent_artifact_index_change_cursor == second_cursor
        assert applied_sources == ["watcher"]
        assert len(disk_reads) == reads_before
