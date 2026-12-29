"""Presentation of the latest local restart for the Agents tab.

The status reader owns the merge of current and carried turns, the reasons
and the available actions. Group that one projection for both TUI views.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from sase.reboot.errors import RebootStoreError
from sase.reboot.status import (
    BEFORE_BOOT,
    CALLED_OFF,
    AgentStatus,
    agent_statuses,
    diagnostic,
)

if TYPE_CHECKING:
    from sase.reboot.state import RebootState

GROUPS = ("needs_you", "paused", "starting", "back", "stopped", "unchanged")


def group_of(agent: AgentStatus) -> str:
    """Keep pending, listed and in-flight work together while recovery runs."""
    return agent.status if agent.status in GROUPS else "starting"


@dataclass(frozen=True, slots=True)
class RestartSummary:
    kind: Literal["none", "planned", "returning", "called_off", "error"]
    host: str = ""
    restart_id: str | None = None
    booted_at: float | None = None
    note: str | None = None
    rows: tuple[tuple[str, AgentStatus], ...] = ()
    back: int = 0
    total: int = 0
    starting: int = 0
    paused: int = 0
    needs_you: int = 0
    looking: bool = False
    finished: bool = False
    seen: bool = False

    @property
    def continuable(self) -> int:
        """How many agents one key would continue now."""
        return sum(agent.continues_in_bulk for _, agent in self.rows)

    @property
    def visible(self) -> bool:
        if self.kind == "none":
            return False
        if not self.finished or self.looking or self.paused or self.starting:
            return True
        return not self.seen and (self.kind == "called_off" or self.needs_you > 0)


def _restart_summary(
    state: RebootState | None, agents: dict[str, AgentStatus], *, seen: bool
) -> RestartSummary:
    """Choose the line and group already resolved turns, without doing I/O."""
    if not state or not state.record:
        return RestartSummary("none")
    record = state.record
    phase = record["state"]
    counts = Counter(group_of(agent) for agent in agents.values())
    return RestartSummary(
        kind="planned"
        if phase in BEFORE_BOOT
        else ("called_off" if phase in CALLED_OFF else "returning"),
        host=state.host,
        restart_id=record["restart_id"],
        booted_at=record.get("booted_at"),
        note=diagnostic(record.get("note")),
        rows=tuple(
            sorted(agents.items(), key=lambda row: GROUPS.index(group_of(row[1])))
        ),
        back=counts["back"],
        total=len(agents) - counts["stopped"] - counts["unchanged"],
        starting=counts["starting"],
        paused=counts["paused"],
        needs_you=counts["needs_you"],
        looking=bool(state.unhandled_boot_ids),
        finished=phase in {"settled", "canceled"},
        seen=seen,
    )


def read_restart_summary() -> RestartSummary:
    """Read off the UI thread. A damaged record may contain private data."""
    # Off the TUI startup path: the store brings the gate locks and atomic writes.
    from sase.reboot.store import RebootStore

    store = RebootStore()
    try:
        state = store.read()
        if not state or not state.record:
            return RestartSummary("none")
        return _restart_summary(
            state,
            agent_statuses(state),
            seen=store.has_seen(state.record["restart_id"]),
        )
    except (RebootStoreError, OSError, ValueError, KeyError, TypeError):
        return RestartSummary("error")
