"""What SASE can say about the agents behind a canceled bead.

Inspecting and stopping return the same :class:`BeadAgentsReport`, so a caller
can compare one pass with the next. The report is a view, never a stop order:
the canceled bead is the only one.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

type AgentState = Literal[
    "launch",
    "starting",
    "waiting",
    "queued",
    "working",
    "finishing",
    "gate",
    "monitor",
    "epic_launch",
    "cleanup",
    "ended",
]
"""Where the work stands.

``launch`` is a queued launch with no runner yet, and ``queued`` is a runner
waiting for a slot. ``epic_launch`` is SASE creating an epic, which must not be
interrupted. ``cleanup`` is a turn that ended but still has a process, a
workspace claim or a settlement to finish.
"""

type AgentOutcome = Literal["running", "stopped", "finishing", "left_alone", "ended"]
"""What the cancel means for it.

- ``running``: it has to stop and is not proven stopped.
- ``stopped``: it is proven stopped, because of this cancel.
- ``finishing``: the cancel covers it, but its commit or accepted decision is
  left to finish.
- ``left_alone``: exempt for good; ``reason`` says why.
- ``ended``: it was over before anything had to stop it.
"""


@dataclass(frozen=True, slots=True)
class LandedCommit:
    """One commit that the host confirmed."""

    repo: str
    sha: str
    subject: str = field(default="", compare=False)
    """The first line of its message, where the host recorded one."""


@dataclass(frozen=True, slots=True)
class SavedRepo:
    """The snapshot that holds one repository's unfinished work."""

    repo: str
    ref: str
    """The snapshot's manifest file, which says how to restore it."""


@dataclass(frozen=True, slots=True)
class BeadAgent:
    """One turn, or one queued launch, that a canceled bead covers."""

    key: str
    """Stable identity: a turn's artifacts directory, or ``launch:`` with the
    request and unit of a queued launch. Names are reused."""

    name: str
    project: str
    state: AgentState
    outcome: AgentOutcome
    launch_bead_id: str | None = None
    canceled_bead_id: str | None = None
    close_event_id: str | None = None
    reason: str | None = None
    survivor_pids: tuple[int, ...] = ()
    saved: tuple[SavedRepo, ...] = ()
    save_errors: tuple[str, ...] = ()
    retained_workspace: int | None = None
    """The workspace kept on purpose, which does not count as remaining work."""

    commits: tuple[LandedCommit, ...] = ()

    @property
    def remaining(self) -> bool:
        """Return whether a later look could still find this one changed."""
        return self.outcome in {"running", "finishing"} or self.state == "cleanup"


@dataclass(frozen=True, slots=True)
class ElsewhereAgent:
    """An agent of a canceled bead that belongs to another machine.

    Nothing here can prove how it stands or signal it. That machine stops it.
    """

    name: str
    owner: str
    bead_id: str


@dataclass(frozen=True, slots=True)
class LateBead:
    """An open bead that was created below a bead after a person canceled it.

    An epic launch that nobody may interrupt leaves one behind. Only the topmost
    bead is listed. Closing it closes everything open below it too.
    """

    bead_id: str
    canceled_bead_id: str
    close_event_id: str
    waits_for: str | None = None
    """Why it cannot be closed yet."""


@dataclass(frozen=True, slots=True)
class BeadAgentsReport:
    """Every agent behind the canceled beads, and what is left to do."""

    project: str
    bead_ids: tuple[str, ...]
    disabled: bool = False
    """``bead.cancel.stops_agents`` is off, so nothing was looked at."""

    agents: tuple[BeadAgent, ...] = ()
    elsewhere: tuple[ElsewhereAgent, ...] = ()
    late_beads: tuple[LateBead, ...] = ()
    """What still has to be closed because it came after the cancel."""

    gaps: tuple[str, ...] = ()
    """Why this look may have missed something. Empty when it was complete."""

    newly_stopped: tuple[str, ...] = ()
    """The keys of the agents that were stopped while this call ran."""

    closed_beads: tuple[str, ...] = ()
    """The late beads that this call closed."""

    cut_short: str | None = None
    """Why this call left something undone that it could have tried. Without it,
    whatever remains has to happen by itself or needs a later call."""

    @property
    def remaining(self) -> bool:
        """Return ``False`` only when a complete look proved nothing is left.

        A disabled report looked at nothing, so it is never an all-clear; check
        :attr:`disabled` first. Agents on other machines are only listed.
        """
        return (
            self.disabled
            or bool(self.gaps)
            or bool(self.late_beads)
            or any(agent.remaining for agent in self.agents)
        )

    @property
    def still_running(self) -> tuple[BeadAgent, ...]:
        return self._with("running")

    @property
    def stopped(self) -> tuple[BeadAgent, ...]:
        return self._with("stopped")

    @property
    def left_to_finish(self) -> tuple[BeadAgent, ...]:
        return self._with("finishing")

    @property
    def left_alone(self) -> tuple[BeadAgent, ...]:
        return self._with("left_alone")

    @property
    def commits(self) -> tuple[LandedCommit, ...]:
        """Return each landed commit once, however many turns recorded it."""
        return unique_commits(
            commit for agent in self.agents for commit in agent.commits
        )

    def _with(self, outcome: AgentOutcome) -> tuple[BeadAgent, ...]:
        return tuple(agent for agent in self.agents if agent.outcome == outcome)


def unique_commits(commits: Iterable[LandedCommit]) -> tuple[LandedCommit, ...]:
    """Return *commits* without repeats, in order."""
    return tuple(dict.fromkeys(commits))


__all__ = [
    "AgentOutcome",
    "AgentState",
    "BeadAgent",
    "BeadAgentsReport",
    "ElsewhereAgent",
    "LandedCommit",
    "LateBead",
    "SavedRepo",
    "unique_commits",
]
