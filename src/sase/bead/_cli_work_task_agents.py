"""Find out who works on a task, for a launch that takes nobody's name.

A coder of an approved tale gets a name of its own, so it replaces no agent and
cleans nothing up. It only has to know whether somebody already works on the
task. :class:`TaskAgentLookup` reads the agents' own records for that, so it also
works while the name registry is stale, and it never writes.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from sase.bead._cli_work_cleanup_targets_record import record_is_live
from sase.bead._cli_work_cleanup_targets_task import (
    blocked_target,
    other_running_targets,
    running_only,
)
from sase.bead._cli_work_cleanup_targets_views import (
    AgentOwnerView,
    load_agent_owner_view,
    refresh_agent_owner_view,
)
from sase.bead._cli_work_task_ownership import (
    agent_records,
    agent_task_ownership,
    member_name,
    task_records,
    worker_records,
)
from sase.bead.cli_work_cleanup_holds import held_cleanup_target
from sase.bead.cli_work_cleanup_types import BeadWorkSlot, CleanupTarget, TaskLaunch
from sase.bead.takeover import session_of


@dataclass(frozen=True)
class TaskAgents:
    """The agents of one task, each once and under the name that people use."""

    running: tuple[CleanupTarget, ...] = ()
    """Those that run, wait, are queued, or are held and come back."""
    blocked: tuple[CleanupTarget, ...] = ()
    """Those that might work on the task, which nothing proves or rules out."""
    ended: tuple[str, ...] = ()
    """Those that were launched for the task and are gone, newest first."""


@dataclass
class TaskAgentLookup:
    """Answers who works on one task, and answers faster when asked again."""

    task: TaskLaunch
    _view: AgentOwnerView | None = None

    def find(self, slots: Sequence[BeadWorkSlot]) -> TaskAgents:
        """Return the agents launched for the task, or that own one of *slots*.

        An agent is found by the bead that it was launched for, whatever it is
        called and whoever the bead is assigned to.
        """
        view = (
            load_agent_owner_view()
            if self._view is None
            else refresh_agent_owner_view(self._view)
        )
        self._view = view
        found = [
            *other_running_targets(
                task=self.task, slots=(), handled_clan=None, view=view
            )
        ]
        for slot in slots:
            held = held_cleanup_target(
                slot, owner_name=slot.owner_name, identity=view.identity
            )
            found.extend(
                (held,) if held else _slot_owner(slot, task=self.task, view=view)
            )
        running = _by_name(target for target in found if not target.blocked)
        return TaskAgents(
            running=running,
            blocked=_by_name(target for target in found if target.blocked),
            ended=_ended_agents(view, self.task, {target.name for target in running}),
        )


def _slot_owner(
    slot: BeadWorkSlot, *, task: TaskLaunch, view: AgentOwnerView
) -> tuple[CleanupTarget, ...]:
    """Return the owner of *slot* unless it is gone."""
    found: list[CleanupTarget] = []
    for record in worker_records(view, slot.owner_name):
        ownership = agent_task_ownership(
            view, agent_records(view, record), task.task_id
        )
        if ownership == "owned":
            found.extend(
                running_only(slot.owner_name, (record,), "session", task, view)
            )
        elif record_is_live(record):
            reason = (
                "was launched for another bead"
                if ownership == "foreign"
                else "does not say which bead it was launched for"
            )
            found.append(
                blocked_target(
                    slot,
                    f"agent '{slot.owner_name}' is running and may work on bead "
                    f"{task.task_id}, but it {reason}",
                )
            )
    return tuple(found)


def _ended_agents(
    view: AgentOwnerView, task: TaskLaunch, running: set[str]
) -> tuple[str, ...]:
    records = sorted(
        task_records(view, task.task_id),
        key=lambda record: record.timestamp,
        reverse=True,
    )
    names = (member_name(record) for record in records)
    return tuple(dict.fromkeys(name for name in names if name and name not in running))


def _by_name(targets: Iterable[CleanupTarget]) -> tuple[CleanupTarget, ...]:
    """Name each agent once: a turn such as ``1px--mon-0`` belongs to ``1px``."""
    distinct: dict[str, CleanupTarget] = {}
    for target in targets:
        name = session_of(target.name) or target.name
        distinct.setdefault(name, replace(target, name=name))
    return tuple(distinct.values())


__all__ = ["TaskAgentLookup", "TaskAgents"]
