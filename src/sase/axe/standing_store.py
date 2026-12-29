"""Read and record a standing task's runs in its project's bead store."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead.model import Issue, Status
from sase.core import bead_mutation_facade, bead_read_facade
from sase.core.axe_chop_facade import decide_standing_start
from sase.core.time import local_timezone_name, parse_local

from ._config_types import StandingRunsConfig

if TYPE_CHECKING:
    from sase.bead.background_store import WritableBeadStore

_ACTIVE = (Status.OPEN, Status.CLAIMED, Status.IN_PROGRESS, Status.SNOOZED)
_VERDICTS = frozenset({"fixed", "missed", "interrupted", "already_true"})

#: Covers the seven days an item stays set aside, at up to forty runs a day.
HISTORY_RUNS = 500
_HISTORY_DAYS = 12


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
    limit = max(HISTORY_RUNS, _HISTORY_DAYS * policy.per_day)
    return bead_read_facade.run_page(beads_dir, task.id, limit=limit)[1]


def decide_start(
    task: Issue,
    runs: Iterable[Issue],
    *,
    project: str,
    policy: StandingRunsConfig,
    findings: Sequence[Mapping[str, Any]] | None,
    proposed_items: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Ask the core whether a run may start on *task*, and for which items."""
    return decide_standing_start(
        {
            "now": datetime.now(UTC).isoformat(),
            "timezone": local_timezone_name() or "UTC",
            "recent_runs": [_history_entry(run, project) for run in runs],
            "findings": findings,
            "proposed_items": proposed_items,
            "per_day": policy.per_day,
            "paused": bool(task.task_type_fields.get("paused_at", "").strip()),
            "resumed_at": _timestamp(task.task_type_fields.get("resumed_at")),
            "closed": task.status is Status.CLOSED,
        }
    )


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
        self._publish()
        if run.status is Status.CLOSED:
            return run
        return self.hold_run(ref)

    def hold_run(self, external_ref: str) -> Issue:
        """Make the standing task depend on its open run, if it does not yet."""
        run = self._write(
            lambda: bead_mutation_facade.hold_standing_run(self.beads_dir, external_ref)
        )
        self._publish()
        return run

    def repair_hold(self, task: Issue) -> None:
        """Restore the dependency that a crash kept from an open run."""
        held = {dependency.depends_on_id for dependency in task.dependencies}
        for run in self._open_runs():
            if (
                run.works_on is not None
                and run.works_on.bead_id == task.id
                and run.id not in held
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
        self._write(
            lambda: bead_mutation_facade.settle_standing_run(
                self.beads_dir,
                run.id,
                {
                    "verdict": "interrupted",
                    "summary": f"No agent started: {reason}",
                    "verify": f"Read the last run of {job} with sase axe job runs.",
                    "no_evidence": "No agent started, so nothing was changed.",
                    "recorded_by": job,
                },
            )
        )
        self._publish()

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

    def _publish(self) -> None:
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


def _history_entry(run: Issue, project: str) -> dict[str, Any]:
    """Describe one run to the core. *project* stands in for a missing item."""
    started_at = _timestamp(run.created_at)
    if run.status is Status.READY:
        return {"state": "ready"}
    if run.status is not Status.CLOSED:
        return {"state": "open", "started_at": started_at}
    verdict = run.task_type_fields.get("verdict", "")
    if verdict not in _VERDICTS:
        return {"state": "canceled", "started_at": started_at}
    items = run.task_type_fields.get("item", "").splitlines()
    return {
        "state": "settled",
        "started_at": started_at,
        "ended_at": _timestamp(run.closed_at),
        "verdict": verdict,
        "items": list(dict.fromkeys(filter(str.strip, items))) or [project],
    }


def _timestamp(value: str | None) -> str | None:
    parsed = parse_local(value) if value else None
    return None if parsed is None else parsed.astimezone(UTC).isoformat()


__all__ = [
    "HISTORY_RUNS",
    "StandingRefusal",
    "StandingStore",
    "StandingStoreError",
    "decide_start",
    "find_standing_task",
    "leased_standing_store",
    "publish_store",
    "recent_runs",
    "set_aside_items",
    "standing_project",
]
