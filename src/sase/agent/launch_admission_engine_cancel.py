"""Cancel launch units that have not been dispatched."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from sase.agent.bead_cancel import CanceledBead
from sase.agent.launch_admission_beads import canceled_units
from sase.agent.launch_admission_engine_conditions import AdmissionConditionMixin
from sase.agent.launch_admission_engine_helpers import TERMINAL_PHASES, all_terminal
from sase.agent.launch_admission_runtime import stop_proc_identity
from sase.agent.launch_admission_store import UNITS_DIRNAME, next_journal_seq
from sase.core.agent_launch_wire import LaunchUnitWire

#: How often a waiting coordinator asks whether a bead was canceled. Asking
#: reads the bead store, which takes about 0.2 s.
_CANCELED_BEADS_POLL_SECONDS = 10.0


class AdmissionCancelMixin(AdmissionConditionMixin):
    clock: Callable[[], float]
    bead_stores: Mapping[str, Path]
    _next_seq: int
    _canceled_beads_read_at: float | None

    def _progress(self, *, complete: bool, paused: bool = False) -> object:
        raise NotImplementedError

    def cancel_units_of_canceled_beads(self) -> None:
        """Cancel the units whose bead was canceled, and start nothing.

        For a bundle that no coordinator is working on. The caller holds its
        lock.
        """
        self._next_seq = next_journal_seq(self.admission_dir)
        if self._cancel_units_of_canceled_beads(self._states()):
            self._progress(complete=all_terminal(self.plan, self._states()))

    def _cancel_units_of_canceled_beads(
        self, states: Mapping[str, Mapping[str, Any]]
    ) -> bool:
        """Cancel each unit that has not started and whose bead was canceled.

        A unit that is being dispatched is left alone. Something may already
        run for it, and its runner asks about the bead itself.
        """
        now = self.clock()
        read_at = self._canceled_beads_read_at
        if read_at is not None and 0 <= now - read_at < _CANCELED_BEADS_POLL_SECONDS:
            return False
        self._canceled_beads_read_at = now
        canceled = self._canceled_units(
            unit
            for unit in self.plan.units
            if _phase(states, unit) not in {*TERMINAL_PHASES, "dispatching"}
        )
        for logical_id, bead in canceled.items():
            self._cancel_unit(logical_id, states.get(logical_id) or {}, bead.reason)
        return bool(canceled)

    def _canceled_units(
        self, units: Iterable[LaunchUnitWire]
    ) -> dict[str, CanceledBead]:
        return canceled_units(self.admission_dir, self.plan, units, self.bead_stores)

    def _cancel_open_units(self) -> bool:
        settled = True
        states = self._states()
        for unit in self.plan.units:
            state = states.get(unit.logical_id) or {}
            phase = _phase(states, unit)
            if phase in TERMINAL_PHASES:
                continue
            if phase == "dispatching":
                self._ask_unit_to_stop(unit.logical_id)
                identity = state.get("identity")
                if isinstance(identity, str) and identity:
                    stop_proc_identity(identity)
                # A process can have crossed the spawn boundary before its
                # dispatcher receipt reached the journal. Keep this unit
                # nonterminal so cancellation cannot turn an uncertain launch
                # into permission to retry it.
                settled = False
                continue
            self._cancel_unit(unit.logical_id, state, "cancelled")
        return settled

    def _cancel_unit(
        self, logical_id: str, state: Mapping[str, Any], message: str
    ) -> None:
        """Cancel one unit that has not been dispatched."""
        phase = state.get("phase")
        if phase:
            self._ask_unit_to_stop(logical_id)
        if phase == "checking":
            self._recover_condition(logical_id)
        identity = state.get("identity")
        fingerprint = state.get("fingerprint")
        self._journal(
            logical_id,
            "cancelled",
            identity=identity if isinstance(identity, str) else None,
            fingerprint=fingerprint if isinstance(fingerprint, str) else None,
            message=message,
        )

    def _ask_unit_to_stop(self, logical_id: str) -> None:
        path = self.admission_dir / UNITS_DIRNAME / logical_id / "cancel"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1\n", encoding="utf-8")


def _phase(states: Mapping[str, Mapping[str, Any]], unit: LaunchUnitWire) -> str:
    return str((states.get(unit.logical_id) or {}).get("phase") or "")


__all__ = ["AdmissionCancelMixin"]
