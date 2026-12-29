"""How a caller takes part in a planned restart. See :mod:`sase.reboot.operation`.

A terminal and the TUI implement the same :class:`RebootUI`. All that a person can
see or decide goes through these types, so no caller has to read any text.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from sase.reboot.preview_models import PreviewRow, RebootPreview
from sase.reboot.rollback import Rollback


class Stage(StrEnum):
    """What the restart is doing."""

    AUTHENTICATING = "authenticating"
    WAITING = "waiting"
    """The rows are still working or finishing, for at most `Step.seconds`."""
    CHANGED = "changed"
    """The rows are new since the preview, or will fare differently now."""
    PAUSING = "pausing"
    SAVED = "saved"
    """The row has stopped, and its work was read back."""
    NOT_SAVED = "not_saved"
    """The row did not stop, or its work could not be saved."""
    REBOOTING = "rebooting"
    """The order is out. It cannot be canceled any more."""
    CANCELING = "canceling"


@dataclass(frozen=True, slots=True)
class Step:
    """One piece of progress."""

    stage: Stage
    rows: tuple[PreviewRow, ...] = ()
    seconds: float | None = None
    done: int = 0
    """How many of *total* agents were paused with their work saved."""
    total: int = 0


class Topic(StrEnum):
    """What a person has to decide, and what `Choice.PROCEED` means for it."""

    FINISHERS = "finishers"
    """They are still finishing. Restart anyway and review them afterwards."""
    RISKS = "risks"
    """They will not come back by themselves. Accept that."""
    FAILURES = "failures"
    """They stopped, but their work is not saved. Keep their workspaces on hold
    and review them afterwards."""
    CHURN = "churn"
    """Agents keep working. This one offers only another try, or to cancel."""


class Choice(StrEnum):
    CANCEL = "cancel"
    RETRY = "retry"
    """Try again. Finishing agents get another interval."""
    PROCEED = "proceed"


@dataclass(frozen=True, slots=True)
class Question:
    """One decision about all *rows*."""

    topic: Topic
    rows: tuple[PreviewRow, ...]
    choices: tuple[Choice, ...]


class RebootUI(Protocol):
    """Whoever asked for the restart. Every call comes from the thread of the
    operation, and an exception calls the restart off."""

    @property
    def interactive(self) -> bool:
        """Whether somebody can answer. Without that, any question cancels."""
        ...

    def show(self, preview: RebootPreview) -> None:
        """Show what will happen, or what is in the way."""
        ...

    def confirm(self, preview: RebootPreview) -> bool:
        """Ask whether to go ahead. Nothing was changed yet."""
        ...

    def authentication(self) -> AbstractContextManager[object]:
        """Leave the terminal to sudo for the block, and take it back after it."""
        ...

    def progress(self, step: Step) -> None: ...

    def choose(self, question: Question, ended: Callable[[], bool]) -> Choice:
        """Ask *question*. Ask *ended* often meanwhile, and return `Choice.CANCEL`
        once it is true, because an answer does not matter any more then."""
        ...

    def canceled(self) -> bool:
        """Whether the person called it off. Asked often, until the order."""
        ...


class Outcome(StrEnum):
    REFUSED = "refused"
    """The machine cannot restart now. Nothing was changed."""
    DECLINED = "declined"
    """Nobody confirmed it. Nothing was changed."""
    CANCELED = "canceled"
    FAILED = "failed"
    RESTARTED = "restarted"
    """The machine runs another boot, whose recovery takes over."""


@dataclass(frozen=True, slots=True)
class RebootResult:
    """How it ended. An ordinary restart ends the caller first."""

    outcome: Outcome
    reason: str = ""
    problems: tuple[str, ...] = ()
    """What to do about a refusal."""
    started: bool = False
    """Whether the restart was recorded, so that agents may have been paused."""
    rollback: Rollback | None = None
    """What became of the paused agents. ``None`` if nothing could be found out."""

    restart_id: str | None = None
    """The exact recorded operation, for acknowledging a shown cancellation."""

    @property
    def settled(self) -> bool:
        """Whether nothing is left to do. If not, the recovery job goes on."""
        return not self.started or (
            self.rollback is not None and self.rollback.finished
        )


__all__ = [
    "Choice",
    "Outcome",
    "Question",
    "RebootResult",
    "RebootUI",
    "Stage",
    "Step",
    "Topic",
]
