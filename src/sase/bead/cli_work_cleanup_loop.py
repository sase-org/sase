"""Clear the way for a bead-work launch, and do not give up at the first problem.

- The agents changed since the preview: look again, and ask again if the cleanup
  would now remove something that nobody confirmed.
- One agent cannot be cleared: wait a moment and try once more. After that an
  epic launch may leave out its slot, with everybody who waits for it.

Both only work while nothing was given back or removed. After that, any failure
ends the launch, and so does one that no single agent is to blame for.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from sase.agent.names._wipe_attempt import WipeAttempt
from sase.bead.cli_work_cleanup_selection import select_bead_work_launch
from sase.bead.cli_work_cleanup_types import (
    BeadWorkLaunchSelection,
    CleanupTarget,
    NotStarted,
    format_blocked_cleanup_error,
)
from sase.bead.cli_work_leave_out import (
    blocked_slots,
    leave_out,
    stop_ranks,
    stuck_slots,
)
from sase.bead.cli_work_name_cleanup import (
    ForcedReuseCleanupError,
    StaleCleanupPreviewError,
)

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.agent.names._wipe_attempt import WipeFailure
    from sase.bead.work import EpicWorkPlan

_NEW_PREVIEWS = 2
_RETRY_DELAY_SECONDS = 2.0


class CleanupDeclinedError(Exception):
    """The user did not want the cleanup after it had changed."""


@dataclass
class CleanupRun:
    """What the cleanup for one launch did so far, also after an error."""

    attempt: WipeAttempt = field(default_factory=WipeAttempt)
    not_started: tuple[NotStarted, ...] = ()
    bead_by_dir: dict[str, str] = field(default_factory=dict)
    """The bead of each approved turn. Its own metadata may not name one, and is
    gone once it was removed."""


@dataclass(frozen=True)
class CleanupSteps:
    """How one kind of launch does its part of the cleanup.

    *revalidate* and *prepare* are the guarded steps of
    :mod:`sase.bead.cli_work_cleanup_apply`.
    """

    revalidate: Callable[..., BeadWorkLaunchSelection]
    prepare: Callable[..., str]
    read_assignees: Callable[[], dict[str, str]]
    render: Callable[[BeadWorkLaunchSelection], str]
    confirm: Callable[[BeadWorkLaunchSelection], None]
    """Ask about a cleanup that grew since it was confirmed. Raises
    :class:`CleanupDeclinedError` if the answer is no."""

    is_done: Callable[[BeadWorkLaunchSelection], bool] = lambda selection: (
        not selection.has_launches
    )
    """Whether this selection needs no launch after all."""


def clean_up_for_launch(
    selection: BeadWorkLaunchSelection,
    *,
    run: CleanupRun,
    steps: CleanupSteps,
    leave_out_of: EpicWorkPlan | None = None,
    timer: LaunchTimingRecorder | None = None,
) -> tuple[BeadWorkLaunchSelection, str | None]:
    """Remove the agents that *selection* replaces and return what to launch.

    The prompt is ``None`` if there is nothing to launch. With *leave_out_of*
    the slots of that epic that stay stuck are left out instead of failing the
    launch; *run* says which.
    """
    confirmed = _Confirmed(selection)
    previews_left = _NEW_PREVIEWS
    tried: set[tuple[str, str]] = set()
    is_first = True
    while True:
        assignees = steps.read_assignees()
        try:
            if is_first:
                is_first = False
                selection = steps.revalidate(
                    selection,
                    bead_assignees=assignees,
                    timer=timer,
                    allow_blocked=leave_out_of is not None,
                )
            else:
                selection = select_bead_work_launch(
                    slots=selection.slots,
                    bead_assignees=assignees,
                    timer=timer,
                    task=selection.task,
                )
            if selection.blocked_targets:
                if leave_out_of is None:
                    raise ForcedReuseCleanupError(
                        format_blocked_cleanup_error(selection.blocked_targets)
                    )
                selection = _leave_out(
                    selection, leave_out_of, blocked_slots(selection), run
                )
            if steps.is_done(selection):
                return selection, None
            if confirmed.is_exceeded_by(selection):
                steps.confirm(selection)
                confirmed.add(selection)
            for target in selection.destructive_targets:
                if target.artifacts_dir and target.expected_bead_id:
                    run.bead_by_dir[_path_key(target.artifacts_dir)] = (
                        target.expected_bead_id
                    )
            return selection, steps.prepare(
                steps.render(selection),
                selection=selection,
                bead_assignees=assignees,
                timer=timer,
                attempt=run.attempt,
                stop_ranks=(
                    None
                    if leave_out_of is None
                    else stop_ranks(leave_out_of, selection)
                ),
            )
        except StaleCleanupPreviewError:
            if not run.attempt.can_repeat or not previews_left:
                raise
            previews_left -= 1
        except ForcedReuseCleanupError as exc:
            if not exc.failures or not run.attempt.can_repeat:
                raise
            failed = {_failure_key(failure) for failure in exc.failures}
            if not failed <= tried:
                tried |= failed
                _wait_before_retry()
                continue
            stuck = (
                None if leave_out_of is None else stuck_slots(selection, exc.failures)
            )
            if leave_out_of is None or not stuck:
                raise
            selection = _leave_out(selection, leave_out_of, stuck, run)
            if steps.is_done(selection):
                return selection, None


def _wait_before_retry() -> None:
    """Give whatever was in the way a moment to finish."""
    time.sleep(_RETRY_DELAY_SECONDS)


def _leave_out(
    selection: BeadWorkLaunchSelection,
    plan: EpicWorkPlan,
    stuck: dict[str, str],
    run: CleanupRun,
) -> BeadWorkLaunchSelection:
    narrowed, left_out = leave_out(selection, plan, stuck)
    if len(narrowed.slots) == len(selection.slots):
        raise ForcedReuseCleanupError(
            "the stuck agents could not be left out: " + "; ".join(stuck.values())
        )
    run.not_started = tuple(
        sorted((*run.not_started, *left_out), key=lambda item: not item.is_cause)
    )
    return narrowed


class _Confirmed:
    """The removals that the user agreed to."""

    def __init__(self, selection: BeadWorkLaunchSelection) -> None:
        self._actions: dict[tuple[object, ...], set[str]] = {}
        self.add(selection)

    def add(self, selection: BeadWorkLaunchSelection) -> None:
        for target in selection.destructive_targets:
            self._actions.setdefault(_removal_key(target), set()).add(target.action)

    def is_exceeded_by(self, selection: BeadWorkLaunchSelection) -> bool:
        return any(
            not self._covers(self._actions.get(_removal_key(target), set()), target)
            for target in selection.destructive_targets
        )

    @staticmethod
    def _covers(actions: set[str], target: CleanupTarget) -> bool:
        # An agent that was to be stopped and removed may have stopped by now.
        return target.action in actions or (
            target.action == "REMOVE" and "KILL" in actions
        )


def _removal_key(target: CleanupTarget) -> tuple[object, ...]:
    return (
        target.slot_id,
        target.name,
        target.expected_bead_id,
        target.artifacts_dir,
        target.generation,
        target.bundle_path,
        target.stored_copies,
    )


def _failure_key(failure: WipeFailure) -> tuple[str, str]:
    return failure.name, failure.artifacts_dir


def _path_key(path: str) -> str:
    return str(Path(path).expanduser().resolve(strict=False))


__all__ = ["CleanupDeclinedError", "CleanupRun", "CleanupSteps", "clean_up_for_launch"]
