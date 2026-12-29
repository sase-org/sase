"""Read the restart surface once per change, shared by the line and Details."""

from __future__ import annotations

import asyncio
import shlex
from dataclasses import replace
from typing import Any

from sase.reboot.status import AgentStatus
from sase.reboot.summary import RestartSummary, read_restart_summary

from ...modals.reboot_details import RebootDetailsModal
from ...util.pump_tasks import spawn_pump_free_task
from ...widgets.reboot_line import RebootLine
from ._surface_tokens import SurfaceToken, probe_reboot_token, surface_token_drifted


class RebootReturnMixin:
    _reboot_summary: RestartSummary | None = None
    _reboot_read_failed = False
    _reboot_lock: asyncio.Lock | None = None

    def _schedule_reboot_refresh(self) -> None:
        """First post-paint load and immediate revalidation on opening Details."""
        spawn_pump_free_task(
            self,
            self._refresh_reboot(),
            name="reboot-summary",
            registry_attr="_reboot_tasks",
        )

    async def _refresh_reboot(self: Any, token: SurfaceToken | None = None) -> bool:
        # Opening Details and a tick can overlap. Recheck after the other read.
        if self._reboot_lock is None:
            self._reboot_lock = asyncio.Lock()
        if self._reboot_lock.locked():
            token = None
        async with self._reboot_lock:
            if token is None:
                token = await asyncio.to_thread(probe_reboot_token)
            last = self._last_completed_surface_tokens.get("reboot")
            changed = surface_token_drifted(token, last)
            summary = self._reboot_summary
            if changed:
                summary = await asyncio.to_thread(read_restart_summary)
                if summary.kind == "error" and not self._reboot_read_failed:
                    # Don't consume the token. Retry on the next tick even if
                    # the file hasn't moved, retaining the last good display.
                    self._reboot_read_failed = True
                    return False
                self._reboot_read_failed = summary.kind == "error"
                if not token.indeterminate:
                    self._last_completed_surface_tokens["reboot"] = token
                self._show_reboot_summary(summary)
            if (
                summary is not None
                and isinstance(self.screen, RebootDetailsModal)
                and summary.restart_id
                and not summary.seen
            ):
                if await asyncio.to_thread(_mark_seen, summary.restart_id):
                    self._show_reboot_summary(replace(summary, seen=True))
                else:
                    self.notify(
                        "Could not save the reboot acknowledgment", severity="warning"
                    )
            return changed

    def _show_reboot_summary(self: Any, summary: RestartSummary) -> None:
        if summary == self._reboot_summary:
            return
        previous = self._reboot_summary
        self._reboot_summary = summary
        # The active screen may be a modal. The line lives on the base screen.
        self.screen_stack[0].query_one(RebootLine).show_summary(summary)
        if isinstance(self.screen, RebootDetailsModal) and (
            previous is None or summary != replace(previous, seen=True)
        ):
            self.screen.show_summary(summary)

    def action_show_reboot_details(self: Any) -> None:
        self.push_screen(RebootDetailsModal(), self._jump_from_reboot)

    def _jump_from_reboot(self: Any, selection: tuple[str, AgentStatus] | None) -> None:
        if not selection:
            return
        from ..agents._notification_actions import navigate_to_named_agent

        turn, agent = selection
        if not navigate_to_named_agent(
            self, agent.name, artifact_dir=turn, exact_turn=True
        ):
            command = agent.command or f"sase agent show {shlex.quote(agent.name)}"
            self.notify(
                f"{agent.name} is not loaded. Run {command}", severity="warning"
            )


def _mark_seen(restart_id: str) -> bool:
    # Off the startup path: the store brings the gate locks and atomic writes.
    from sase.reboot.store import RebootStore

    return RebootStore().mark_seen(restart_id)
