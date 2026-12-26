"""Process signalling helpers for TUI agent kills."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal

from sase.core.stop_notes import UNSAVED_STOP_NOTE

from ._kill_persistence import KillKind

if TYPE_CHECKING:
    from ...models import Agent

KillProcessOutcome = Literal["signalled", "skipped", "failed"]


class AgentKillProcessMixin:
    """Mixin for immediate agent signalling and kill notifications.

    The TUI only sends the immediate SIGTERM. Escalation to SIGKILL, the sweep
    of processes that left the runner's group, and verification of death run in
    the durable persist-cleanup proc, which survives the TUI.
    """

    def _kill_process_group(
        self,
        pid: int,
        *,
        artifacts_dir: str | None = None,
        reason: str | None = None,
    ) -> KillProcessOutcome:
        """Send the immediate SIGTERM to an agent and record the kill intent.

        Args:
            pid: Process ID to signal.

        Returns:
            ``signalled`` when sent or already stopped, ``skipped`` when the
            gate guard refused it, and ``failed`` on an error.
        """
        from . import _killing as killing_compat

        result = killing_compat.request_user_kill(
            pid,
            artifacts_dir=artifacts_dir,
            source="ace_tui",
            reason=reason,
            wait=False,
            background=False,
            killpg=killing_compat.os.killpg,
        )
        if not result.request_saved and result.status == "killed":
            self.notify(UNSAVED_STOP_NOTE, severity="warning")  # type: ignore[attr-defined]
        if result.status == "gate_protected":
            # Nothing was signalled on purpose: report a skip, not a failure.
            self.notify(  # type: ignore[attr-defined]
                f"Skipped PID {pid}: it belongs to a running gate decision",
                severity="warning",
            )
            return "skipped"
        if result.success:
            return "signalled"
        if result.status == "permission_denied":
            self.notify(  # type: ignore[attr-defined]
                f"Permission denied killing PID {pid}", severity="error"
            )
            return "failed"
        if result.status == "already_stopped":
            return "signalled"
        self.notify(  # type: ignore[attr-defined]
            f"Failed killing PID {pid}: {result.error or result.status}",
            severity="error",
        )
        return "failed"

    def _kill_agent_process_group(self, agent: Agent) -> KillProcessOutcome:
        if agent.pid is None:
            return "signalled"
        artifacts_dir = agent.artifacts_dir or agent.get_artifacts_dir()
        return self._kill_process_group(
            agent.pid,
            artifacts_dir=artifacts_dir,
            reason=agent.display_name,
        )

    def _escalate_kills_without_cleanup_proc(self, agents: Iterable[Agent]) -> None:
        """Escalate on daemon threads when no durable proc took over.

        Used only when the persist-cleanup proc was rejected, so a kill never
        ends with nothing to escalate a SIGTERM that the agent ignored. The
        threads die with the TUI; the durable proc is the real owner.
        """
        from . import _killing as killing_compat

        for agent in agents:
            if agent.pid is None:
                continue
            killing_compat.escalate_user_kill_in_background(
                agent.pid,
                artifacts_dir=agent.artifacts_dir or agent.get_artifacts_dir(),
            )

    def _notify_killed_agent(self, agent: Agent, kind: KillKind) -> None:
        """Emit kill notification message for an already-signaled process."""
        if agent.pid is None:
            return
        from ._archive_shelf import archive_dismissal_toast_suffix

        suffix = archive_dismissal_toast_suffix()
        if kind == "workflow":
            self.notify(f"Killed workflow (PID {agent.pid}){suffix}")  # type: ignore[attr-defined]
            return
        if kind == "hook":
            self.notify(f"Killed hook agent (PID {agent.pid}){suffix}")  # type: ignore[attr-defined]
            return
        if kind == "mentor":
            self.notify(f"Killed mentor agent (PID {agent.pid}){suffix}")  # type: ignore[attr-defined]
            return
        if kind == "crs":
            self.notify(f"Killed CRS agent (PID {agent.pid}){suffix}")  # type: ignore[attr-defined]
            return
        self.notify(f"Killed agent (PID {agent.pid}){suffix}")  # type: ignore[attr-defined]
