"""Self-heal phase tests: drift, pulses, and notification dedup."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from sase.ace.tui.actions.agents._notification_utils import (
    request_notification_agents_refresh,
)
from sase.ace.tui.actions.event_refresh._auto_refresh_self_heal import (
    CAPACITY_DRIFT_DELTA_MAX_DIRS,
    PULSE_BRIDGE_MAX_DIRS,
    bridge_project_pulse_to_delta,
)
from sase.ace.tui.actions.event_refresh._surface_tokens import SurfaceToken

from ._event_handlers_dirty_flags_helpers import (
    _FakeApp as RefreshFakeApp,
    _make_agent,
)
from tests._notification_toasts_helpers import (
    _FakeApp as NotifyFakeApp,
    _make as _make_notification,
)


def _agents_token(
    *,
    membership: int = 1,
    index: int = 1,
    artifacts: int = 1,
    pulse: int = 1,
) -> SurfaceToken:
    return SurfaceToken(
        surface="agents",
        parts=(
            ("/projects", True, membership, 1),
            ("/agent_artifact_index.sqlite", True, index, 8),
            ("/projects/proj/artifacts", True, artifacts, 1),
            ("/projects/proj/artifacts/.ace_refresh_pulse", True, pulse, 1),
        ),
        part_kinds=("membership", "index", "artifacts", "pulse"),
    )


def _pulse_app(
    tmp_path: Path,
    monkeypatch,
    agents: list,
) -> RefreshFakeApp:
    monkeypatch.setattr(
        "sase.core.paths.sase_projects_dir",
        lambda: tmp_path / "projects",
    )
    app = RefreshFakeApp(watcher_active=True)
    app._agents = list(agents)
    return app


def _live_agent(tmp_path: Path, project: str, name: str, *, status: str = "RUNNING"):
    artifacts_dir = tmp_path / "projects" / project / "artifacts" / "ace-run" / name
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    return _make_agent(
        status=status,
        cl_name=name,
        raw_suffix="20260722090000",
        artifacts_dir=str(artifacts_dir),
    )


def test_pulse_only_drift_enqueues_project_candidates(
    tmp_path: Path, monkeypatch
) -> None:
    """A pulse-only token change becomes a bounded exact delta, not a skip."""
    live = _live_agent(tmp_path, "proj", "agent-live")
    stale = _live_agent(tmp_path, "proj", "agent-stale", status="DONE")
    other = _live_agent(tmp_path, "other", "agent-other")
    app = _pulse_app(tmp_path, monkeypatch, [live, stale, other])
    app._last_completed_surface_tokens = {"agents": _agents_token(pulse=1)}

    bridge_project_pulse_to_delta(app, SimpleNamespace(agents=_agents_token(pulse=2)))

    assert app._dirty_agents is True
    assert tuple(app._dirty_agent_artifact_dirs) == (
        Path(
            str(tmp_path / "projects" / "proj" / "artifacts" / "ace-run" / "agent-live")
        ),
    )


def test_pulse_bridge_bounds_candidates(tmp_path: Path, monkeypatch) -> None:
    """A busy pulsed project contributes at most one rotating-batch slice."""
    agents = [
        _live_agent(tmp_path, "proj", f"agent-{index:03d}") for index in range(40)
    ]
    app = _pulse_app(tmp_path, monkeypatch, agents)
    app._last_completed_surface_tokens = {"agents": _agents_token(pulse=1)}

    bridge_project_pulse_to_delta(app, SimpleNamespace(agents=_agents_token(pulse=2)))

    assert len(app._dirty_agent_artifact_dirs) == PULSE_BRIDGE_MAX_DIRS


def test_pulse_bridge_ignores_non_pulse_drift(tmp_path: Path, monkeypatch) -> None:
    """Content drift still belongs to the broad path, not the bridge."""
    app = _pulse_app(tmp_path, monkeypatch, [_live_agent(tmp_path, "proj", "a")])
    app._last_completed_surface_tokens = {"agents": _agents_token()}

    changed = _agents_token(pulse=2, artifacts=2)
    bridge_project_pulse_to_delta(app, SimpleNamespace(agents=changed))

    assert tuple(app._dirty_agent_artifact_dirs) == ()
    assert app._dirty_agents is False


def test_pulse_bridge_ignores_unchanged_token(tmp_path: Path, monkeypatch) -> None:
    """No drift means no bridge enqueue."""
    app = _pulse_app(tmp_path, monkeypatch, [_live_agent(tmp_path, "proj", "a")])
    app._last_completed_surface_tokens = {"agents": _agents_token(pulse=1)}

    bridge_project_pulse_to_delta(app, SimpleNamespace(agents=_agents_token(pulse=1)))

    assert tuple(app._dirty_agent_artifact_dirs) == ()


def test_capacity_drift_enqueues_bounded_dirs() -> None:
    """A repeated drift feeds missing and stale dirs into the delta queue."""
    from sase.ace.tui.models._agent_runner_slot_types import RunnerCapacitySnapshot

    from tests.ace.tui._machine_capacity_report_feed_helpers import (
        FeedApp,
        make_report,
    )

    app = FeedApp(lambda: make_report(occupied=5.0))
    enqueued: list[list[Path]] = []
    dirtied: list[bool] = []
    app._enqueue_agent_artifact_delta_dirs = (  # type: ignore[attr-defined]
        lambda dirs: enqueued.append([Path(item) for item in dirs])
    )
    app._mark_agents_dirty = lambda: dirtied.append(True)  # type: ignore[attr-defined]
    roster_dirs = tuple(f"/tmp/roster/{index:02d}" for index in range(20))
    app._agent_runner_capacity_estimate = RunnerCapacitySnapshot(
        effective_limit=8,
        occupied_capacity=2.0,
        claim_artifact_dirs=roster_dirs,
    )

    app._machine_capacity_report = make_report(occupied=5.0)
    app._machine_capacity_report_generation = 1
    app._agents_capacity_estimate_generation = 1
    app._observe_machine_capacity_drift(source="test")
    assert enqueued == []

    app._machine_capacity_report_generation = 2
    app._agents_capacity_estimate_generation = 2
    app._observe_machine_capacity_drift(source="test")

    assert len(enqueued) == 1
    assert len(enqueued[0]) == CAPACITY_DRIFT_DELTA_MAX_DIRS
    assert enqueued[0] == [
        Path(item)
        for item in sorted([*roster_dirs, "/tmp/project/artifacts/worker"])[
            :CAPACITY_DRIFT_DELTA_MAX_DIRS
        ]
    ]
    assert dirtied == [True]
    drift = [
        record
        for record in app._telemetry_records
        if record["event"] == "capacity_drift"
    ]
    assert len(drift) == 1
    assert drift[0]["delta_enqueued"] == CAPACITY_DRIFT_DELTA_MAX_DIRS


def test_capacity_drift_enqueue_rate_limits() -> None:
    """A flapping estimate/report pair cannot keep the delta queue hot."""
    from sase.ace.tui.models._agent_runner_slot_types import RunnerCapacitySnapshot

    from tests.ace.tui._machine_capacity_report_feed_helpers import (
        FeedApp,
        make_report,
    )

    app = FeedApp(lambda: make_report(occupied=5.0))
    enqueued: list[list[Path]] = []
    app._enqueue_agent_artifact_delta_dirs = (  # type: ignore[attr-defined]
        lambda dirs: enqueued.append([Path(item) for item in dirs])
    )
    app._mark_agents_dirty = lambda: None  # type: ignore[attr-defined]
    app._agent_runner_capacity_estimate = RunnerCapacitySnapshot(
        effective_limit=8,
        occupied_capacity=2.0,
        claim_artifact_dirs=("/tmp/roster/worker",),
    )
    app._machine_capacity_report = make_report(occupied=5.0)

    for generation in (1, 2, 3):
        app._machine_capacity_report_generation = generation
        app._agents_capacity_estimate_generation = generation
        app._observe_machine_capacity_drift(source="test")
    assert len(enqueued) == 1

    app._capacity_drift_delta_mono -= 61.0
    app._capacity_drift_telemetry_mono -= 61.0
    app._machine_capacity_report_generation = 4
    app._agents_capacity_estimate_generation = 4
    app._observe_machine_capacity_drift(source="test")
    assert len(enqueued) == 2


def _notify_capture(
    app: NotifyFakeApp,
) -> tuple[list[tuple[tuple[Path, ...], str]], list[tuple[str, bool]]]:
    scheduled: list[tuple[tuple[Path, ...], str]] = []
    broad: list[tuple[str, bool]] = []
    app._schedule_agent_artifact_delta_refresh = (  # type: ignore[attr-defined]
        lambda dirs, *, source: scheduled.append((tuple(dirs), source))
    )
    app.request_agents_refresh = (  # type: ignore[attr-defined]
        lambda source, *, latest_only: broad.append((source, latest_only))
    )
    return scheduled, broad


def test_notification_burst_dedups_dirty_covered_dirs(tmp_path: Path) -> None:
    """A completion whose dirs are already queued schedules nothing new."""
    app = NotifyFakeApp()
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    agent = _make_agent(
        status="DONE",
        cl_name="dup-agent",
        raw_suffix="20260722090000",
        artifacts_dir=str(artifacts_dir),
    )
    app._agents = [agent]
    app._agents_with_children = [agent]  # type: ignore[attr-defined]
    app._dirty_agent_artifact_dirs = (artifacts_dir,)  # type: ignore[attr-defined]
    completion = _make_notification(
        action="JumpToAgent",
        sender="user-agent",
        action_data={"cl_name": "dup-agent", "raw_suffix": "20260722090000"},
    )
    scheduled, broad = _notify_capture(app)

    request_notification_agents_refresh(app, notifications=[completion])

    assert scheduled == []
    assert broad == []


def test_notification_burst_schedules_only_new_dirs(tmp_path: Path) -> None:
    """Unrelated in-flight work does not suppress genuinely new dirs."""
    app = NotifyFakeApp()
    wanted = tmp_path / "wanted"
    wanted.mkdir()
    covered = tmp_path / "covered"
    covered.mkdir()
    agent = _make_agent(
        status="DONE",
        cl_name="half-agent",
        raw_suffix="20260722090000",
        artifacts_dir=str(wanted),
    )
    app._agents = [agent]
    app._agents_with_children = [agent]  # type: ignore[attr-defined]
    app._agents_artifact_delta_scheduled = SimpleNamespace(  # type: ignore[attr-defined]
        artifact_dirs=[covered]
    )
    completion = _make_notification(
        action="JumpToAgent",
        sender="user-agent",
        action_data={"cl_name": "half-agent", "raw_suffix": "20260722090000"},
    )
    scheduled, broad = _notify_capture(app)

    request_notification_agents_refresh(app, notifications=[completion])

    assert scheduled == [((wanted,), "notification")]
    assert broad == []


def test_notification_chain_dedups_pending_ancestors(tmp_path: Path) -> None:
    """A settled member does not re-expand ancestors a pending delta owns."""
    app = NotifyFakeApp()
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    root_dir = tmp_path / "root"
    root_dir.mkdir()
    child_ts = "20260722090000"
    root_ts = "20260722080000"
    child = _make_agent(
        status="DONE",
        cl_name="chain-agent",
        raw_suffix=child_ts,
        parent_timestamp=root_ts,
        artifacts_dir=str(child_dir),
    )
    root = _make_agent(
        status="DONE",
        cl_name="chain-agent",
        raw_suffix=root_ts,
        artifacts_dir=str(root_dir),
    )
    app._agents = [child, root]
    app._agents_with_children = [child, root]  # type: ignore[attr-defined]
    app._agents_artifact_delta_pending = SimpleNamespace(  # type: ignore[attr-defined]
        artifact_dirs=[root_dir]
    )
    settlement = _make_notification(
        action="JumpToAgent",
        sender="epic-launch",
        action_data={
            "cl_name": "chain-agent",
            "raw_suffix": child_ts,
            "agent_session_root_suffix": root_ts,
        },
    )
    scheduled, broad = _notify_capture(app)

    request_notification_agents_refresh(app, notifications=[settlement])

    assert scheduled == [((child_dir,), "notification")]
    assert broad == []
