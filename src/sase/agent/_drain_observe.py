"""Observe launched drain replacements without blocking the serial restart loop.

Pending launches are read by exact artifact directory. A planned route or a
PID alone is not evidence of a wait or a model invocation. Observation never
waits for dependency release, admission, or provider work. Read failures
leave the move unconfirmed and never change restart success.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from threading import Event, Thread

from sase.agent._drain_types import ProviderDrainMove
from sase.agent._restart_observe import (
    ClockFn,
    DrainLaunchObservation,
    RestartStepEvent,
)
from sase.agent._restart_types import AgentRestartOutcome
from sase.agents._live_status import (
    compact_agent_name,
    compact_wait_text,
    format_step_duration_ms,
    provider_display_name,
)
from sase.integrations.agent_live_entry import (
    live_list_entries_for_dirs,
    normalize_artifact_dir,
)
from sase.integrations._agent_list_entry_models import AgentListEntry

DEFAULT_POLL_INTERVAL_SECONDS = 3.0
DEFAULT_GRACE_SECONDS = 2.0
_STARTING_STATUS = "STARTING"
_PENDING_SUMMARY = "submission pending confirmation"
SleeperFn = Callable[[float], None]
LookupFn = Callable[[Sequence[str]], dict[str, AgentListEntry]]


@dataclass
class _PendingLaunch:
    index: int
    presented_name: str
    launched_name: str
    artifacts_dir: str
    pid: int | None
    launched_at: float
    observation: DrainLaunchObservation


class DrainLaunchObserver:
    """Track launched replacements and confirm their first live list state."""

    def __init__(
        self,
        *,
        clock: ClockFn,
        sleeper: SleeperFn,
        lookup: LookupFn | None = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        grace_seconds: float = DEFAULT_GRACE_SECONDS,
        start_ticker: bool = False,
    ) -> None:
        self._clock = clock
        self._sleeper = sleeper
        self._lookup = lookup or _default_lookup
        self._poll_interval = max(0.0, float(poll_interval))
        self._grace_seconds = max(0.0, float(grace_seconds))
        self._pending: dict[int, _PendingLaunch] = {}
        self._stop = Event()
        self._thread: Thread | None = None
        if start_ticker:
            self._thread = Thread(
                target=self._run_ticker,
                name="drain-observe",
                daemon=True,
            )
            self._thread.start()

    def track(
        self,
        index: int,
        move: ProviderDrainMove,
        result: AgentRestartOutcome,
    ) -> AgentRestartOutcome:
        """Remember a successful launch and return *result* with absolute paths."""
        launched_dir = result.launched_artifacts_dir
        if result.status != "ok" or not launched_dir:
            return replace(
                result,
                observation=DrainLaunchObservation(
                    confirmed=False,
                    summary=_PENDING_SUMMARY if result.status == "ok" else None,
                    artifacts_dir=launched_dir,
                    pid=result.launched_pid,
                )
                if result.status == "ok"
                else result.observation,
            )
        directory = normalize_artifact_dir(launched_dir)
        launched_name = result.renamed_to or move.presented_name
        observation = DrainLaunchObservation(
            confirmed=False,
            summary=_PENDING_SUMMARY,
            pid=result.launched_pid,
            artifacts_dir=directory,
        )
        self._pending[index] = _PendingLaunch(
            index=index,
            presented_name=move.presented_name,
            launched_name=launched_name,
            artifacts_dir=directory,
            pid=result.launched_pid,
            launched_at=self._clock(),
            observation=observation,
        )
        return replace(
            result,
            launched_artifacts_dir=directory,
            observation=observation,
        )

    def poll(self) -> None:
        """Best-effort exact read of every still-unconfirmed launch."""
        pending = [
            item for item in self._pending.values() if not item.observation.confirmed
        ]
        if not pending:
            return
        try:
            found = self._lookup(tuple(item.artifacts_dir for item in pending))
        except Exception:
            return
        now = self._clock()
        for item in pending:
            entry = found.get(item.artifacts_dir)
            observation = _observation_from_entry(item, entry, now)
            if observation is None:
                continue
            item.observation = observation

    def latest_confirmation_text(self, *, context_name: str | None) -> str | None:
        """Return the newest confirmed observation as compact drain text."""
        confirmed = [
            item
            for item in self._pending.values()
            if item.observation.confirmed and item.observation.summary
        ]
        if not confirmed:
            return None
        item = confirmed[-1]
        return compact_confirmation_text(
            launched_name=item.launched_name,
            observation=item.observation,
            context_name=context_name,
        )

    def attach(self, index: int, result: AgentRestartOutcome) -> AgentRestartOutcome:
        """Copy the stored observation onto *result*."""
        pending = self._pending.get(index)
        if pending is None:
            return result
        return replace(result, observation=pending.observation)

    def shutdown(self) -> None:
        """Stop the ticker and run a bounded final sweep."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)
            self._thread = None
        deadline = self._clock() + self._grace_seconds
        polls = 0
        while self._unconfirmed() and polls < 64:
            self.poll()
            polls += 1
            now = self._clock()
            if now >= deadline or not self._unconfirmed():
                break
            remaining = deadline - now
            before = now
            self._sleeper(min(self._poll_interval, remaining) if remaining > 0 else 0.0)
            if self._clock() <= before:
                break

    def close(self) -> None:
        """Stop the ticker without a grace sweep."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)
            self._thread = None

    def _unconfirmed(self) -> bool:
        return any(not item.observation.confirmed for item in self._pending.values())

    def _run_ticker(self) -> None:
        interval = self._poll_interval if self._poll_interval > 0 else 0.05
        while not self._stop.wait(interval):
            self.poll()


def _default_lookup(directories: Sequence[str]) -> dict[str, AgentListEntry]:
    return live_list_entries_for_dirs(directories, contextualize=None)


def _observation_from_entry(
    item: _PendingLaunch,
    entry: AgentListEntry | None,
    now: float,
) -> DrainLaunchObservation | None:
    if entry is None:
        return None
    if not _runner_matches(item, entry):
        return None
    status = entry.status
    if not status or status == _STARTING_STATUS:
        return None
    wait_text = compact_wait_text(entry, context_name=item.launched_name)
    provider = provider_display_name(entry.provider)
    if wait_text:
        summary = f"relaunched on {provider} · {wait_text}"
    else:
        summary = f"relaunched on {provider} · {status.lower()}"
    return DrainLaunchObservation(
        confirmed=True,
        status=status,
        provider=entry.provider,
        summary=summary,
        elapsed_ms=max(0, int(round((now - item.launched_at) * 1000))),
        pid=entry.pid if entry.pid is not None else item.pid,
        artifacts_dir=item.artifacts_dir,
    )


def _runner_matches(item: _PendingLaunch, entry: AgentListEntry) -> bool:
    if not entry.artifacts_dir:
        return False
    if normalize_artifact_dir(entry.artifacts_dir) != item.artifacts_dir:
        return False
    if item.pid is not None and entry.pid is not None and entry.pid != item.pid:
        return False
    return True


class DrainProgressReporter:
    """Fold restart events into one coalesced phase line for Procs and CLI."""

    def __init__(
        self,
        *,
        sink: Callable[[str], None] | None,
        clock: ClockFn,
        total: int = 0,
    ) -> None:
        self._sink = sink
        self._clock = clock
        self.total = total
        self._last = ""
        self._index = 0
        self._presented_name = ""
        self._step = ""
        self._step_started: float | None = None
        self._completed: list[tuple[str, int]] = []
        self._confirmation: str | None = None

    def set_total(self, total: int) -> None:
        self.total = total

    def on_settling(self) -> None:
        self._emit("settling trigger")

    def on_planning(self) -> None:
        self._emit("planning")

    def on_move_start(self, index: int, move: ProviderDrainMove) -> None:
        self._index = index
        self._presented_name = move.presented_name
        self._step = ""
        self._step_started = None
        self._completed = []
        self._emit(self._phase_text())

    def on_step_event(self, event: RestartStepEvent) -> None:
        if event.kind == "start":
            self._step = event.name
            self._step_started = self._clock()
            self._emit(self._phase_text())
            return
        elapsed = event.elapsed_ms if event.elapsed_ms is not None else 0
        self._completed.append((event.name, elapsed))
        self._step = ""
        self._step_started = None
        self._emit(self._phase_text())

    def on_confirmation(self, text: str | None) -> None:
        if text:
            self._confirmation = text
            self._emit(self._phase_text())

    def finish(self, summary: str | None) -> None:
        self._emit(summary or "")

    def _phase_text(self) -> str:
        parts: list[str] = []
        if self.total > 0 and self._index > 0:
            parts.append(f"{self._index}/{self.total}")
        if self._presented_name:
            parts.append(self._presented_name)
        if self._step:
            elapsed = ""
            if self._step_started is not None:
                elapsed = " " + format_step_duration_ms(
                    max(0, int(round((self._clock() - self._step_started) * 1000)))
                )
            parts.append(f"{self._step}{elapsed}")
        for name, elapsed_ms in self._completed:
            parts.append(f"{name} {format_step_duration_ms(elapsed_ms)}")
        if self._confirmation:
            parts.append(self._confirmation)
        return " · ".join(parts) if parts else "draining"

    def _emit(self, text: str) -> None:
        compact = " ".join(text.split())
        if compact == self._last:
            return
        self._last = compact
        if self._sink is None:
            return
        try:
            self._sink(compact)
        except Exception:
            return


def compact_confirmation_text(
    *,
    launched_name: str,
    observation: DrainLaunchObservation,
    context_name: str | None,
) -> str:
    """Render ``.10 relaunched on Codex · waiting for .8``."""
    name = compact_agent_name(launched_name, context=context_name)
    summary = observation.summary or "relaunched"
    if summary.startswith("relaunched"):
        return f"{name} {summary}"
    return f"{name} relaunched · {summary}"
