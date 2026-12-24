"""Shared helpers for event handler dirty-flag tests."""

from __future__ import annotations

import time
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from sase.ace.tui.actions.event_handlers import EventHandlersMixin
from sase.ace.tui.actions.event_refresh._constants import FULL_SANITY_REFRESH_SECONDS
from sase.ace.tui.actions.event_refresh._surface_tokens import (
    SurfaceToken,
    SurfaceTokenSnapshot,
)
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.util.nav_gate import NavigationGate
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar


def assert_agent_refresh_work_has_runner(
    app: Any,
    *,
    retry_armed: bool = False,
) -> None:
    """Assert outstanding Agents work has an owner, runner, or wake-up."""
    outstanding = bool(
        getattr(app, "_dirty_agents", False)
        or getattr(app, "_dirty_agent_artifact_dirs", ())
        or getattr(app, "_dirty_agent_artifact_fallback_reason", None)
        or getattr(app, "_agents_refresh_pending", False)
        or getattr(app, "_agents_artifact_delta_pending", None)
        or getattr(app, "_agents_refresh_pending_callbacks", ())
    )
    has_runner = bool(
        getattr(app, "_agents_loading", False)
        or getattr(app, "_agents_refresh_scheduled", False)
        or getattr(app, "_agents_artifact_delta_scheduled", None)
        or getattr(app, "_auto_refresh_scheduled", False)
        or getattr(app, "_auto_refresh_running", False)
        or getattr(app, "delta_requests", ())
    )
    assert not outstanding or has_runner or retry_armed


def set_fake_prompt_bar_mounted(app: Any, mounted: bool) -> None:
    """Simulate a mounted prompt bar on a fake app.

    Phase ``tick-compare-skip``: ``_prompt_input_active`` reads the
    explicit ``_active_prompt_bar`` reference, not the DOM query, so the
    fake publishes both the reference and the ``_mounted_prompt_bar``
    flag the ``query`` stub consults.
    """
    app._mounted_prompt_bar = mounted
    app._active_prompt_bar = cast(
        "PromptInputBar | None",
        SimpleNamespace(is_mounted=True) if mounted else None,
    )


def _surface_token(
    surface: str,
    stamp: int = 1,
    *,
    parts: tuple[tuple[str, bool, int | None, int | None], ...] | None = None,
    part_kinds: tuple[str, ...] = (),
) -> SurfaceToken:
    if parts is None:
        parts = ((f"/{surface}", True, stamp, 1),)
    return SurfaceToken(
        surface=surface,
        parts=parts,
        part_kinds=part_kinds,
    )


def _axe_kinded_snapshot(
    *,
    pid: int = 1,
    status: int = 1,
    log: int = 1,
    service: int = 1,
    index: int = 1,
    pulse: int = 1,
    artifacts: int = 1,
    membership: int = 1,
) -> SurfaceTokenSnapshot:
    """Snapshot whose axe/agents parts carry consumer kinds for skip tests."""
    axe = _surface_token(
        "axe",
        parts=(
            ("/axe", True, membership, 1),
            ("/axe/pid", True, pid, 1),
            ("/axe/lumberjacks/hooks/status.json", True, status, 1),
            ("/axe/logs/output.log", True, log, 10),
            ("/service/status.json", True, service, 1),
        ),
        part_kinds=("membership", "pid", "status", "log", "service"),
    )
    agents = _surface_token(
        "agents",
        parts=(
            ("/projects", True, membership, 1),
            ("/agent_artifact_index.sqlite", True, index, 8),
            ("/projects/demo/artifacts", True, artifacts, 1),
            ("/projects/demo/artifacts/.ace_refresh_pulse", True, pulse, 1),
        ),
        part_kinds=("membership", "index", "artifacts", "pulse"),
    )
    return SurfaceTokenSnapshot(
        agents=agents,
        axe=axe,
        notifications=_surface_token("notifications"),
        patches=_surface_token("patches"),
        procs=_surface_token("procs"),
        tool_runs=_surface_token("tool_runs"),
    )


def _surface_token_snapshot(
    *,
    agents: int = 1,
    axe: int = 1,
    notifications: int = 1,
    patches: int = 1,
    procs: int = 1,
    tool_runs: int = 1,
    indeterminate: str | None = None,
) -> SurfaceTokenSnapshot:
    tokens = {
        "agents": _surface_token("agents", agents),
        "axe": _surface_token("axe", axe),
        "notifications": _surface_token("notifications", notifications),
        "patches": _surface_token("patches", patches),
        "procs": _surface_token("procs", procs),
        "tool_runs": _surface_token("tool_runs", tool_runs),
    }
    if indeterminate is not None:
        token = tokens[indeterminate]
        tokens[indeterminate] = SurfaceToken(
            surface=token.surface,
            parts=token.parts,
            indeterminate=True,
        )
    return SurfaceTokenSnapshot(
        agents=tokens["agents"],
        axe=tokens["axe"],
        notifications=tokens["notifications"],
        patches=tokens["patches"],
        procs=tokens["procs"],
        tool_runs=tokens["tool_runs"],
    )


def _completed_tokens(snapshot: SurfaceTokenSnapshot) -> dict[str, SurfaceToken]:
    tokens: dict[str, SurfaceToken] = {
        "agents": snapshot.agents,
        "axe": snapshot.axe,
        "notifications": snapshot.notifications,
        "patches": snapshot.patches,
        "procs": snapshot.procs,
    }
    if snapshot.tool_runs is not None:
        tokens["tool_runs"] = snapshot.tool_runs
    return tokens


def _make_agent(
    *,
    status: str = "RUNNING",
    cl_name: str = "agent",
    raw_suffix: str = "20260531120000",
    agent_type: AgentType = AgentType.RUNNING,
    parent_timestamp: str | None = None,
    step_type: str | None = None,
    artifacts_dir: str | None = None,
) -> Agent:
    return Agent(
        agent_type=agent_type,
        cl_name=cl_name,
        project_file="/tmp/test.sase",
        status=status,
        start_time=datetime(2026, 5, 31, 12, 0, 0),
        raw_suffix=raw_suffix,
        parent_timestamp=parent_timestamp,
        step_type=step_type,
        artifacts_dir=artifacts_dir,
    )


class _FakeAgentDetail:
    def __init__(self, refresh_calls: list[str]) -> None:
        self.panel_mode_label = "file"
        self.refreshed_agents: list[Agent] = []
        self._refresh_calls = refresh_calls

    def refresh_current_file(self, agent: Agent) -> None:
        self.refreshed_agents.append(agent)
        self._refresh_calls.append("file")

    def is_file_visible(self) -> bool:
        return self.panel_mode_label == "file"


class _FakeApp(EventHandlersMixin):
    """Minimal stand-in mirroring ``test_event_handlers_nav_gate``'s fake.

    Adds the watcher / dirty-flag knobs used by the Phase-7 auto-refresh
    gate so tests can drive the new event-driven path without spinning up
    a full :class:`AceApp`.
    """

    def __init__(
        self,
        *,
        watcher_active: bool,
        sdd_beads_dir: Path | None = None,
    ) -> None:
        self._nav_gate = NavigationGate(window_s=0.25)
        self.refresh_interval = 10
        self.sanity_refresh_interval = FULL_SANITY_REFRESH_SECONDS
        self._countdown_remaining = 10
        self._agents_loading = False
        self.current_tab = "agents"
        self.current_idx = 0
        self.current_attempt_number = None
        self._agents: list[Agent] = []
        self._prompt_context = None
        self._approve_prompt_context = None
        self._plan_feedback_context = None
        self._prompt_editor_suspended = False
        self._mounted_prompt_bar = False
        self._screen_stack: list[object] = [object()]
        self.screen = object()
        self._fs_watcher = object() if watcher_active else None
        self._sdd_beads_dir = sdd_beads_dir
        self._dirty_patches = False
        self._dirty_agents = False
        self._dirty_agent_artifact_dirs: tuple[Path, ...] = ()
        self._dirty_deleted_agent_artifact_dirs: tuple[Path, ...] = ()
        self._dirty_agent_artifact_fallback_reason: str | None = None
        self._expected_agent_artifact_deletions: dict[str, float] = {}
        self._expected_agent_artifact_deletions_lock = threading.Lock()
        self._dirty_axe = False
        self._dirty_notifications = False
        self._artifact_change_defer_pending = False
        self._last_full_sanity_refresh = time.monotonic()
        self._startup_deferred_loads_released = True
        self._startup_axe_surface_started = False
        self._axe_first_load_done = False
        self._axe_services_visited = False
        self._axe_last_apply_skipped = False
        self.axe_load_kwargs: list[dict[str, object]] = []
        self._probed_surface_tokens = _surface_token_snapshot()
        self._last_completed_surface_tokens = _completed_tokens(
            self._probed_surface_tokens
        )
        self.token_probe_calls = 0
        self._last_agents_load_mono = 0.0
        self._poll_agent_completions_result = False
        self.deferred_calls: list[tuple[float, Callable[[], Any]]] = []
        self.refresh_calls: list[str] = []
        self.refresh_requests: list[str] = []
        self.delta_requests: list[tuple[str, tuple[Path, ...]]] = []
        self._complete_delta_synchronously = True
        self._delta_callbacks: list[Callable[[], None]] = []
        self.delta_load_requests: list[tuple[str, tuple[Path, ...]]] = []
        self.delta_load_ok = True
        self._agents_refresh_trace_records: list[Any] = []
        self.agent_detail = _FakeAgentDetail(self.refresh_calls)

    def query(self, selector: type[PromptInputBar]) -> list[PromptInputBar]:
        if selector is PromptInputBar and self._mounted_prompt_bar:
            return [PromptInputBar()]
        return []

    def query_one(self, selector: str, _widget_type: object) -> Any:
        if selector == "#agent-detail-panel":
            return self.agent_detail
        raise LookupError(selector)

    def _probe_surface_tokens(self) -> SurfaceTokenSnapshot:
        self.token_probe_calls += 1
        return self._probed_surface_tokens

    def _get_selected_agent(self) -> Agent | None:
        if self._agents and 0 <= self.current_idx < len(self._agents):
            return self._agents[self.current_idx]
        return None

    def set_timer(self, delay: float, callback: Callable[[], Any]) -> None:
        self.deferred_calls.append((delay, callback))

    async def _load_axe_status_async(
        self,
        *,
        include_full_snapshots: bool | None = None,
        tail_all_chop_logs: bool = False,
    ) -> None:
        self.axe_load_kwargs.append(
            {
                "include_full_snapshots": include_full_snapshots,
                "tail_all_chop_logs": tail_all_chop_logs,
            }
        )
        self._axe_last_apply_skipped = False
        self.refresh_calls.append("axe")

    async def _poll_agent_completions(self) -> bool:
        self.refresh_calls.append("notifications")
        return self._poll_agent_completions_result

    async def _load_agents_async(self) -> None:
        self.refresh_calls.append("agents")

    async def _run_guarded_agents_refresh(
        self,
        operation: Callable[[], Any],
        *,
        source: str,
    ) -> bool:
        del source
        if self._agents_loading:
            self._schedule_agents_async_refresh(source="auto_refresh")
            return False
        self._agents_loading = True
        try:
            return await operation() is not False
        finally:
            self._agents_loading = False

    async def _load_agent_artifact_delta_async(
        self,
        artifact_dirs: list[Path],
        *,
        source: str = "unknown",
        deleted_artifact_dirs: list[Path] | None = None,
    ) -> bool:
        del deleted_artifact_dirs
        dirs = tuple(artifact_dirs)
        self.delta_load_requests.append((source, dirs))
        self.refresh_calls.append(f"delta-load:{source}:{len(dirs)}")
        return self.delta_load_ok

    async def _reload_and_reposition_async(self) -> None:
        self.refresh_calls.append("patches")

    def _schedule_agents_async_refresh(self, *, source: str = "unknown") -> None:
        del source
        self.refresh_calls.append("schedule_agents")

    def _schedule_agent_artifact_delta_refresh(
        self,
        artifact_dirs: list[Path],
        *,
        source: str = "unknown",
        on_complete: Callable[[], None] | None = None,
        deleted_artifact_dirs: list[Path] | None = None,
    ) -> None:
        del deleted_artifact_dirs
        dirs = tuple(artifact_dirs)
        self.delta_requests.append((source, dirs))
        self.refresh_calls.append(f"delta:{source}:{len(dirs)}")
        if on_complete is not None:
            self._delta_callbacks.append(on_complete)
            if self._complete_delta_synchronously:
                on_complete()

    def request_agents_refresh(
        self,
        source: str,
        *,
        debounce_ms: int = 150,
        latest_only: bool = True,
    ) -> None:
        del debounce_ms, latest_only
        self.refresh_calls.append(f"request_agents:{source}")
        self.refresh_requests.append(source)

    def _schedule_patches_async_refresh(self) -> None:
        self.refresh_calls.append("schedule_patches")

    def _request_active_artifacts_refresh(self) -> None:
        self.refresh_calls.append("artifacts")


def seed_kinded_surface_tokens(app: _FakeApp, snapshot: SurfaceTokenSnapshot) -> None:
    """Publish ``snapshot`` as both the probed and last-completed tokens."""
    app._probed_surface_tokens = snapshot
    app._last_completed_surface_tokens = _completed_tokens(snapshot)
