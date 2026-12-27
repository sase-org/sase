"""Which agents a restart still owes something, so that nobody takes their place.

A dead agent keeps its workspace, its bead and its slot in an epic. Everything
that frees or replaces those asks here first. That is safe before the search for
cut-off agents is done, because until then an agent of an ended boot is unknown
and its claims stay. The answers come from the saved restart state and the core.

Asking is all the protection there is. No claim is pinned or marked for it, so a
hold that a person put on a workspace is never mixed up with it, and nothing has
to be taken back once the agent is back or stays down.
"""

from __future__ import annotations

from functools import cached_property
from pathlib import Path
from typing import Any, Literal, cast

from sase.core import process_identity
from sase.core.machine_restart_facade import restart_claim_owners
from sase.reboot.errors import RebootStoreError
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore

#: ``restart``: the agent comes back by itself, or nobody has looked at it yet.
#: ``user``: it can come back, but only if the user says so. ``nobody``: nothing
#: brings it back, so the ordinary cleanup rules apply.
type ClaimOwner = Literal["restart", "user", "nobody"]


class RestartClaims:
    """One look at the restart state, for as long as one pass of a caller takes.

    The state is read once, at the first question, without a lock and without
    waiting. If it cannot be read, no agent of an earlier boot is given up.
    """

    def __init__(self, store: RebootStore | None = None) -> None:
        self._store = store

    @property
    def is_readable(self) -> bool:
        """Whether the answers come from the saved state and not from caution."""
        return not isinstance(self._state, RebootStoreError)

    # --- One turn -----------------------------------------------------------

    def owner(self, turn: str | Path, process: str = "") -> ClaimOwner | None:
        """Return who decides about the claims of a turn whose process is gone.

        *turn* is the directory of the turn, or of the one that its runner was
        launched for. *process* is the identity token of the dead process, if it
        is known. ``None`` means that this machine keeps no account of its
        restarts.
        """
        if not self._boot_id:
            return None
        boot_id = process_identity.identity_boot_id(process)
        state = self._state
        if state is None:
            return None
        if isinstance(state, RebootStoreError):
            return "nobody" if boot_id == self._boot_id else "restart"
        facts: dict[str, Any] = {"boot_id": boot_id}
        known = self._turn(turn)
        if known is not None:
            facts["agent"] = state.agent_row(known.turn_dir) or None
            facts["same_process"] = bool(process) and process == known.process_identity
        (owner,) = restart_claim_owners(
            [facts],
            current_boot_id=self._boot_id,
            unhandled_boot_ids=self._unhandled_boot_ids,
        )
        return cast(ClaimOwner, owner)

    def keeps(self, turn: str | Path, process: str = "") -> bool:
        """Return whether a cleanup has to leave the claims of a turn alone."""
        return self.owner(turn, process) in ("restart", "user")

    # --- One epic -----------------------------------------------------------

    def history(self) -> dict[str, Any]:
        """Return what the re-arm of an epic has to know about the restarts."""
        from sase.config import get_reboot_recover_agents

        history: dict[str, Any] = {
            "recovers": get_reboot_recover_agents(),
            "scan_complete": not self._unhandled_boot_ids,
        }
        state = self._state
        if isinstance(state, RebootStoreError):
            history["scan_complete"] = False
        elif state is not None:
            history["records"] = list(state.all_records())
            history["handled_boot_ids"] = [
                boot.boot_id for boot in state.boots if boot.handled_at is not None
            ]
        return history

    def key(self, turn: str | Path) -> str | None:
        """Return the key of a turn in the restart records, if one names it."""
        known = self._turn(turn)
        return None if known is None else known.turn_dir

    def epic_keys(self, project: str, epic_id: str) -> list[str]:
        """Return the keys of all agents of an epic that a restart knows."""
        state = self._state
        if state is None or isinstance(state, RebootStoreError):
            return []
        return [
            key
            for key, turn in state.turns.items()
            if turn.epic_id == epic_id
            and Path(turn.project_file).parent.name == project
        ]

    # --- The saved state ----------------------------------------------------

    @cached_property
    def _boot_id(self) -> str:
        return process_identity.current_boot_id()

    @cached_property
    def _state(self) -> RebootState | RebootStoreError | None:
        try:
            return (self._store or RebootStore()).read()
        except RebootStoreError as error:
            return error

    @cached_property
    def _unhandled_boot_ids(self) -> tuple[str, ...]:
        """The ended boots whose agents are not all accounted for.

        The boot that ended last is one of them even before the service host
        has noted the one that is running.
        """
        state = self._state
        if state is None or isinstance(state, RebootStoreError):
            return ()
        return tuple(
            boot.boot_id
            for boot in state.boots
            if boot.handled_at is None and boot.boot_id != self._boot_id
        )

    @cached_property
    def _turns_by_directory(self) -> dict[str, Turn]:
        state = self._state
        if state is None or isinstance(state, RebootStoreError):
            return {}
        turns = {turn.artifacts_dir: turn for turn in state.turns.values()}
        return turns | state.turns

    def _turn(self, directory: str | Path) -> Turn | None:
        turns = self._turns_by_directory
        return turns.get(str(Path(directory).resolve())) if turns else None


def may_come_back(turn: str | Path, process: str) -> bool:
    """Return whether a restart can still bring a dead agent back, as of now.

    *process* is the identity token of the process that the agent had. An agent
    that ended or was stopped by someone does not come back.
    """
    from sase.agent.cut_off import turn_is_over

    return RestartClaims().keeps(turn, process) and not turn_is_over(turn)


__all__ = ["ClaimOwner", "RestartClaims", "may_come_back"]
