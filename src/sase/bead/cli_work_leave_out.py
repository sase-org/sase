"""Leave a stuck agent out of an epic launch, and everybody who waits for it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.cli_work_cleanup_types import (
    BeadWorkLaunchSelection,
    CleanupTarget,
    NotStarted,
)

if TYPE_CHECKING:
    from sase.agent.names._wipe_attempt import WipeFailure
    from sase.bead.work import EpicWorkPlan


def leave_out(
    selection: BeadWorkLaunchSelection,
    plan: EpicWorkPlan,
    stuck: Mapping[str, str],
) -> tuple[BeadWorkLaunchSelection, tuple[NotStarted, ...]]:
    """Drop the slots in *stuck* from *selection*, with every slot behind them.

    *stuck* maps slot IDs to what is wrong. The dropped slots are gone for good:
    a later scan of the returned selection does not find them again. An agent
    that already runs is kept, even between a stuck one and one that waits.
    """
    agent_of = {
        slot.slot_id: slot.launch_name
        for slot in selection.slots
        if slot.launch_name is not None
    }
    bead_of = {slot.slot_id: slot.expected_bead_id for slot in selection.slots}
    slot_of = {agent: slot_id for slot_id, agent in agent_of.items()}
    causes = _causes(plan, {agent_of[slot_id] for slot_id in stuck})
    left_out: list[NotStarted] = []
    dropped: set[str] = set()
    for agent, behind in causes.items():
        slot_id = slot_of.get(agent)
        if slot_id is None:
            continue
        if slot_id in stuck:
            reason = stuck[slot_id]
        elif agent in selection.launch_names:
            reason = f"waits for {', '.join(behind)}"
        else:
            continue
        dropped.add(slot_id)
        left_out.append(
            NotStarted(agent, bead_of[slot_id], reason, is_cause=slot_id in stuck)
        )
    narrowed = replace(
        selection,
        slots=tuple(slot for slot in selection.slots if slot.slot_id not in dropped),
        targets=tuple(t for t in selection.targets if t.slot_id not in dropped),
        launch_names=selection.launch_names
        - {agent_of[slot_id] for slot_id in dropped},
    )
    return narrowed, tuple(sorted(left_out, key=lambda item: not item.is_cause))


def blocked_slots(selection: BeadWorkLaunchSelection) -> dict[str, str]:
    """Return the slots that the preview found blocked, with all the reasons."""
    reasons: dict[str, list[str]] = {}
    for target in selection.blocked_targets:
        reasons.setdefault(target.slot_id, []).append(target.detail)
    return {
        slot_id: "; ".join(dict.fromkeys(details))
        for slot_id, details in reasons.items()
    }


def stuck_slots(
    selection: BeadWorkLaunchSelection, failures: Iterable[WipeFailure]
) -> dict[str, str] | None:
    """Return the slot behind each failure, or ``None`` if one is not clear."""
    reasons: dict[str, list[str]] = {}
    for failure in failures:
        found = _slots_at(selection.targets, failure.artifacts_dir) or {
            slot.slot_id
            for slot in selection.slots
            if slot.owner_name in _session_names(failure.name)
        }
        if len(found) != 1:
            return None
        [slot_id] = found
        agent = next(
            (slot.owner_name for slot in selection.slots if slot.slot_id == slot_id),
            "",
        )
        reason = failure.reason if failure.name == agent else str(failure)
        reasons.setdefault(slot_id, []).append(reason)
    return {
        slot_id: "; ".join(dict.fromkeys(details))
        for slot_id, details in reasons.items()
    }


def stop_ranks(
    plan: EpicWorkPlan, selection: BeadWorkLaunchSelection
) -> dict[str, int]:
    """Order the slots so that nobody comes before an agent it waits for."""
    wave_of = {
        assignment.agent_name: index
        for index, wave in enumerate(plan.waves)
        for assignment in wave
    }
    return {
        slot.slot_id: wave_of.get(slot.launch_name or "", len(plan.waves))
        for slot in selection.slots
    }


def not_started_message(
    left_out: Sequence[NotStarted], *, resume_command: str, dry_run: bool = False
) -> str:
    """Say which agents were left out, why, and what to do about it."""
    count, causes = len(left_out), sum(item.is_cause for item in left_out)
    agents = "1 agent" if count == 1 else f"{count} agents"
    if dry_run:
        lines = [f"A real launch would not start {agents}."]
    else:
        lines = [f"{agents} {'was' if count == 1 else 'were'} not started."]
    for item in left_out:
        lines.append(f"  {item.agent_name}: " + item.reason.replace("\n", "\n    "))
    if count == 1:
        fix = "Fix this"
    else:
        fix = "Fix the first one" if causes == 1 else f"Fix the first {causes}"
    lines.append(f"{fix}, then run: {resume_command}")
    return "\n".join(lines)


def _causes(plan: EpicWorkPlan, stuck: set[str]) -> dict[str, tuple[str, ...]]:
    """Return the stuck agents behind each agent of *plan*, in launch order.

    An agent waits by name and by bead, and the land agent for every phase.
    """
    agent_of_bead = {
        assignment.bead_id: assignment.agent_name
        for wave in plan.waves
        for assignment in wave
    }
    behind: dict[str, dict[str, None]] = {}

    def add(agent: str, waits_for: Iterable[str]) -> None:
        found = {agent: None} if agent in stuck else {}
        for other in waits_for:
            found.update(behind.get(other, {}))
        if found:
            behind[agent] = found

    for wave in plan.waves:
        for assignment in wave:
            blockers = (agent_of_bead.get(bead) for bead in assignment.blocker_bead_ids)
            add(
                assignment.agent_name,
                (*assignment.waits_on, *(name for name in blockers if name)),
            )
    add(plan.land_agent_name, (*plan.land_waits_on, *agent_of_bead.values()))
    return {agent: tuple(found) for agent, found in behind.items()}


def _slots_at(targets: Iterable[CleanupTarget], artifacts_dir: str) -> set[str]:
    if not artifacts_dir:
        return set()
    wanted = Path(artifacts_dir).expanduser().resolve(strict=False)
    return {
        target.slot_id
        for target in targets
        if target.artifacts_dir
        and Path(target.artifacts_dir).expanduser().resolve(strict=False) == wanted
    }


def _session_names(name: str) -> set[str]:
    from sase.plan_chain import agent_session_base

    session = agent_session_base(name)
    return {name} if session is None else {name, session}


__all__ = [
    "blocked_slots",
    "leave_out",
    "not_started_message",
    "stop_ranks",
    "stuck_slots",
]
