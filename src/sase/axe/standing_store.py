"""Read and record a standing task's runs in its project's bead store."""

from __future__ import annotations

import fcntl
import logging
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead.model import Issue, Status
from sase.bead.runs import is_run_on
from sase.core import bead_mutation_facade, bead_read_facade
from sase.core.axe_chop_facade import decide_standing_start, decide_standing_verdict
from sase.core.time import local_timezone_name, parse_local

from . import state
from ._config_types import StandingRunsConfig
from .standing_reviewed import read_verdicts, stored_verdict, verdict_key

if TYPE_CHECKING:
    from sase.bead.background_store import WritableBeadStore

    from .standing_agents import RunEnd

_logger = logging.getLogger(__name__)

_ACTIVE = (Status.OPEN, Status.CLAIMED, Status.IN_PROGRESS, Status.SNOOZED)
_VERDICTS = frozenset({"fixed", "missed", "interrupted", "already_true"})

#: Covers the seven days an item stays set aside, at up to forty runs a day.
HISTORY_RUNS = 500
HISTORY_DAYS = 12


class StandingStoreError(Exception):
    """The store could not be read or written, so nothing is known or changed."""


class StandingRefusal(Exception):
    """The store has the task or the run in a state that allows no launch."""


def standing_project(target: Mapping[str, Any]) -> str:
    """Return the directory name of the project that a job target names."""
    from sase.bead.store_locator import canonical_beads_dir_for_project

    project = str(target.get("project") or "").strip()
    if not project or canonical_beads_dir_for_project(project) is not None:
        return project
    from sase.bead.cross_project import enabled_project_store_snapshots

    for store in enabled_project_store_snapshots():
        if project.casefold() in {ref.casefold() for ref in store.project_refs}:
            return store.origin.project_key
    return project


def find_standing_task(beads_dir: Path, key: str) -> Issue | None:
    """Return the project's standing task for *key*, closed ones included."""
    _, tasks = bead_read_facade.list_issue_page(beads_dir, task_types=["standing"])
    ref = f"standing:{key}"
    return next((task for task in tasks if task.external_ref == ref), None)


def recent_runs(
    beads_dir: Path, task: Issue, policy: StandingRunsConfig
) -> list[Issue]:
    """Return enough of *task*'s runs, newest first, for :func:`decide_start`."""
    limit = max(HISTORY_RUNS, HISTORY_DAYS * policy.per_day)
    return bead_read_facade.run_page(beads_dir, task.id, limit=limit)[1]


def decide_start(
    task: Issue,
    runs: Iterable[Issue],
    *,
    project: str,
    policy: StandingRunsConfig,
    findings: Sequence[Mapping[str, Any]] | None,
    proposed_items: Sequence[str] | None = None,
    manual: bool = False,
) -> dict[str, Any]:
    """Ask the core whether a run may start on *task*, and for which items.

    The daily limit does not hold for a *manual* start.
    """
    return start_decision(
        _history(task, runs, project),
        policy=policy,
        findings=findings,
        proposed_items=proposed_items,
        manual=manual,
        closed=task.status is Status.CLOSED,
        **_pause_facts(task),
    )


def start_decision(
    history: Sequence[Mapping[str, Any]],
    *,
    policy: StandingRunsConfig,
    findings: Sequence[Mapping[str, Any]] | None,
    proposed_items: Sequence[str] | None = None,
    **task_facts: Any,
) -> dict[str, Any]:
    """Ask the core whether a run may start after *history*."""
    return decide_standing_start(
        {
            "now": datetime.now(UTC).isoformat(),
            "timezone": local_timezone_name() or "UTC",
            "recent_runs": history,
            "findings": findings,
            "proposed_items": proposed_items,
            "per_day": policy.per_day,
            "paused": False,
            **task_facts,
        }
    )


def decide_verdict(
    task: Issue,
    runs: Iterable[Issue],
    *,
    project: str,
    items: Sequence[str],
    end: RunEnd,
    findings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Ask the core how the run on *items* went. *runs* are the ones before it."""
    return verdict_decision(
        _history(task, runs, project),
        items=items,
        end=end,
        findings=findings,
        **_pause_facts(task),
    )


def verdict_decision(
    history: Sequence[Mapping[str, Any]],
    *,
    items: Sequence[str],
    end: RunEnd,
    findings: Sequence[Mapping[str, Any]],
    **task_facts: Any,
) -> dict[str, Any]:
    """Ask the core how a run on *items* went, given the fresh *findings*."""
    if end == "unstarted":
        # Nobody worked on it. Only its own items say whether anybody has to.
        findings = [finding for finding in findings if finding["item"] in items]
        end = "interrupted" if findings else "unstarted"
    return decide_standing_verdict(
        {
            "now": datetime.now(UTC).isoformat(),
            "recent_runs": history,
            "findings": findings,
            "items": items,
            "end": end,
            "paused": False,
            **task_facts,
        }
    )


def _pause_facts(task: Issue) -> dict[str, Any]:
    return {
        "paused": bool(task.task_type_fields.get("paused_at", "").strip()),
        "resumed_at": _timestamp(task.task_type_fields.get("resumed_at")),
    }


def set_aside_items(
    target: Mapping[str, Any], key: str, policy: StandingRunsConfig
) -> list[str]:
    """Return the findings that no run may work on now, for the job script.

    Reads the store that people read, and gives nothing when that fails: the
    decision after the script asks again and has the last word.
    """
    from sase.bead.store_locator import canonical_beads_dir_for_project

    try:
        project = standing_project(target)
        beads_dir = canonical_beads_dir_for_project(project)
        task = find_standing_task(beads_dir, key) if beads_dir else None
        if beads_dir is None or task is None:
            return []
        runs = recent_runs(beads_dir, task, policy)
        decision = decide_start(
            task, runs, project=project, policy=policy, findings=None
        )
        return [str(item) for item in decision["set_aside"]]
    except (OSError, RuntimeError, ValueError):
        return []


@dataclass(frozen=True)
class StandingStore:
    """One leased bead store, written as SASE itself."""

    _store: WritableBeadStore

    @property
    def beads_dir(self) -> Path:
        return self._store.beads_dir

    def record_run(self, request: Mapping[str, Any]) -> Issue:
        """Record and publish the run for ``external_ref``, then hold its task.

        Repeating it finds the same run. Publishing can renumber a new bead, so
        the returned run is the one to use. It can be closed already. Raises
        :class:`StandingRefusal` when the core allows no run.
        """
        ref = str(request["external_ref"])
        run = self._write(
            lambda: bead_mutation_facade.start_standing_run(self.beads_dir, request)
        )
        self.publish()
        if run.status is Status.CLOSED:
            return run
        return self.hold_run(ref)

    def hold_run(self, external_ref: str) -> Issue:
        """Make the standing task depend on its open run, if it does not yet."""
        run = self._write(
            lambda: bead_mutation_facade.hold_standing_run(self.beads_dir, external_ref)
        )
        self.publish()
        return run

    def repair_hold(self, task: Issue) -> None:
        """Restore the dependency that a crash kept from an open run."""
        held = {dependency.depends_on_id for dependency in task.dependencies}
        for run in self.open_runs(task):
            if (
                run.id not in held
                and task.status is not Status.CLOSED
                and not task.task_type_fields.get("paused_at", "").strip()
            ):
                # A refusal means that the decision will not allow a run either.
                with suppress(StandingRefusal):
                    self.hold_run(run.external_ref)

    def settle_unstarted(self, external_ref: str, *, job: str, reason: str) -> None:
        """Close the run as interrupted, because none of its agents started.

        Does nothing when the run is closed already or was never recorded.
        """
        run = next(
            (run for run in self._open_runs() if run.external_ref == external_ref),
            None,
        )
        if run is None:
            return
        self.settle(
            run,
            {
                "verdict": "interrupted",
                "summary": f"No agent started: {reason}",
                "verify": f"Read the last run of {job} with sase axe job runs.",
                "no_evidence": "No agent started, so nothing was changed.",
                "recorded_by": job,
            },
        )

    def save_endings(
        self, project: str, bead_id: str, *, archived: bool = False
    ) -> None:
        """Save how the agents of run *bead_id* ended that it does not say yet.

        Leaves it to the caller to publish that. Safe to repeat. An ending that the
        core refuses is logged, because it must not keep a verdict back.
        """
        from sase.bead.sync import bead_store_write_lock

        from .standing_endings import record_endings

        with bead_store_write_lock(self.beads_dir) as already_locked:
            try:
                bead = bead_read_facade.show(self.beads_dir, bead_id)
                record_endings(self.beads_dir, project, bead, archived=archived)
            except (KeyError, ValueError) as exc:
                _logger.warning("Could not save all endings of %s: %s", bead_id, exc)
            self.commit(already_locked=already_locked)

    def settle(self, run: Issue, request: Mapping[str, Any]) -> Issue:
        """Close *run* with the verdict in *request*. Safe to repeat."""
        settled = self._write(
            lambda: bead_mutation_facade.settle_standing_run(
                self.beads_dir, run.id, request
            )
        )
        self.publish()
        return settled

    def store_verdict(self, bead: Issue, fields: Mapping[str, str]) -> None:
        """Store the verdict on *bead*, a closed reviewed run. Safe to repeat.

        *fields* are those of a settled run. Leaves it to the caller to publish.
        """
        request = {
            "verdict": fields["verdict"],
            "items": _lines(fields, "item"),
            "missed_items": _lines(fields, "missed_items"),
            "closed_at": bead.closed_at,
        }
        self._write(
            lambda: bead_mutation_facade.store_reviewed_verdict(
                self.beads_dir, bead.id, request
            )
        )

    def cancel_request(self, request: Issue, reason: str) -> None:
        """Close *request*, which never became a run, and publish that."""
        self._write(
            lambda: bead_mutation_facade.close(
                self.beads_dir, [request.id], reason=reason, resolution="canceled"
            )[0]
        )
        self.publish()

    def pause(self, task: Issue, reason: str) -> None:
        """Pause *task* and publish that. Safe to repeat."""
        now = datetime.now(UTC).isoformat()
        self._write(
            lambda: bead_mutation_facade.set_standing_pause(
                self.beads_dir, task.id, reason, now=now
            )
        )
        self.publish()

    def open_runs(self, task: Issue) -> list[Issue]:
        """Return the runs on *task* that started and have not ended."""
        return [run for run in self._open_runs() if is_run_on(run, task.id)]

    def _open_runs(self) -> list[Issue]:
        return bead_read_facade.list_issue_page(
            self.beads_dir, statuses=_ACTIVE, task_types=["run"]
        )[1]

    def _write(self, mutate: Any) -> Issue:
        from sase.bead._store_contention import is_bead_store_lock_timeout
        from sase.bead.changes.origin import bead_event_origin
        from sase.bead.sync import bead_store_write_lock

        with bead_store_write_lock(self.beads_dir) as already_locked:
            try:
                with bead_event_origin("host"):
                    run: Issue = mutate()[0]
            except (KeyError, ValueError) as exc:
                if is_bead_store_lock_timeout(exc):
                    raise
                raise StandingRefusal(str(exc)) from exc
            self.commit(already_locked=already_locked)
        return run

    def commit(self, *, already_locked: bool) -> None:
        from sase.bead._sync_git_write import commit_bead_state

        commit_bead_state(
            self.beads_dir,
            message="chore(beads): update a standing task's run",
            auto_commit_type="beads",
            op_prefix="bead.standing_run",
            already_locked=already_locked,
            mutation_origin="machine",
            operation_context=self._store.context,
        )

    def publish(self) -> None:
        """Push what this store has and its remote does not."""
        from sase.bead.background_store import schedule_beads_sidecar_convergence

        publish_store(self.beads_dir)
        schedule_beads_sidecar_convergence(self._store.project)


@contextmanager
def leased_standing_store(project: str, *, holder: str) -> Iterator[StandingStore]:
    """Lease a writable store of *project* that has everything published so far.

    Raises :class:`StandingStoreError` for whatever keeps it from being leased,
    read or written, also from inside the block.
    """
    from sase.bead.background_store import writable_bead_store_for_machine
    from sase.bead.sync import bead_store_write_lock, refresh_bead_store

    try:
        with writable_bead_store_for_machine(
            project, workflow="standing_run", holder=holder
        ) as leased:
            store = StandingStore(leased)
            # What a call that died here had written is in the way of a refresh.
            with bead_store_write_lock(store.beads_dir) as already_locked:
                store.commit(already_locked=already_locked)
            refresh_bead_store(store.beads_dir)
            yield store
    except (StandingRefusal, StandingStoreError):
        raise
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        raise StandingStoreError(f"the bead store of {project} failed: {exc}") from exc


@contextmanager
def only_start(project: str, key: str) -> Iterator[bool]:
    """Yield whether this is the only start or settlement of the task on this host.

    Two starts lease two clones, and neither sees the other's run before it is
    published. The lock ends with the process, so a crash never leaves it.
    """
    path = state.axe_state_dir() / "standing" / f"{project}--{key}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def publish_store(beads_dir: Path) -> None:
    """Push what is committed in *beads_dir*, or raise :class:`StandingStoreError`."""
    from sase.bead.sync import (
        MUTATION_PUBLICATION_WORKER_LOCK_WAIT_SECONDS,
        push_bead_work_launch,
        verify_bead_store_published,
    )

    if verify_bead_store_published(beads_dir).published:
        return
    pushed = push_bead_work_launch(
        beads_dir, worker_lock_wait=MUTATION_PUBLICATION_WORKER_LOCK_WAIT_SECONDS
    )
    if not pushed.pushed and not pushed.skipped_no_remote:
        why = pushed.error or "another sync is running"
        raise StandingStoreError(f"the bead store could not be published: {why}")


def _history(task: Issue, runs: Iterable[Issue], project: str) -> list[dict[str, Any]]:
    """Describe *runs* to the core, with the verdicts on those a person reviewed."""
    key = task.external_ref.removeprefix("standing:")
    verdicts = read_verdicts(project, key)
    return [
        _history_entry(
            run,
            project,
            stored_verdict(run)
            or verdicts.get(verdict_key(run))
            or run.task_type_fields,
        )
        for run in runs
    ]


def _history_entry(
    run: Issue, project: str, fields: Mapping[str, str]
) -> dict[str, Any]:
    """Describe one run to the core. *project* stands in for a missing item."""
    started_at = _timestamp(run.created_at)
    if run.status is Status.READY:
        return {"state": "ready"}
    if run.status is not Status.CLOSED:
        return {"state": "open", "started_at": started_at}
    verdict = fields.get("verdict", "")
    if verdict not in _VERDICTS:
        return {"state": "canceled", "started_at": started_at}
    missed = _lines(fields, "missed_items")
    return {
        "state": "settled",
        "started_at": started_at,
        "ended_at": _timestamp(run.closed_at),
        "verdict": verdict,
        "items": _lines(fields, "item") or [project],
        **({"missed_items": missed} if missed else {}),
    }


def _lines(fields: Mapping[str, str], field: str) -> list[str]:
    lines = fields.get(field, "").split("\n")
    return list(dict.fromkeys(filter(str.strip, lines)))


def _timestamp(value: str | None) -> str | None:
    parsed = parse_local(value) if value else None
    return None if parsed is None else parsed.astimezone(UTC).isoformat()


__all__ = [
    "HISTORY_DAYS",
    "HISTORY_RUNS",
    "StandingRefusal",
    "StandingStore",
    "StandingStoreError",
    "decide_start",
    "decide_verdict",
    "find_standing_task",
    "leased_standing_store",
    "only_start",
    "publish_store",
    "recent_runs",
    "set_aside_items",
    "standing_project",
    "start_decision",
    "verdict_decision",
]
