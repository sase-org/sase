"""Drain launch observation confirms replacements without blocking moves."""

from __future__ import annotations

from pathlib import Path

from sase.agent._drain_observe import DrainLaunchObserver, DrainProgressReporter
from sase.agent._drain_types import DrainRoute, ProviderDrainMove
from sase.agent._restart_observe import RestartStepEvent
from sase.agent.restart import AgentRestartOutcome
from sase.integrations._agent_list_entry_models import AgentWaitInfo
from tests._agent_restart_helpers import dummy_plan, successful_kill
from tests._live_list_entry_helpers import live_entry


class _Clock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _move(tmp_path: Path, name: str) -> ProviderDrainMove:
    return ProviderDrainMove(
        name=name,
        presented_name=name,
        project="gh_sase-org__sase",
        status="RUNNING",
        route=DrainRoute(kind="reroute", target_provider="codex", target_model="gpt-5"),
        restart_plan=dummy_plan(tmp_path / name, name=name),
    )


def _ok(name: str, artifacts_dir: str, pid: int) -> AgentRestartOutcome:
    return AgentRestartOutcome(
        status="ok",
        name=name,
        stop_action="killed",
        stop_result=successful_kill(),
        launched_pid=pid,
        launched_artifacts_dir=artifacts_dir,
    )


def test_confirms_fourth_move_during_fifth(tmp_path: Path) -> None:
    clock = _Clock()
    fourth_dir = str(tmp_path / "fourth")
    fifth_dir = str(tmp_path / "fifth")
    rows = {
        fourth_dir: live_entry(
            name="sase-1yx.10",
            artifacts_dir=fourth_dir,
            pid=410,
            wait=AgentWaitInfo(wait_for=("sase-1yx.8",)),
        )
    }

    def lookup(directories: object) -> dict[str, object]:
        return {path: rows[path] for path in directories if path in rows}

    observer = DrainLaunchObserver(
        clock=clock, sleeper=clock.advance, lookup=lookup, poll_interval=3.0
    )
    fourth = observer.track(
        4,
        _move(tmp_path, "sase-1yx.10"),
        _ok("sase-1yx.10", fourth_dir, 410),
    )
    assert fourth.observation is not None
    assert fourth.observation.confirmed is False
    observer.poll()
    fourth = observer.attach(4, fourth)
    assert fourth.observation is not None
    assert fourth.observation.confirmed is True
    assert fourth.observation.status == "WAITING"
    assert fourth.observation.summary is not None
    assert "waiting for .8" in fourth.observation.summary
    fifth = observer.track(
        5,
        _move(tmp_path, "sase-1yx.11"),
        _ok("sase-1yx.11", fifth_dir, 411),
    )
    latest = observer.latest_confirmation_text(context_name="sase-1yx.11")
    assert latest is not None
    assert "sase-1yx.10" in latest or ".10" in latest
    assert fifth.observation is not None
    assert fifth.observation.confirmed is False


def test_name_reuse_with_different_pid_stays_unconfirmed(tmp_path: Path) -> None:
    clock = _Clock()
    directory = str(tmp_path / "reuse")
    found = live_entry(name="sase-1yx.10", artifacts_dir=directory, pid=999)

    def lookup(_directories: object) -> dict[str, object]:
        return {directory: found}

    observer = DrainLaunchObserver(
        clock=clock, sleeper=clock.advance, lookup=lookup, poll_interval=0.1
    )
    result = observer.track(
        1, _move(tmp_path, "sase-1yx.10"), _ok("sase-1yx.10", directory, 410)
    )
    observer.poll()
    result = observer.attach(1, result)
    assert result.observation is not None
    assert result.observation.confirmed is False


def test_failed_lookup_leaves_move_ok_and_unconfirmed(tmp_path: Path) -> None:
    clock = _Clock()

    def lookup(_directories: object) -> dict[str, object]:
        raise RuntimeError("scan exploded")

    observer = DrainLaunchObserver(
        clock=clock, sleeper=clock.advance, lookup=lookup, poll_interval=0.1
    )
    result = observer.track(
        1,
        _move(tmp_path, "sase-1yx.10"),
        _ok("sase-1yx.10", str(tmp_path / "dir"), 410),
    )
    observer.poll()
    result = observer.attach(1, result)
    assert result.status == "ok"
    assert result.observation is not None
    assert result.observation.confirmed is False


def test_shutdown_is_bounded_without_real_sleep(tmp_path: Path) -> None:
    clock = _Clock()
    sleeps: list[float] = []

    def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(seconds)

    observer = DrainLaunchObserver(
        clock=clock,
        sleeper=sleeper,
        lookup=lambda _d: {},
        poll_interval=3.0,
        grace_seconds=2.0,
    )
    observer.track(
        1,
        _move(tmp_path, "sase-1yx.10"),
        _ok("sase-1yx.10", str(tmp_path / "dir"), 410),
    )
    observer.shutdown()
    assert sum(sleeps) <= 2.0 + 1e-9
    assert clock.now <= 1_002.0 + 1e-9


def test_starting_is_not_confirmation(tmp_path: Path) -> None:
    clock = _Clock()
    directory = str(tmp_path / "starting")
    found = live_entry(
        name="sase-1yx.10",
        artifacts_dir=directory,
        pid=410,
        status="STARTING",
        status_bucket="Starting",
    )
    observer = DrainLaunchObserver(
        clock=clock,
        sleeper=clock.advance,
        lookup=lambda _d: {directory: found},
        poll_interval=0.1,
    )
    result = observer.track(
        1, _move(tmp_path, "sase-1yx.10"), _ok("sase-1yx.10", directory, 410)
    )
    observer.poll()
    result = observer.attach(1, result)
    assert result.observation is not None
    assert result.observation.confirmed is False


def test_progress_reporter_coalesces_and_keeps_confirmation() -> None:
    clock = _Clock()
    lines: list[str] = []
    reporter = DrainProgressReporter(sink=lines.append, clock=clock, total=5)
    move = ProviderDrainMove(
        name="sase-1yx.10",
        presented_name="sase-1yx.10",
        project="sase",
        status="RUNNING",
        route=DrainRoute(kind="reroute", target_provider="codex", target_model="gpt-5"),
        restart_plan=dummy_plan(Path("/tmp/sase-1yx.10"), name="sase-1yx.10"),
    )
    reporter.on_move_start(4, move)
    reporter.on_step_event(RestartStepEvent(kind="start", name="launched"))
    clock.advance(2.1)
    reporter.on_step_event(
        RestartStepEvent(kind="finish", name="launched", outcome="ok", elapsed_ms=2100)
    )
    reporter.on_confirmation(".10 relaunched on Codex · waiting for .8")
    reporter.on_confirmation(".10 relaunched on Codex · waiting for .8")
    assert lines[-1].startswith("4/5 · sase-1yx.10")
    assert "launched 2.1s" in lines[-1]
    assert ".10 relaunched on Codex · waiting for .8" in lines[-1]
    assert lines.count(lines[-1]) == 1
