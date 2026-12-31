"""What one forced-reuse cleanup did, and which agent was in its way.

A cleanup can take several wipes: the listed names, then whole sessions, then
stale reservations, and a second try for names that stay reserved. The caller
that may go on after a failure needs the effects of all of them, so it opens a
:class:`WipeAttempt` with :func:`recording_wipes` and every wipe below it adds
to that one. A wipe outside of any attempt reports its saved work by itself.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class WipeFailure:
    """Why one agent could not be cleared."""

    name: str
    artifacts_dir: str
    reason: str

    def __str__(self) -> str:
        return (
            self.reason if self.name in self.reason else f"{self.name}: {self.reason}"
        )


@dataclass(frozen=True)
class WipeSavedWork:
    """The snapshot that holds one repository's unfinished work."""

    agent_name: str
    artifacts_dir: str
    workspace_num: int
    workspace_dir: str
    repo: str
    manifest: str
    partial: bool = False
    """Something else of the same turn could not be saved."""


class WipeBlockedError(ValueError):
    """These agents could not be cleared, so nothing of the batch is removed."""

    def __init__(self, failures: Sequence[WipeFailure]) -> None:
        self.failures = tuple(failures)
        super().__init__("; ".join(dict.fromkeys(map(str, self.failures))))


class WipeTargetChangedError(Exception):
    """An agent is no longer what the caller approved for removal."""


@dataclass
class WipeAttempt:
    """The limits and the effects of one cleanup."""

    stop_ranks: Mapping[Path, int] = field(default_factory=dict)
    """An agent is stopped only once those with a lower rank are cleared up to
    their removal. Directories without a rank go first."""

    before_stop: Callable[[Collection[Path]], None] | None = None
    """Called right before the agents in these directories are stopped. Raises
    :class:`WipeTargetChangedError` to leave them alone."""

    saved: list[WipeSavedWork] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    removal_started: bool = False
    changed: str | None = None
    """Why :attr:`before_stop` ended the attempt."""

    @property
    def can_repeat(self) -> bool:
        """Whether nothing was given away or removed. Stopping can be repeated."""
        return not (self.released or self.removal_started)

    def add_saved(self, work: WipeSavedWork) -> None:
        """Remember *work*, once per snapshot, with its latest state."""
        for index, known in enumerate(self.saved):
            if known.manifest == work.manifest:
                self.saved[index] = work
                return
        self.saved.append(work)


_active: ContextVar[WipeAttempt | None] = ContextVar("wipe_attempt", default=None)


@contextmanager
def recording_wipes(attempt: WipeAttempt) -> Iterator[WipeAttempt]:
    """Let every wipe in this scope follow and add to *attempt*."""
    token = _active.set(attempt)
    try:
        yield attempt
    finally:
        _active.reset(token)


def active_wipe_attempt() -> WipeAttempt | None:
    """Return the attempt that this scope belongs to, if there is one."""
    return _active.get()


@contextmanager
def current_wipe_attempt() -> Iterator[WipeAttempt]:
    """Join the caller's attempt, or open one that notifies the user at its end."""
    active = _active.get()
    if active is not None:
        yield active
        return
    attempt = WipeAttempt()
    try:
        with recording_wipes(attempt):
            yield attempt
    finally:
        if attempt.saved:
            _notify_saved_work(attempt.saved)


_retry_known_dirs: ContextVar[frozenset[Path] | None] = ContextVar(
    "wipe_retry_known_dirs", default=None
)


@contextmanager
def retrying_wipe(known_dirs: frozenset[Path]) -> Iterator[None]:
    """Limit the wipes in this scope to the agents that the first pass knew."""
    token = _retry_known_dirs.set(known_dirs or None)
    try:
        yield
    finally:
        _retry_known_dirs.reset(token)


def wipe_retry_known_dirs() -> frozenset[Path] | None:
    """Return the only agents that this wipe may reach, if it is a retry."""
    return _retry_known_dirs.get()


@contextmanager
def blaming(name: str, artifacts_dir: Path | str) -> Iterator[None]:
    """Name the agent behind any error in this scope."""
    try:
        yield
    except (WipeBlockedError, WipeTargetChangedError):
        raise
    except Exception as exc:  # noqa: BLE001 - whatever it is, it blocks this agent.
        reason = str(exc) or type(exc).__name__
        raise WipeBlockedError([WipeFailure(name, str(artifacts_dir), reason)]) from exc


def _notify_saved_work(saved: Sequence[WipeSavedWork]) -> None:
    """Send the ``workspace-rescue`` notification for each snapshot."""
    from sase.workspace_provider._rescue_store import RescueRecord, notify_rescue

    for work in saved:
        manifest = Path(work.manifest)
        notify_rescue(
            RescueRecord(
                rescue_dir=manifest.parent,
                manifest_path=manifest,
                note="verified checkout snapshot (base, index, worktree)",
            ),
            label=work.agent_name,
            reason=(
                f"saved the unfinished work of {work.agent_name} in {work.repo} "
                "before it was replaced"
            ),
            workspace_dir=work.workspace_dir,
        )


__all__ = [
    "WipeAttempt",
    "WipeBlockedError",
    "WipeFailure",
    "WipeSavedWork",
    "WipeTargetChangedError",
    "active_wipe_attempt",
    "blaming",
    "current_wipe_attempt",
    "recording_wipes",
    "retrying_wipe",
    "wipe_retry_known_dirs",
]
