"""Count the agents a prompt will start, for the surfaces that show it.

The composer border, submit chooser, launch toast, and Prompt Inputs panel all
word the same :class:`LaunchCount`. Counting reads project and macro catalogs,
so :func:`count_launch` belongs in a worker thread; the UI thread only asks
:func:`may_start_several` and :func:`cached_launch_count`.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.ace.patch import Patch
    from sase.agent.launch_slots import LaunchSlotPlan

_CACHE_LIMIT = 32
# Long enough to reach Enter after a pause, short enough to notice an edited
# macro or a renamed project.
_CACHE_SECONDS = 30.0
_MAX_NAMES = 4

type _CacheKey = tuple[str, tuple[str, ...]]

_cache: OrderedDict[_CacheKey, tuple[float, LaunchCount]] = OrderedDict()
_cache_lock = threading.Lock()


@dataclass(frozen=True, slots=True)
class LaunchCount:
    """What one prompt will start, or why that cannot be counted.

    With neither a plan nor an error the count is unknown, as for a prompt
    another machine will plan with its own projects.
    """

    plan: LaunchSlotPlan | None = None
    error: str | None = None
    patches: int = 1
    """How many marked Patches the prompt launches for. Each runs the plan."""

    @property
    def agents(self) -> int:
        return self.plan.agent_count * self.patches if self.plan is not None else 0

    @property
    def procs(self) -> int:
        return self.plan.proc_count * self.patches if self.plan is not None else 0

    @property
    def exact(self) -> bool:
        return self.plan is None or self.plan.exact

    @property
    def is_several(self) -> bool:
        """Whether to say more than "launch agent"."""
        return self.plan is not None and (
            self.agents + self.procs > 1 or self.procs > 0 or not self.exact
        )

    def total_label(self) -> str:
        """Return the total, such as ``4 agents`` or ``at least 2 agents``."""
        parts = []
        if self.agents or not self.procs:
            parts.append(_counted(self.agents, "agent"))
        if self.procs:
            parts.append(_counted(self.procs, "proc"))
        return f"{'' if self.exact else 'at least '}{' and '.join(parts)}"

    def axes_label(self) -> str:
        """Return what multiplies, such as ``2 projects × 2 models``."""
        if self.plan is None:
            return ""
        if self.patches > 1:
            factors = [f"{self.patches} Patches"]
            each = len(self.plan.slots)
        else:
            factors, each = _axis_factors(self.plan)
        if factors and each > 1:
            factors.append(_counted(each, "agent"))
        return " × ".join(factors)

    def workspaces(self) -> list[tuple[str, str | None]]:
        """Return each workspace as ``(label, accent)``, in launch order."""
        if self.plan is None or self.patches > 1:
            return []
        accents = {
            slot.workspace_label: slot.project.accent if slot.project else None
            for slot in self.plan.slots
        }
        names = [(label, accents.get(label)) for label in self.plan.workspaces]
        if len(names) <= _MAX_NAMES:
            return names
        hidden = len(names) - _MAX_NAMES
        return [*names[:_MAX_NAMES], (f"and {hidden} more", None)]


def may_start_several(prompt: str) -> bool:
    """Cheaply rule out prompts that can only start one agent in home."""
    return any(marker in prompt for marker in ("%", "#", "+", "---"))


def cached_launch_count(
    prompt: str, patches: Sequence[Patch] = ()
) -> LaunchCount | None:
    """Return a recent count of exactly this launch, without planning."""
    key = _cache_key(prompt, patches)
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None or time.monotonic() - entry[0] > _CACHE_SECONDS:
            return None
        return entry[1]


def count_launch(prompt: str, patches: Sequence[Patch] = ()) -> LaunchCount:
    """Plan *prompt* and return what it will start. Call from a worker."""
    count = _count(prompt, patches)
    key = _cache_key(prompt, patches)
    with _cache_lock:
        _cache[key] = (time.monotonic(), count)
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_LIMIT:
            _cache.popitem(last=False)
    return count


def _count(prompt: str, patches: Sequence[Patch]) -> LaunchCount:
    from sase.agent.launch_slots import plan_launch_slots

    launches = max(1, len(patches))
    try:
        if patches:
            from sase.ace.tui.actions.agent_workflow._launch_bulk import (
                bulk_patch_prompt,
            )

            prompt = bulk_patch_prompt(prompt, patches[0].name, patches[0].file_path)
        return LaunchCount(plan_launch_slots(prompt), patches=launches)
    except Exception as exc:  # noqa: BLE001 - shown where the count would be.
        if _is_dispatched(prompt):
            return LaunchCount(patches=launches)
        message = " ".join(str(exc).split()) or type(exc).__name__
        return LaunchCount(error=message, patches=launches)


def _is_dispatched(prompt: str) -> bool:
    """Return whether another machine plans *prompt* with its own projects."""
    from sase.macro._directive_scan import scan_dispatch_directive
    from sase.macro._exceptions import DirectiveError

    try:
        return scan_dispatch_directive(prompt) is not None
    except DirectiveError:
        return False


def _cache_key(prompt: str, patches: Sequence[Patch]) -> _CacheKey:
    return prompt, tuple(patch.name for patch in patches)


def _axis_factors(plan: LaunchSlotPlan) -> tuple[list[str], int]:
    """Return the axes that multiply evenly, and the slots in each cell.

    An axis is named only when it explains the count: every project runs every
    model the same number of times. Otherwise only the project count is shown.
    """
    projects, models = len(plan.workspaces), len(plan.models)
    cells = Counter((slot.workspace_label, slot.model) for slot in plan.slots)
    per_project = Counter(slot.workspace_label for slot in plan.slots)
    labels = [_counted(projects, "project")] if projects > 1 else []
    if models > 1 and len(cells) == projects * models and _even(cells):
        labels.append(_counted(models, "model"))
        return labels, next(iter(cells.values()))
    if labels and len(per_project) == projects and _even(per_project):
        return labels, next(iter(per_project.values()))
    return labels, 1


def _even(counts: Counter) -> bool:
    return len(set(counts.values())) == 1


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


__all__ = [
    "LaunchCount",
    "cached_launch_count",
    "count_launch",
    "may_start_several",
]
