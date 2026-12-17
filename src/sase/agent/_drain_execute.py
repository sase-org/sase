"""Apply a planned provider drain.

Execution runs each move sequentially through
``sase.agent.restart.execute_agent_restart()``, which never raises for one
bad row — a ``kill_failed`` / ``wipe_failed`` / ``partial`` outcome is
collected and the drain continues. Sequential is deliberate: launch
admission and runner slots already throttle relaunches, and a parallel
storm would fight them.
"""

from __future__ import annotations

from collections.abc import Callable
import time

from sase.agent._drain_observe import (
    DEFAULT_GRACE_SECONDS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DrainLaunchObserver,
    DrainProgressReporter,
    compact_confirmation_text,
)
from sase.agent._drain_types import ProviderDrainOutcome, ProviderDrainPlan
from sase.agent._restart_observe import ClockFn, RestartStepEvent
from sase.agent.restart import AgentRestartOutcome, ProgressFn

SleeperFn = Callable[[float], None]


def execute_provider_drain(
    plan: ProviderDrainPlan,
    *,
    progress: ProgressFn | None = None,
    reporter: DrainProgressReporter | None = None,
    observer: DrainLaunchObserver | None = None,
    clock: ClockFn | None = None,
    sleeper: SleeperFn | None = None,
    start_ticker: bool = False,
) -> ProviderDrainOutcome:
    """Restart every move in *plan*, one at a time, and collect the results.

    *reporter* receives move and step events for Proc phase / CLI progress.
    Launch confirmation runs in *observer* (created when omitted) and never
    changes a move's success. Rich writes stay in the CLI layer.
    """
    from sase.agent.restart import execute_agent_restart

    monotonic = clock or time.monotonic
    sleep = sleeper or time.sleep
    launch_observer = observer or DrainLaunchObserver(
        clock=monotonic,
        sleeper=sleep,
        poll_interval=DEFAULT_POLL_INTERVAL_SECONDS,
        grace_seconds=DEFAULT_GRACE_SECONDS,
        start_ticker=start_ticker,
    )
    if reporter is not None:
        reporter.set_total(len(plan.moves))
    results: list[AgentRestartOutcome] = []
    try:
        for index, move in enumerate(plan.moves, start=1):
            if reporter is not None:
                reporter.on_move_start(index, move)

            def _on_step(event: RestartStepEvent, *, _index: int = index) -> None:
                if reporter is not None:
                    reporter.on_step_event(event)
                launch_observer.poll()

            result = execute_agent_restart(
                move.restart_plan,
                progress=progress,
                observer=_on_step,
                clock=monotonic,
            )
            result = launch_observer.track(index, move, result)
            launch_observer.poll()
            result = launch_observer.attach(index, result)
            if reporter is not None and result.observation is not None:
                launched_name = result.renamed_to or move.presented_name
                if result.observation.confirmed:
                    reporter.on_confirmation(
                        compact_confirmation_text(
                            launched_name=launched_name,
                            observation=result.observation,
                            context_name=move.presented_name,
                        )
                    )
                else:
                    reporter.on_confirmation(
                        launch_observer.latest_confirmation_text(
                            context_name=move.presented_name
                        )
                    )
            results.append(result)
        launch_observer.shutdown()
        results = [
            launch_observer.attach(index, result)
            for index, result in enumerate(results, start=1)
        ]
    finally:
        launch_observer.close()
    return ProviderDrainOutcome(plan=plan, results=tuple(results))
