"""One pass of the ``bead_cancel_checks`` job.

A pass first notes what is new: a bead that was closed since the last one, or an
unfinished turn that shows up below a closed bead. It asks the core rule about
those only. Then it stops the agents of the canceled beads it found, along with
those that an earlier pass could not finish.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.scripts._bead_cancel_checks_state import CancelChecksState, StoreState

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import BeadAgentsReport

#: When a pass stops nobody else. The job's timeout in default_config.yml has to
#: leave room for the last look that comes on top.
WORK_SECONDS = 45.0

_LOCATE_SECONDS = 300.0
_FIRST_DELAY_SECONDS = 10.0
_LAST_DELAY_SECONDS = 300.0

#: How long an agent may take to stop before a person hears of it.
_STUBBORN_SECONDS = 60.0


class _StoreUnreadableError(Exception):
    """A bead store could not be read, so nothing in it counts as seen."""


@dataclass
class PassCounts:
    """What one pass did, for the job's summary."""

    stores: int = 0
    armed: int = 0
    canceled: int = 0
    stopped: int = 0
    pending: int = 0
    failed: int = 0
    warnings: list[str] = field(default_factory=list)

    def fields(self) -> dict[str, int]:
        return {
            "stores": self.stores,
            "armed": self.armed,
            "canceled": self.canceled,
            "stopped": self.stopped,
            "pending": self.pending,
            "failed": self.failed,
        }

    def fail(self, project: str, exc: Exception) -> None:
        self.failed += 1
        self.warnings.append(f"{project}: {exc}")


def run_pass(
    state: CancelChecksState,
    save: Callable[[], None],
    *,
    now: float,
    deadline: float,
) -> PassCounts:
    """Stop the agents of newly canceled beads and update *state*.

    *deadline* is a ``time.monotonic()`` value. *save* writes *state*, and is
    called before anybody is stopped, so a pass that dies loses no cancel.
    """
    counts = PassCounts()
    _locate_stores(state, now, counts)
    turns = _unfinished_turns()
    for project, store in state.stores.items():
        if not Path(store.beads_dir).is_dir():
            continue
        counts.stores += 1
        try:
            _note_what_is_new(store, turns.get(project, {}), counts)
        except Exception as exc:  # noqa: BLE001 - the other stores still count.
            counts.fail(project, exc)
    save()

    due = [
        (store.look_at, project)
        for project, store in state.stores.items()
        if store.pending and store.look_at <= now
    ]
    for _look_at, project in sorted(due):
        if time.monotonic() >= deadline:
            break
        try:
            _stop_agents(project, state.stores[project], now, deadline, counts)
        except Exception as exc:  # noqa: BLE001 - the other stores still count.
            counts.fail(project, exc)
        save()
    counts.pending = sum(len(store.pending) for store in state.stores.values())
    return counts


# --- What is new ---------------------------------------------------------------------


def _locate_stores(state: CancelChecksState, now: float, counts: PassCounts) -> None:
    """Look up every enabled project's store, unless that was done just now."""
    if 0 <= now - state.located_at < _LOCATE_SECONDS:
        return
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core.paths import sase_projects_dir
    from sase.core.project_lifecycle_facade import list_project_records

    records = list_project_records(
        sase_projects_dir(), "enabled", include_home=False, projects_only=True
    )
    projects = [record.project_name for record in records if record.is_project]
    for project in state.stores.keys() - set(projects):
        del state.stores[project]
    for project in projects:
        try:
            beads_dir = canonical_beads_dir_for_project(project)
        except Exception as exc:  # noqa: BLE001 - keep what is known about it.
            counts.fail(project, exc)
            continue
        if beads_dir is None:
            continue
        store = state.stores.setdefault(project, StoreState(str(beads_dir)))
        store.beads_dir = str(beads_dir)
    state.located_at = now


def _unfinished_turns() -> dict[str, dict[str, str]]:
    """Return the launch bead of every turn that has not ended, by project.

    Goes by the artifact index. Without one, only the closes count.
    """
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        load_agent_artifact_index_projection,
    )

    index = default_agent_artifact_index_path()
    if not index.is_file():
        return {}
    try:
        payload = load_agent_artifact_index_projection(
            index, ("artifact_dir", "project_name", "launch_bead_id", "has_done_marker")
        )
    except Exception:  # noqa: BLE001 - a busy index is there for the next pass.
        return {}
    turns: dict[str, dict[str, str]] = {}
    for artifacts_dir, project, bead_id, done in payload["rows"]:
        if bead_id and not done:
            turns.setdefault(project, {})[artifacts_dir] = bead_id
    return turns


def _note_what_is_new(
    store: StoreState, turns: Mapping[str, str], counts: PassCounts
) -> None:
    """Add the cancels that *store* does not know yet to its pending ones.

    Raises before it changes anything if the store cannot be read.
    """
    from sase.agent.bead_cancel import covering_cancels
    from sase.core import bead_read_facade as beads

    beads_dir = Path(store.beads_dir)
    fingerprint = beads.store_fingerprint(beads_dir)
    if fingerprint is None:
        raise _StoreUnreadableError("its bead store could not be read")
    closed = store.closed
    launches: dict[str, Mapping[str, Any]] = {}
    if fingerprint.token != store.fingerprint:
        now_closed = set(beads.closed_ids(beads_dir))
        # A store in the middle of a sync can miss beads. Only one that is there
        # and open again counts as reopened.
        reopened = beads.statuses_for_ids(beads_dir, sorted(closed - now_closed))
        launches = {
            bead_id: {"launch_bead_id": bead_id} for bead_id in now_closed - closed
        }
        closed = (closed | now_closed) - reopened.keys()
    suspects = {
        path: bead_id
        for path, bead_id in turns.items()
        if Path(path).name not in store.judged
        and not closed.isdisjoint(_lineage(bead_id))
    }

    if not store.fingerprint:
        # Whatever was canceled before the first pass stops nobody.
        counts.armed += 1
    else:
        launches.update(_launch_facts(beads_dir, suspects))
        covered = covering_cancels(beads_dir, launches)
        found = {cancel.canceled_bead_id for cancel in covered.values()}
        if found - store.pending:
            counts.canceled += len(_topmost(found - store.pending))
            store.pending = _topmost(store.pending | found)
            store.delay = store.look_at = 0.0
    live = {Path(path).name for path in turns}
    store.judged = (store.judged & live) | {Path(path).name for path in suspects}
    store.closed = closed
    store.fingerprint = fingerprint.token


def _launch_facts(
    beads_dir: Path, turns: Mapping[str, str]
) -> dict[str, Mapping[str, Any]]:
    """Return what each turn recorded about its launch.

    Leaves out a turn whose bead is gone. Asking the core about such a bead
    makes it read the whole store.
    """
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.core.bead_read_facade import statuses_for_ids

    if not turns:
        return {}
    known = statuses_for_ids(beads_dir, sorted(set(turns.values())))
    return {
        path: {**read_live_agent_meta(path), "launch_bead_id": bead_id}
        for path, bead_id in turns.items()
        if bead_id in known
    }


# --- Stopping ------------------------------------------------------------------------


def _stop_agents(
    project: str,
    store: StoreState,
    now: float,
    deadline: float,
    counts: PassCounts,
) -> None:
    from sase.agent.bead_stop import stop_bead_agents
    from sase.core.bead_read_facade import statuses_for_ids

    beads_dir = Path(store.beads_dir)
    # Until a call returns, assume that it changes nothing.
    store.delay = min(max(store.delay * 2, _FIRST_DELAY_SECONDS), _LAST_DELAY_SECONDS)
    store.look_at = now + store.delay
    # A bead that was removed from the store can never be reported as done.
    store.pending &= statuses_for_ids(beads_dir, sorted(store.pending)).keys()
    if not store.pending:
        return
    report = stop_bead_agents(
        project, sorted(store.pending), deadline=deadline, beads_dir=beads_dir
    )
    if report.disabled:
        return
    counts.stopped += len(report.newly_stopped)
    left = _left(report, store.pending)
    if report.newly_stopped or report.closed_beads or left != store.pending:
        store.delay = store.look_at = 0.0
    store.pending = left
    _tell_about_problems(store, report, now)


def _left(report: BeadAgentsReport, pending: set[str]) -> set[str]:
    """Return the beads of *pending* that a later pass has to look at again."""
    if not report.remaining:
        return set()
    unfinished = [
        *(agent.canceled_bead_id for agent in report.agents if agent.remaining),
        *(bead.canceled_bead_id for bead in report.late_beads),
    ]
    left = set()
    for bead_id in unfinished:
        above = pending.intersection(_lineage(bead_id or ""))
        if not above:
            return set(pending)
        left |= above
    return set(pending) if report.gaps else left


def _tell_about_problems(
    store: StoreState, report: BeadAgentsReport, now: float
) -> None:
    """Send a notice about each problem that is new."""
    from sase.scripts._bead_cancel_checks_notices import (
        notify_still_running,
        notify_unsaved_work,
    )

    store.running_since = {
        agent.key: store.running_since.get(agent.key, now)
        for agent in report.still_running
    }
    problems = [
        (f"running:{agent.key}", notify_still_running, agent)
        for agent in report.still_running
        if now - store.running_since[agent.key] >= _STUBBORN_SECONDS
    ]
    problems.extend(
        (f"unsaved:{agent.key}", notify_unsaved_work, agent)
        for agent in report.agents
        if agent.save_errors
        and not agent.remaining
        # Otherwise workspace retention has sent a notice about the workspace.
        and agent.retained_workspace is None
    )
    for problem, notify, agent in problems:
        if problem not in store.reported:
            notify(agent)
            store.reported.append(problem)


def _topmost(bead_ids: Iterable[str]) -> set[str]:
    """Return *bead_ids* without those that have another one above them."""
    wanted = set(bead_ids)
    return {
        bead_id
        for bead_id in wanted
        if wanted.isdisjoint(_lineage(bead_id) - {bead_id})
    }


def _lineage(bead_id: str) -> set[str]:
    """Return *bead_id* and the beads above it, which its ID spells out."""
    parts = bead_id.split(".")
    return {".".join(parts[:end]) for end in range(1, len(parts) + 1)}


__all__ = ["WORK_SECONDS", "PassCounts", "run_pass"]
