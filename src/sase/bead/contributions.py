"""Save what each follower of a bead did on the bead itself.

Run records stay on one machine and are removed in time. A contribution is part
of the bead, so it does neither.

A detached worker saves an agent's contribution after its runner has exited. It
never delays the agent, survives the stop that ended it, and sees how the run
really ended. A worker can fail or never start, so the owner's first turn and
the next launch of the bead save what is missing. Saving twice changes nothing.

An agent of a standing task's run follows no bead. The worker saves its ending
on the run (:mod:`sase.axe.standing_endings`), and the scheduler what is missing.
"""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.changes.session import (
    change_session_name,
    run_change_session,
)
from sase.core.process_identity import process_identity_token

if TYPE_CHECKING:
    from sase.bead.model import BeadContribution, Issue

    #: Returns what the bead lacks, given the project, the bead and its store.
    type FindMissing = Callable[[str, Issue, Path], list[BeadContribution]]

_logger = logging.getLogger(__name__)

_RUNNER_EXIT_SECONDS = 120.0
_POLL_SECONDS = 0.5
_PUSH_ATTEMPTS = 3


def save_after_exit(artifacts_dir: Path | str) -> None:
    """Save the contribution of the run in *artifacts_dir* once this process ends.

    Does nothing for an agent that follows no bead and has no launch bead. The
    worker also saves nothing if the agent goes on in another turn.
    """
    from sase.agent.cut_off import read_meta

    session = run_change_session(artifacts_dir)
    if session is None or session.is_owner:
        # Only the worker looks whether that bead is a run on a standing task.
        launch_bead_id = read_meta(artifacts_dir).get("launch_bead_id")
        if isinstance(launch_bead_id, str) and launch_bead_id:
            _start_worker(launch_bead_id, "--run", "--after-pid", str(os.getpid()))
    else:
        _start_worker(
            session.bead_id,
            "--agent",
            change_session_name(session.session_id),
            "--after-pid",
            str(os.getpid()),
        )


def save_missing_in_background(artifacts_dir: Path | str) -> None:
    """Save what followers left unsaved, for the owner that now starts."""
    session = run_change_session(artifacts_dir)
    if session is not None and session.is_owner and _has_followers(session.bead_id):
        _start_worker(session.bead_id)


def save_missing_before_launch(bead_id: str) -> None:
    """Save what followers left unsaved, before a launch removes their runs."""
    try:
        if _has_followers(bead_id):
            _save_missing_contributions(bead_id)
    except Exception as exc:  # noqa: BLE001 - a launch never depends on this.
        _logger.warning("Could not save contributions to bead %s: %s", bead_id, exc)


def _save_missing_contributions(bead_id: str, *, agent: str | None = None) -> int:
    """Save every contribution *bead_id* lacks, or only *agent*'s; count them.

    Raises whatever keeps the store from being leased, read or written.
    """
    from sase.bead.followers import unsaved_contributions

    return _save_missing(
        bead_id,
        lambda _project, bead, beads_dir: unsaved_contributions(
            bead, beads_dir=beads_dir, agent=agent
        ),
        holder=f"bead-contribution:{agent or bead_id}",
    )


def _save_run_endings(bead_id: str) -> int:
    """Save how the agents of run *bead_id* ended that are over; count them.

    Does nothing for a bead that is no run on a standing task.
    """
    from sase.axe.standing_agents import QUIET_SECONDS
    from sase.axe.standing_endings import is_standing_run, unsaved_endings
    from sase.bead.operation_context import resolve_operation_context_for_targets
    from sase.core.bead_read_facade import show

    context = resolve_operation_context_for_targets([bead_id], cwd=Path.home())
    if context.project_key is None or not is_standing_run(
        context.beads_dir, show(context.beads_dir, bead_id)
    ):
        return 0
    # An agent that hands over to another turn looks for a moment as if it ended.
    time.sleep(QUIET_SECONDS + 1)
    return _save_missing(
        bead_id,
        lambda project, bead, _beads_dir: unsaved_endings(project, bead),
        holder=f"run-ending:{bead_id}",
    )


def _save_missing(bead_id: str, find: FindMissing, *, holder: str) -> int:
    """Save what *find* says that *bead_id* lacks, and count it."""
    from sase.bead._sync_diagnostics import is_in_tree_beads_dir
    from sase.bead.background_store import (
        schedule_beads_sidecar_convergence,
        writable_bead_store_for_machine,
    )
    from sase.bead.mutation_commit import require_mutation_commit_message
    from sase.bead.operation_context import resolve_operation_context_for_targets
    from sase.bead._sync_git_write import commit_bead_state
    from sase.bead.sync import bead_store_write_lock, refresh_bead_store
    from sase.core.bead_read_facade import show

    # The home directory belongs to no project, so the ID alone picks the store.
    context = resolve_operation_context_for_targets([bead_id], cwd=Path.home())
    project = context.project_key
    # Look in the store at hand first: most of the time nothing is missing.
    bead = show(context.beads_dir, bead_id)
    if not find(project or "", bead, context.beads_dir):
        return 0
    if project is None or is_in_tree_beads_dir(context.beads_dir):
        # Such a store is published with the project's own commits.
        _logger.info("The store of bead %s takes no contributions", bead_id)
        return 0

    with writable_bead_store_for_machine(
        project,
        workflow="bead_contribution",
        holder=holder,
    ) as store:
        beads_dir = store.beads_dir

        def commit(already_locked: bool) -> None:
            commit_bead_state(
                beads_dir,
                message=require_mutation_commit_message("contribution", [bead_id]),
                auto_commit_type="beads",
                op_prefix="bead.contribution",
                already_locked=already_locked,
                mutation_origin="machine",
                operation_context=store.context,
            )

        # What a call that died here had written is in the way of a refresh.
        with bead_store_write_lock(beads_dir) as already_locked:
            commit(already_locked)
        refresh_bead_store(beads_dir)
        with bead_store_write_lock(beads_dir) as already_locked:
            missing = find(project, show(beads_dir, bead_id), beads_dir)
            for contribution in missing:
                _record(beads_dir, bead_id, contribution)
            commit(already_locked)
        _publish(beads_dir)
        schedule_beads_sidecar_convergence(store.project)
    return len(missing)


def _record(beads_dir: Path, bead_id: str, contribution: BeadContribution) -> None:
    """Save *contribution*, without the references that the core refuses.

    It refuses the whole contribution over one of them. Only a path can be in a
    form it does not take, such as one with a space.
    """
    from sase.core.bead_mutation_facade import record_contribution

    refs = contribution.refs
    try:
        record_contribution(beads_dir, bead_id, contribution)
        return
    except ValueError as exc:
        kept = tuple(ref for ref in refs if not ref.startswith(("file:~", "file:/")))
        if kept == refs:
            raise
        _logger.warning(
            "Left the saved diffs of %s out of its contribution to bead %s: %s",
            contribution.agent,
            bead_id,
            exc,
        )
    left_out = len(refs) - len(kept)
    record_contribution(
        beads_dir,
        bead_id,
        replace(contribution, refs=kept, more_refs=contribution.more_refs + left_out),
    )


def _publish(beads_dir: Path) -> None:
    """Push the store, also when other followers of the swarm push at once."""
    from sase.bead.sync import (
        MUTATION_PUBLICATION_WORKER_LOCK_WAIT_SECONDS,
        push_bead_work_launch,
        verify_bead_store_published,
    )

    error = None
    for _ in range(_PUSH_ATTEMPTS):
        if verify_bead_store_published(beads_dir).published:
            return
        pushed = push_bead_work_launch(
            beads_dir, worker_lock_wait=MUTATION_PUBLICATION_WORKER_LOCK_WAIT_SECONDS
        )
        if pushed.pushed or pushed.skipped_no_remote:
            return
        error = pushed.error or "another sync is running"
    if error is not None:
        raise RuntimeError(f"the bead store could not be published: {error}")


def _has_followers(bead_id: str) -> bool:
    from sase.bead.changes.followers import bead_readers

    try:
        readers = bead_readers(bead_id)
    except Exception as exc:  # noqa: BLE001 - this never stops an agent.
        _logger.warning("Could not list who follows bead %s: %s", bead_id, exc)
        return False
    return any(record.role == "follower" for _, record in readers.records)


def _start_worker(bead_id: str, *args: str) -> None:
    """Start :func:`main` outside this agent's process tree."""
    from sase.core.paths import ensure_sase_directory
    from sase.detach_scope import detach_scope

    try:
        launch = detach_scope(
            [sys.executable, "-m", "sase.bead.contributions", bead_id, *args],
            description="SASE bead contribution",
            unit_prefix="sase-bead-contribution",
        )
        log_path = Path(ensure_sase_directory("logs")) / "bead_contributions.log"
        with log_path.open("a", encoding="utf-8") as log:
            subprocess.Popen(
                launch.argv,
                cwd=Path.home(),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=launch.start_new_session,
            )
    except Exception as exc:  # noqa: BLE001 - the next launch saves it instead.
        _logger.warning("Could not save contributions to bead %s: %s", bead_id, exc)


def _wait_for_exit(pid: int, *, timeout: float = _RUNNER_EXIT_SECONDS) -> None:
    """Wait until *pid* is gone, or for *timeout* seconds."""
    identity = process_identity_token(pid)
    deadline = time.monotonic() + timeout
    while identity and process_identity_token(pid) == identity:
        if time.monotonic() >= deadline:
            return
        time.sleep(_POLL_SECONDS)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the worker that the functions above start."""
    parser = argparse.ArgumentParser(prog="sase.bead.contributions")
    parser.add_argument("bead_id")
    parser.add_argument("--agent")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--after-pid", type=int)
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    if args.after_pid is not None:
        _wait_for_exit(args.after_pid)
    try:
        if args.run:
            _save_run_endings(args.bead_id)
        else:
            _save_missing_contributions(args.bead_id, agent=args.agent)
    except Exception:  # noqa: BLE001 - the log is the only place to report to.
        _logger.exception("Could not save contributions to bead %s", args.bead_id)
        return 1
    return 0


__all__ = [
    "main",
    "save_after_exit",
    "save_missing_before_launch",
    "save_missing_in_background",
]


if __name__ == "__main__":
    raise SystemExit(main())
