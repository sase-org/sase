"""The agents a task's ``sase`` block starts, and how to show them."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field

#: Bump when the same swarm would get a different fingerprint.
_FINGERPRINT_VERSION = 2

#: The short name of the owner that SASE adds when several agents finish last.
LAND_AGENT_NAME = "land"


@dataclass(frozen=True, slots=True)
class PlannedSwarmAgent:
    """One agent of a task swarm."""

    name: str
    """The name without the bead ID, such as ``impl.opus``."""
    full_name: str
    step: int
    model: str | None
    """The model as written, with its effort. ``None`` uses the task's default."""
    waits_for: tuple[str, ...] = ()
    """The full names of the swarm's agents it waits for."""
    external_waits: tuple[str, ...] = ()
    """Other agents it waits for. They never make it the owner."""
    saves_diff: bool = False
    drafts_plan: bool = False
    """Whether it writes a plan for the owner to compare, and proposes none."""
    prompt: str = field(default="", repr=False)
    """Its own text, after the macro calls that SASE adds to save or plan."""
    effort_only: bool = False
    """A standalone effort still needs the task's model."""


@dataclass(frozen=True, slots=True)
class TaskSwarmRefusal:
    """Why a block cannot start as a swarm."""

    code: str
    message: str
    """Fixed text that says what to write instead. It never quotes the task."""
    detail: str = field(default="", repr=False)
    """The underlying error. It may quote the task, so it stays on this machine."""


@dataclass(frozen=True, slots=True)
class TaskSwarmPlan:
    """Every agent of one task swarm, or the reason that it is refused."""

    bead_id: str
    agents: tuple[PlannedSwarmAgent, ...] = ()
    owner: str | None = None
    """The full name of the agent that returns the task."""
    owner_added: bool = False
    """Whether SASE added the owner, because several agents finish last."""
    plans: bool = False
    """Whether the owner proposes a plan before anyone does the work."""
    output_stores: tuple[str, ...] = ()
    fingerprint: str = ""
    refusal: TaskSwarmRefusal | None = None


def swarm_fingerprint(plan: TaskSwarmPlan, *, project_key: str) -> str:
    """Return a hash that changes when *plan* starts different agents.

    Names count without the bead ID, so that sase-bob can save the hash on the
    bead it is about to create.
    """
    prefix = f"{plan.bead_id}."
    payload = {
        "version": _FINGERPRINT_VERSION,
        "project": project_key,
        "owner": (plan.owner or "").removeprefix(prefix),
        "output_stores": sorted(plan.output_stores),
        "agents": [
            {
                "name": agent.name,
                "model": agent.model,
                **({"effort_only": True} if agent.effort_only else {}),
                "waits": sorted(
                    {
                        *(name.removeprefix(prefix) for name in agent.waits_for),
                        *agent.external_waits,
                    }
                ),
            }
            for agent in plan.agents
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def task_swarm_lines(plan: TaskSwarmPlan) -> list[str]:
    """Return the table that shows *plan*'s steps, agents and owner."""
    if plan.refusal is not None:
        return [f"sase block · ✗ refused · {plan.refusal.message}"]
    short = {agent.full_name: agent.name for agent in plan.agents}
    labels = {
        agent.full_name: f"{agent.name} ◆"
        if plan.owner_added and agent.full_name == plan.owner
        else agent.name
        for agent in plan.agents
    }
    width = max(len(label) for label in labels.values())
    model_width = max(len(_shown_model(agent)) for agent in plan.agents)
    lines = [f"sase block · swarm · {len(plan.agents)} agents · ✓ allowed"]
    digits = len(str(plan.agents[-1].step))
    step = 0
    for agent in plan.agents:
        number = str(agent.step) if agent.step != step else ""
        step = agent.step
        cells = [f"  {number:>{digits}}", f"{labels[agent.full_name]:<{width}}"]
        if model_width:
            cells.append(f"{_shown_model(agent):<{model_width}}")
        cells.append(_role(plan, agent, short))
        lines.append("  ".join(cells).rstrip())
    if plan.owner_added:
        loose = len(plan.agents[-1].waits_for)
        lines.append(f"◆ added by SASE, because {loose} agents finish last")
    return lines


def _shown_model(agent: PlannedSwarmAgent) -> str:
    """Return the model, unless the agent is already named after it."""
    model = agent.model or ""
    return "" if model.removeprefix("@") == agent.name.rsplit(".", 1)[-1] else model


def _role(plan: TaskSwarmPlan, agent: PlannedSwarmAgent, short: dict[str, str]) -> str:
    waits = [*(short[name] for name in agent.waits_for), *agent.external_waits]
    parts = [f"waits for {_joined(waits)}"] if waits else []
    if agent.drafts_plan:
        parts.append("drafts a plan")
    elif agent.saves_diff:
        parts.append("saves a diff")
    if agent.full_name == plan.owner:
        if plan.plans:
            parts.append("proposes a plan")
        elif any(other.saves_diff for other in plan.agents):
            parts.append("commits")
        parts.append("returns the task")
    return ", ".join(parts)


def _joined(names: Sequence[str]) -> str:
    if len(names) < 3:
        return " and ".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


__all__ = [
    "LAND_AGENT_NAME",
    "PlannedSwarmAgent",
    "TaskSwarmPlan",
    "TaskSwarmRefusal",
    "swarm_fingerprint",
    "task_swarm_lines",
]
