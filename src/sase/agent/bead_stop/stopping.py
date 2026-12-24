"""Stop everybody who works for a canceled bead, and say what is left.

One call looks, stops what it found side by side, and looks again, because a
turn that ends can leave a follow-up, a commit or an epic behind. It ends when a
look finds nothing new to try. Whatever has to finish by itself, or could not be
stopped, is reported and left to a later call; nobody waits for it here.

No state is kept between calls. The canceled bead says what to stop, and the
turns' own records say how far that came.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

from sase.agent import bead_cancel
from sase.agent.bead_stop.closing import close_late_beads
from sase.agent.bead_stop.crew import Job, out_of_time, run_jobs
from sase.agent.bead_stop.inspection import (
    describe,
    describe_target,
    inspect_bead_agents,
)
from sase.agent.bead_stop.launches import cancel_launch
from sase.agent.bead_stop.locks import BeadLocks, lock_beads
from sase.agent.bead_stop.members import stop_member
from sase.agent.bead_stop.preserve import SaveResult, repair_saves
from sase.agent.bead_stop.report import BeadAgent, BeadAgentsReport, LateBead
from sase.agent.bead_stop.runners import stop_runner
from sase.agent.bead_stop.scope import BeadScopeError, load_bead_scope
from sase.agent.bead_stop.targets import (
    LaunchTarget,
    TargetScan,
    TurnTarget,
    find_targets,
)
from sase.agent.bead_stop.turn_facts import (
    MONITOR_CANCELED_FIELD,
    ProjectMarkers,
    TurnUnreadableError,
    read_turn,
)

DEFAULT_WORKERS = 8

#: How long to wait for another call that stops the same agents.
_LOCK_SECONDS = 10.0

#: Closing late beads leases a checkout and publishes. With less time than this
#: it is left to a later call.
_CLOSING_SECONDS = 20.0

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Attempt:
    """What came of one job."""

    done: bool
    """There is nothing left for this call to try."""

    reason: str | None = None
    survivor_pids: tuple[int, ...] = ()
    closed: tuple[str, ...] = ()
    saves: dict[str, SaveResult] = field(default_factory=dict)
    """The interrupted saves that were repaired, by turn directory."""


def stop_bead_agents(
    project: str,
    bead_ids: Iterable[str],
    *,
    deadline: float | None = None,
    max_workers: int = DEFAULT_WORKERS,
    beads_dir: Path | None = None,
) -> BeadAgentsReport:
    """Stop the agents of the canceled *bead_ids* and of every bead below them.

    Takes full bead IDs and the project's directory name. Beads that are not
    canceled stop nobody. Pass *beads_dir* to read the store the caller just
    wrote, if the project's usual checkout may lag behind it.

    *deadline* is a ``time.monotonic()`` value. Nothing new is begun after it,
    and what still runs is left behind. The last look comes on top of it, which
    takes a few seconds with a large bead store.

    Never raises for a turn that cannot be stopped, and can be repeated.
    """
    wanted = tuple(dict.fromkeys(bead_ids))
    if not bead_cancel.cancel_stops_agents():
        return BeadAgentsReport(project, wanted, disabled=True)
    timeout = _LOCK_SECONDS
    if deadline is not None:
        timeout = min(timeout, max(0.0, deadline - time.monotonic()))
    refused = "another call is stopping them"
    try:
        scope = load_bead_scope(project, wanted, beads_dir, descend=False)
        locks = lock_beads(scope, wanted, timeout=timeout)
    except (BeadScopeError, OSError) as exc:
        locks, refused = None, f"nobody could be stopped: {exc}"
    if locks is None:
        look = inspect_bead_agents(project, wanted, beads_dir=beads_dir)
        return replace(look, cut_short=refused if look.remaining else None)
    try:
        return _Pass(
            project, wanted, beads_dir, deadline, max(1, max_workers), locks
        ).run()
    finally:
        locks.release()


@dataclass(slots=True)
class _Pass:
    """One call, from its first look to its last."""

    project: str
    bead_ids: tuple[str, ...]
    beads_dir: Path | None
    deadline: float | None
    workers: int
    locks: BeadLocks

    _tried: set[str] = field(default_factory=set)
    _done: set[str] = field(default_factory=set)
    _attempts: dict[str, _Attempt] = field(default_factory=dict)
    """The last attempt on each agent or late bead, by its key."""

    _targets: dict[str, TurnTarget] = field(default_factory=dict)
    """Every turn that this call tried to stop, by its key."""

    _closed: dict[str, None] = field(default_factory=dict)
    """The beads that this call closed, in order."""

    _cut_short: str | None = None

    def run(self) -> BeadAgentsReport:
        stopped_before: frozenset[str] | None = None
        progress = False
        while True:
            # First, because it needs no cancel: a process that was stopped has
            # to be seen to its end even if its bead is open again by now.
            self._run([Job(frozenset(), self._repair)])
            scan = find_targets(self.project, self.bead_ids, beads_dir=self.beads_dir)
            report = describe(self.project, self.bead_ids, scan)
            if stopped_before is None:
                stopped_before = frozenset(agent.key for agent in report.stopped)
            # A turn that is over can be what another one was waiting for. Only
            # then is it worth trying again what did not work.
            settled = self._done if progress else self._done | self._tried
            jobs = [job for job in self._jobs(scan, report) if job.keys - settled]
            if not jobs:
                break
            if out_of_time(self.deadline):
                self._cut_short = "the time ran out"
                break
            done_before = len(self._done)
            self._run(jobs)
            progress = len(self._done) > done_before
        return self._finished(report, stopped_before)

    def _run(self, jobs: list[Job[_Attempt]]) -> None:
        results = run_jobs(
            jobs, workers=self.workers, deadline=self.deadline, locks=self.locks
        )
        if len(results) < len(jobs):
            self._cut_short = "the time ran out"
        for job in jobs:
            self._tried |= job.keys
        for job, attempt in results:
            if attempt.done:
                self._done |= job.keys
            self._attempts.update(dict.fromkeys(job.keys, attempt))
            self._closed.update(dict.fromkeys(attempt.closed))
            for turn_dir, save in attempt.saves.items():
                self._attempts[turn_dir] = _Attempt(
                    save.ok, save.reason, save.survivor_pids
                )

    # --- What there is to do ---------------------------------------------------------

    def _jobs(
        self, scan: TargetScan, report: BeadAgentsReport
    ) -> Iterator[Job[_Attempt]]:
        for target in scan.targets:
            if _has_to_be_stopped(target):
                key = target.turn.identity.artifacts_dir
                self._targets[key] = target
                yield Job(frozenset({key}), partial(self._stop, target))
        bundles: dict[Path, list[LaunchTarget]] = {}
        for queued in scan.launches:
            if queued.verdict.kind == "stop" and queued.launch.state == "launch":
                bundles.setdefault(queued.launch.bundle_dir, []).append(queued)
        for launches in bundles.values():
            keys = frozenset(queued.launch.key for queued in launches)
            yield Job(keys, partial(_cancel, launches[0]))
        late = [bead for bead in report.late_beads if bead.waits_for is None]
        if not late:
            return
        if (
            self.deadline is not None
            and self.deadline - time.monotonic() < _CLOSING_SECONDS
        ):
            self._cut_short = "there was not enough time to close late beads"
            return
        yield Job(
            frozenset(_bead_key(bead) for bead in late), partial(self._close, late)
        )

    def _repair(self) -> _Attempt:
        try:
            saves = repair_saves(self.project, beads_dir=self.beads_dir)
        except Exception as exc:  # noqa: BLE001 - the look says what is left.
            _logger.warning(
                "Could not repair the saves of %s", self.project, exc_info=True
            )
            return _Attempt(False, f"interrupted saves could not be finished: {exc}")
        return _Attempt(True, saves=saves)

    def _stop(self, target: TurnTarget) -> _Attempt:
        identity = target.turn.identity
        if identity.gate_id is None and identity.monitor_id is None:
            runner = stop_runner(target, deadline=self.deadline)
            over = runner.outcome not in ("running", "finishing")
            return _Attempt(over, runner.reason, runner.survivor_pids)
        member = stop_member(target)
        over = member.status not in ("pending", "finishing")
        return _Attempt(over, member.reason, member.survivor_pids)

    def _close(self, late: list[LateBead]) -> _Attempt:
        try:
            result = close_late_beads(self.project, self.bead_ids, late)
        except Exception as exc:  # noqa: BLE001 - a later call tries again.
            _logger.warning(
                "Could not close beads of %s that were created late",
                self.project,
                exc_info=True,
            )
            return _Attempt(False, f"it could not be closed: {exc}")
        return _Attempt(result.done, result.reason, closed=result.closed)

    # --- What came of it -------------------------------------------------------------

    def _finished(
        self, report: BeadAgentsReport, stopped_before: frozenset[str]
    ) -> BeadAgentsReport:
        """Return *report*, the last look, with what this call knows on top."""
        agents = [self._with_attempt(agent) for agent in report.agents]
        listed = {agent.key for agent in agents}
        # An open bead covers nobody, so a look does not list whom this call
        # stopped before the bead was opened again.
        agents.extend(
            _describe_again(target)
            for key, target in self._targets.items()
            if key not in listed
        )
        late_beads = []
        for bead in report.late_beads:
            attempt = self._attempts.get(_bead_key(bead))
            if attempt is not None:
                bead = replace(bead, waits_for=attempt.reason)
            late_beads.append(bead)
        report = replace(
            report,
            agents=tuple(agents),
            late_beads=tuple(late_beads),
            newly_stopped=tuple(
                agent.key
                for agent in agents
                if agent.outcome == "stopped" and agent.key not in stopped_before
            ),
            closed_beads=tuple(self._closed),
        )
        return replace(report, cut_short=self._cut_short if report.remaining else None)

    def _with_attempt(self, agent: BeadAgent) -> BeadAgent:
        """Add to *agent* what only the attempt on it found out.

        The look is newer, so an attempt that failed says nothing about an agent
        that is over by now.
        """
        from sase.agent.process_tree import process_is_running

        attempt = self._attempts.get(agent.key)
        if attempt is None or not agent.remaining:
            return agent
        alive = {pid for pid in attempt.survivor_pids if process_is_running(pid)}
        return replace(
            agent,
            reason=attempt.reason or agent.reason,
            survivor_pids=tuple(sorted(alive.union(agent.survivor_pids))),
        )


def _describe_again(target: TurnTarget) -> BeadAgent:
    """Describe a turn whose bead is open again, from its own records."""
    identity, verdict = target.turn.identity, target.verdict
    try:
        turn = read_turn(identity.artifacts_dir, ProjectMarkers(identity.project))
    except (OSError, TurnUnreadableError) as exc:
        return replace(describe_target(target), reason=str(exc))
    if turn is None:
        return replace(describe_target(target), reason="its record is gone")
    if turn.settled:
        verdict = replace(verdict, kind="leave_alone", reason="settled")
    elif not turn.stopping and MONITOR_CANCELED_FIELD not in turn.meta:
        verdict = replace(verdict, kind="not_covered", reason=None)
    return describe_target(replace(target, turn=turn, verdict=verdict))


def _has_to_be_stopped(target: TurnTarget) -> bool:
    """Return whether there is anything to do about a turn right now.

    Also true for one that is over if a stop has yet to finish with it. Any
    other cleanup is up to whoever ended the turn.
    """
    agent = describe_target(target)
    if agent.state == "cleanup":
        return target.turn.stopping or target.turn.saved_work is not None
    return agent.outcome == "running"


def _cancel(queued: LaunchTarget) -> _Attempt:
    """Cancel every covered unit in the bundle of *queued*."""
    try:
        done = cancel_launch(queued.launch, queued.beads_dir)
    except Exception as exc:  # noqa: BLE001 - a later call tries again.
        _logger.warning("Could not cancel %s", queued.launch.key, exc_info=True)
        return _Attempt(False, f"it could not be canceled: {exc}")
    if done:
        return _Attempt(True)
    return _Attempt(False, "whoever launches it is about to cancel it")


def _bead_key(bead: LateBead) -> str:
    return f"bead:{bead.bead_id}"


__all__ = ["DEFAULT_WORKERS", "stop_bead_agents"]
