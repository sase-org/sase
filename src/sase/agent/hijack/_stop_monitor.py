"""Monitor-specific effects for the Agent Hijack stop transaction."""

from __future__ import annotations

from typing import Any

from sase.agent.hijack._stop_models import HijackTarget, StopDeps


def stop_monitor_target(target: HijackTarget, *, deps: StopDeps) -> Any:
    """Stop *target* through the identity-checked monitor stop.

    Returns that stop's result. ``sase.monitor`` imports ``sase.agent``, so its
    type cannot be named here.
    """
    from sase.monitor.exact_stop import ExactMonitor, stop_exact_monitor

    return stop_exact_monitor(
        ExactMonitor(
            monitor_id=target.monitor_id,
            project_name=target.project_name,
            artifacts_dir=target.artifacts_dir,
            timestamp=target.artifacts_timestamp,
            pid=target.pid,
            supervisor_identity=target.monitor_supervisor_identity,
        ),
        stopper=deps.stop_monitor,
    )


__all__ = ["stop_monitor_target"]
