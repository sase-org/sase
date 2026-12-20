"""Stopwatch state for the updates badge.

The pill counts up from the moment the user's update started and, once this
machine's own history can predict the run, shows the expected total and fills
with lime as the run approaches it. This module is I/O-free: the badge owns
an :class:`UpdateStopwatch`, feeds it observed rows and loaded history, and
renders the view it returns.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from rich.cells import cell_len
from rich.text import Text

StopwatchReason = Literal[
    "planning", "loading", "too_few", "too_varied", "soon", "ok", "overtime"
]


@dataclass(frozen=True, slots=True)
class RunningUpdate:
    """One active update-lane row, in UI-epoch seconds."""

    identity: str
    label: str
    profile: str
    stage: str
    started_at: float


@dataclass(frozen=True, slots=True)
class StopwatchView:
    """Render-ready snapshot for one tick."""

    started_at: float
    elapsed: float
    target: float | None
    expected_finish_at: float | None
    fraction: float
    overtime: bool
    reason: StopwatchReason
    sample_count: int
    label: str
    install_elapsed: float
    soon_raw_p75: float | None = None


def format_elapsed(seconds: float) -> str:
    """Format elapsed as ``m:ss`` below one hour, ``h:mm:ss`` from one hour."""
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_running_duration(seconds: float) -> str:
    """Format the tooltip's ``Running …`` duration compactly."""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{secs:02d}s"
    return f"{minutes}m{secs:02d}s"


def _format_install_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    return format_running_duration(seconds)


class UpdateStopwatch:
    """Hold episode origin, grace, history, and per-run deadlines."""

    def __init__(self) -> None:
        self._runs: tuple[RunningUpdate, ...] = ()
        self._history: object | None = None
        self._history_loaded = False
        self._episode_start: float | None = None
        self._idle_since: float | None = None
        self._last_stages: tuple[str, ...] = ()
        self._held: dict[tuple[str, float, str], tuple[float, int]] = {}
        self._last_episode_start: float | None = None

    def observe(
        self, runs: tuple[RunningUpdate, ...] | list[RunningUpdate], now: float
    ) -> None:
        """Record the active rows and maintain episode continuity."""
        from sase.ace._update_runs_model import EPISODE_GRACE_SECONDS

        ordered = tuple(sorted(runs, key=lambda item: (item.started_at, item.identity)))
        if not ordered:
            if self._runs:
                self._last_stages = tuple(item.stage for item in self._runs)
                self._last_episode_start = self._episode_start
            self._runs = ()
            self._episode_start = None
            self._held = {}
            if self._idle_since is None:
                try:
                    self._idle_since = float(now)
                except (TypeError, ValueError):
                    self._idle_since = None
            return
        if not self._runs:
            oldest = ordered[0].started_at
            bridged = False
            if (
                self._idle_since is not None
                and self._last_episode_start is not None
                and math.isfinite(self._idle_since)
            ):
                try:
                    gap = float(now) - float(self._idle_since)
                except (TypeError, ValueError):
                    gap = None
                if (
                    gap is not None
                    and gap <= EPISODE_GRACE_SECONDS
                    and "plan" in self._last_stages
                    and any(item.stage == "apply" for item in ordered)
                ):
                    self._episode_start = self._last_episode_start
                    bridged = True
            if not bridged:
                self._episode_start = oldest
            self._idle_since = None
        self._runs = ordered
        alive = {(item.identity, item.started_at, item.profile) for item in ordered}
        for key in list(self._held):
            if key not in alive:
                del self._held[key]

    def set_history(self, history: object | None) -> None:
        """Store the loaded history; ``None`` means still loading."""
        self._history = history
        self._history_loaded = history is not None

    def view(self, now: float) -> StopwatchView | None:
        """Return the render-ready snapshot for *now*, or ``None`` when idle."""
        from sase.ace._update_runs_model import (
            estimate_run,
            round_up_target,
        )

        if not self._runs:
            return None
        try:
            now_f = float(now)
        except (TypeError, ValueError):
            return None
        episode_start = self._episode_start
        if episode_start is None:
            episode_start = self._runs[0].started_at
            self._episode_start = episode_start
        elapsed = max(0.0, now_f - episode_start)
        if any(item.stage == "plan" for item in self._runs):
            planning = next(item for item in self._runs if item.stage == "plan")
            install_elapsed = max(0.0, now_f - planning.started_at)
            return StopwatchView(
                started_at=episode_start,
                elapsed=elapsed,
                target=None,
                expected_finish_at=None,
                fraction=0.0,
                overtime=False,
                reason="planning",
                sample_count=0,
                label=planning.label,
                install_elapsed=install_elapsed,
            )
        if not self._history_loaded or self._history is None:
            first = self._runs[0]
            install_elapsed = max(0.0, now_f - first.started_at)
            return StopwatchView(
                started_at=episode_start,
                elapsed=elapsed,
                target=None,
                expected_finish_at=None,
                fraction=0.0,
                overtime=False,
                reason="loading",
                sample_count=0,
                label=first.label,
                install_elapsed=install_elapsed,
            )
        history = self._history
        samples_for = getattr(history, "samples", None)
        per_run: list[dict[str, Any]] = []
        for run in self._runs:
            if run.stage == "plan":
                continue
            install_elapsed = max(0.0, now_f - run.started_at)
            try:
                samples = (
                    tuple(samples_for(run.profile)) if callable(samples_for) else ()
                )
            except Exception:
                samples = ()
            key = (run.identity, run.started_at, run.profile)
            held = self._held.get(key)
            if held is not None:
                deadline, count = held
                if now_f <= deadline:
                    per_run.append(
                        {
                            "run": run,
                            "deadline": deadline,
                            "count": count,
                            "reason": "ok",
                            "install_elapsed": install_elapsed,
                            "raw": None,
                        }
                    )
                    continue
                estimate = estimate_run(samples, install_elapsed)
                if estimate.reason == "ok" and estimate.raw_p75 is not None:
                    total = round_up_target(
                        run.started_at - episode_start + estimate.raw_p75
                    )
                    deadline = episode_start + total
                    self._held[key] = (deadline, estimate.sample_count)
                    per_run.append(
                        {
                            "run": run,
                            "deadline": deadline,
                            "count": estimate.sample_count,
                            "reason": "ok",
                            "install_elapsed": install_elapsed,
                            "raw": None,
                        }
                    )
                else:
                    per_run.append(
                        {
                            "run": run,
                            "deadline": deadline,
                            "count": count,
                            "reason": "overtime",
                            "install_elapsed": install_elapsed,
                            "raw": estimate.raw_p75,
                            "estimate_reason": estimate.reason,
                        }
                    )
                continue
            estimate = estimate_run(samples, install_elapsed)
            if estimate.reason == "ok" and estimate.raw_p75 is not None:
                total = round_up_target(
                    run.started_at - episode_start + estimate.raw_p75
                )
                deadline = episode_start + total
                self._held[key] = (deadline, estimate.sample_count)
                per_run.append(
                    {
                        "run": run,
                        "deadline": deadline,
                        "count": estimate.sample_count,
                        "reason": "ok",
                        "install_elapsed": install_elapsed,
                        "raw": None,
                    }
                )
            else:
                per_run.append(
                    {
                        "run": run,
                        "deadline": None,
                        "count": estimate.sample_count,
                        "reason": estimate.reason,
                        "install_elapsed": install_elapsed,
                        "raw": estimate.raw_p75,
                    }
                )
        if not per_run:
            first = self._runs[0]
            install_elapsed = max(0.0, now_f - first.started_at)
            return StopwatchView(
                started_at=episode_start,
                elapsed=elapsed,
                target=None,
                expected_finish_at=None,
                fraction=0.0,
                overtime=False,
                reason="planning",
                sample_count=0,
                label=first.label,
                install_elapsed=install_elapsed,
            )
        missing = [item for item in per_run if item["deadline"] is None]
        if missing:
            order = {"too_few": 0, "too_varied": 1, "soon": 2}
            missing.sort(key=lambda item: order.get(str(item["reason"]), 9))
            chosen = missing[0]
            run = chosen["run"]
            assert isinstance(run, RunningUpdate)
            return StopwatchView(
                started_at=episode_start,
                elapsed=elapsed,
                target=None,
                expected_finish_at=None,
                fraction=0.0,
                overtime=False,
                reason=str(chosen["reason"]),  # type: ignore[arg-type]
                sample_count=int(chosen["count"]),
                label=run.label,
                install_elapsed=float(chosen["install_elapsed"]),
                soon_raw_p75=(
                    float(chosen["raw"]) if chosen.get("raw") is not None else None
                ),
            )
        latest = max(per_run, key=lambda item: float(item["deadline"]))  # type: ignore[arg-type]
        deadline = float(latest["deadline"])  # type: ignore[arg-type]
        target = max(0.0, deadline - episode_start)
        overtime = now_f > deadline
        reason: StopwatchReason = "overtime" if overtime else "ok"
        run = latest["run"]
        assert isinstance(run, RunningUpdate)
        fraction = min(1.0, elapsed / target) if target > 0 else 0.0
        return StopwatchView(
            started_at=episode_start,
            elapsed=elapsed,
            target=target,
            expected_finish_at=deadline,
            fraction=fraction,
            overtime=overtime,
            reason=reason,
            sample_count=int(latest["count"]),
            label=run.label,
            install_elapsed=float(latest["install_elapsed"]),
        )


def build_clock_pill(
    view: StopwatchView,
    *,
    eta_form: str = "total",
    progress_fill: str = "fill",
) -> Text:
    """Build the stopwatch pill for the ``total`` + ``fill`` branches."""
    from sase.ace._update_runs_model import format_target
    from sase.ace.tui.widgets.update_accents import (
        UPDATES_ACCENT,
        UPDATES_SURFACE,
    )

    _ = eta_form
    _ = progress_fill
    elapsed_text = format_elapsed(view.elapsed)
    if view.target is None or view.expected_finish_at is None:
        plain = f" {elapsed_text} "
    else:
        plain = f" {elapsed_text} / {format_target(view.target)} "
    surface_style = f"bold {UPDATES_ACCENT} on {UPDATES_SURFACE}"
    fill_style = "bold #1a1a1a on #AFFF87"
    if view.target is None or view.target <= 0:
        return Text(plain, style=surface_style)
    cells = cell_len(plain)
    filled = min(cells, max(0, int(math.floor(view.fraction * cells))))
    if filled <= 0:
        return Text(plain, style=surface_style)
    if filled >= cells:
        return Text(plain, style=fill_style)
    text = Text()
    text.append(plain[:filled], style=fill_style)
    text.append(plain[filled:], style=surface_style)
    return text


def stopwatch_tooltip_lines(view: StopwatchView) -> tuple[str, str]:
    """Return the ``Running …`` line and the state line for *view*."""
    from sase.ace._update_runs_model import format_target, round_up_target
    from sase.core.time import format_local

    running = (
        f"Running {format_running_duration(view.elapsed)}"
        f" · since {format_local(view.started_at, '%H:%M:%S')}"
    )
    if view.reason == "planning":
        return (
            running,
            "Planning the update. An estimate may appear during installation.",
        )
    if view.reason == "loading":
        return running, "Loading this machine's update history…"
    if view.reason == "too_few":
        noun = "install" if view.sample_count == 1 else "installs"
        elapsed_text = _format_install_elapsed(view.install_elapsed)
        return (
            running,
            f"Only {view.sample_count} similar {noun} here ran longer than"
            f" {elapsed_text}. Need 3 to estimate.",
        )
    if view.reason == "too_varied":
        return running, "Similar updates here vary too much to predict."
    if view.reason == "soon":
        raw = view.soon_raw_p75 or 0.0
        remaining = max(0.0, raw - view.install_elapsed)
        hint = round_up_target(remaining)
        if hint < 60:
            hint_text = f"~{hint}s"
        elif hint < 3600:
            hint_text = f"~{hint // 60}m"
        else:
            hint_text = format_target(hint)
        return (
            running,
            f"Similar installs here usually finish within another {hint_text}.",
        )
    if view.reason == "overtime" and view.target is not None:
        return running, f"Taking longer than the {format_target(view.target)} estimate."
    if (
        view.reason == "ok"
        and view.target is not None
        and view.expected_finish_at is not None
    ):
        from sase.ace._update_runs_model import round_up_target as _round

        remaining = max(0.0, view.expected_finish_at - (view.started_at + view.elapsed))
        remaining_rounded = _round(remaining)
        if remaining_rounded < 60:
            left = f"~{remaining_rounded}s left"
        elif remaining_rounded < 3600:
            left = f"~{remaining_rounded // 60}m left"
        else:
            left = f"{format_target(remaining_rounded)} left"
        finish = format_local(view.expected_finish_at, "%H:%M")
        noun = "install" if view.sample_count == 1 else "installs"
        return (
            running,
            f"{left} · around {finish} · based on {view.sample_count}"
            f" similar {noun} on this machine.",
        )
    return running, ""


__all__ = [
    "RunningUpdate",
    "StopwatchView",
    "UpdateStopwatch",
    "build_clock_pill",
    "format_elapsed",
    "format_running_duration",
    "stopwatch_tooltip_lines",
]
