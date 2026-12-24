"""Close the beads that were created below a canceled bead after the cancel.

The readable bead store is never written. The close goes through a leased store,
under the lock that also keeps an epic from being half created, and only after
everything was looked at again in that store.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from sase.agent.bead_cancel import canceled_bead_reason
from sase.agent.bead_stop.inspection import inspect_bead_agents
from sase.agent.bead_stop.report import LateBead

#: How long to wait for an epic that is being created right now.
_LAUNCH_LOCK_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class _LateClose:
    """What came of closing late beads."""

    done: bool
    """Nothing is left to do but to sync the store that people read."""

    closed: tuple[str, ...] = ()
    """What this call closed, including everything below the late beads."""

    reason: str | None = None
    """Why they can still look open."""


def close_late_beads(
    project: str, bead_ids: Sequence[str], late: Sequence[LateBead]
) -> _LateClose:
    """Close *late*, which were found below the canceled *bead_ids*, as canceled.

    Leaves out what is not late any more, or late because of another cancel. Can
    be repeated: a close that an earlier call could not publish is published.
    Raises whatever keeps the store from being leased, read or written.
    """
    from sase.bead._sync_git_write import commit_bead_state
    from sase.bead.background_store import (
        schedule_beads_sidecar_convergence,
        writable_bead_store_for_machine,
    )
    from sase.bead.cli_work_from_plan_store import (
        epic_launch_lock_anchor,
        epic_plan_launch_lock,
    )
    from sase.bead.sync import (
        bead_store_write_lock,
        push_bead_work_launch,
        refresh_bead_store,
        verify_bead_store_published,
    )

    with writable_bead_store_for_machine(
        project, workflow="bead_cancel", holder=f"bead-cancel:{late[0].bead_id}"
    ) as store:
        beads_dir = store.beads_dir
        commit = partial(
            commit_bead_state,
            beads_dir,
            message="chore(beads): close beads created below a canceled bead",
            auto_commit_type="beads",
            op_prefix="bead.close_late_beads",
            mutation_origin="machine",
            operation_context=store.context,
        )
        with epic_plan_launch_lock(
            epic_launch_lock_anchor(store.context.primary_checkout_dir),
            timeout=_LAUNCH_LOCK_SECONDS,
            op="closing beads created below a canceled bead",
            raise_on_timeout=False,
        ) as is_free:
            if not is_free:
                return _LateClose(False, reason="SASE is creating an epic right now")
            # What a call that died here had written is in the way of a refresh.
            with bead_store_write_lock(beads_dir) as already_locked:
                commit(already_locked=already_locked)
            # Without a refresh a reopen could be missed, so this may raise.
            refresh_bead_store(beads_dir)
            with bead_store_write_lock(beads_dir) as already_locked:
                look = inspect_bead_agents(project, bead_ids, beads_dir=beads_dir)
                wanted = {_cancel_of(bead) for bead in late}
                closed = _close(
                    beads_dir,
                    [
                        bead
                        for bead in look.late_beads
                        if bead.waits_for is None and _cancel_of(bead) in wanted
                    ],
                )
                commit(already_locked=already_locked)
        if not verify_bead_store_published(beads_dir).published:
            pushed = push_bead_work_launch(beads_dir)
            if not pushed.pushed and not pushed.skipped_no_remote:
                why = pushed.error or "another sync is running"
                return _LateClose(
                    False, closed, f"its close could not be published: {why}"
                )
        schedule_beads_sidecar_convergence(project)
    left = {bead.bead_id for bead in look.late_beads} - set(closed)
    if left & {bead.bead_id for bead in late}:
        return _LateClose(False, closed, "it could not be closed safely yet")
    return _LateClose(True, closed, "this copy of the bead store has yet to be synced")


def _close(beads_dir: Path, late: Sequence[LateBead]) -> tuple[str, ...]:
    from sase.bead.changes.origin import bead_event_origin
    from sase.bead.model import Resolution
    from sase.bead.store_locator import open_bead_project_for_beads_dir

    closed: list[str] = []
    with open_bead_project_for_beads_dir(beads_dir) as beads, bead_event_origin("host"):
        for bead in late:
            issues = beads.close(
                [bead.bead_id],
                reason=(
                    f"{canceled_bead_reason(bead.canceled_bead_id)} "
                    "before this one was created"
                ),
                resolution=Resolution.CANCELED,
                force=True,
            )
            closed.extend(issue.id for issue in issues)
    return tuple(dict.fromkeys(closed))


def _cancel_of(bead: LateBead) -> tuple[str, str, str]:
    return bead.bead_id, bead.canceled_bead_id, bead.close_event_id


__all__ = ["close_late_beads"]
