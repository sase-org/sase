"""Find out what a plan file belongs to: its project, planner and bead.

``sase plan approve``, a typed ``#coder:<plan>`` and ``sase bob claim`` all start
from a plan and need the same facts. A committed plan no longer has the
``project:`` field, so :func:`resolve_plan_target` also asks its bead ID.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from sase.bead.model import Issue

PlanBeadState = Literal["open", "closed", "missing", "unreadable"]


@dataclass(frozen=True, slots=True)
class _PlanBead:
    """The bead that a plan names, as the project's store has it now."""

    id: str
    state: PlanBeadState
    """``missing``: the store has no such bead. ``unreadable``: nobody can tell."""
    issue: Issue | None = None


@dataclass(frozen=True, slots=True)
class PlanTarget:
    """What an agent that implements a plan has to work on."""

    path: Path
    tier: str | None
    project: str | None
    """The key of an enabled project, or ``None`` if the plan does not tell."""
    planner: str | None
    bead: _PlanBead | None
    awaiting_approval: str | None = None
    """What to pass to ``sase plan approve`` while the plan waits for an answer."""


def resolve_plan_target(plan: Path) -> PlanTarget:
    """Return what the plan file *plan* belongs to. It reads, and never writes."""
    from sase.main.plan_pending_diagnosis import classify_plan_gate_history
    from sase.sdd.plan_tiers import read_plan_tier

    history = classify_plan_gate_history(plan)
    planner = plan_planner(plan, history.action_data)
    bead_id = _plan_bead_id(plan)
    project = _plan_project(plan, bead_id, planner)
    return PlanTarget(
        path=plan,
        tier=read_plan_tier(plan),
        project=project,
        planner=planner,
        bead=None if project is None else read_plan_bead(plan, project),
        awaiting_approval=(
            _pending_proposal(plan) if history.kind == "orphaned" else None
        ),
    )


def plan_planner(
    plan: Path, gate_action_data: Mapping[str, object] | None
) -> str | None:
    """Return the agent that wrote *plan*, by its approval gate or by the plan."""
    for key in ("agent_name", "agent_cl_name"):
        value = (gate_action_data or {}).get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    try:
        from sase.bead.attribution import plan_proposed_by

        return plan_proposed_by(plan)
    except Exception:  # noqa: BLE001 - a broken plan just names no planner.
        return None


def read_plan_bead(plan: Path, project: str) -> _PlanBead | None:
    """Return the bead that *plan* names, or ``None`` if it names none."""
    bead_id = _plan_bead_id(plan)
    if bead_id is None:
        return None
    from sase.bead.model import Status
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core import bead_read_facade

    try:
        beads_dir = canonical_beads_dir_for_project(project)
        if beads_dir is None:
            return _PlanBead(bead_id, "unreadable")
        issue = bead_read_facade.show(beads_dir, bead_id)
    except KeyError:
        return _PlanBead(bead_id, "missing")
    except Exception:  # noqa: BLE001 - the runner's claim reads a fresh store.
        return _PlanBead(bead_id, "unreadable")
    return _PlanBead(
        bead_id, "closed" if issue.status is Status.CLOSED else "open", issue
    )


def canonical_project(project: str) -> str | None:
    """Return the key that a project's key, name or alias stands for."""
    from sase.core.paths import is_valid_sase_project_name
    from sase.project_aliases import resolve_project_alias_ref

    value = project.strip()
    try:
        value = resolve_project_alias_ref(value)
    except Exception:  # noqa: BLE001 - an unreadable alias map has no aliases.
        pass
    return value if value and is_valid_sase_project_name(value) else None


def enabled_project(ref: str) -> str | None:
    """Return the key of the one enabled project that *ref* names, if any."""
    canonical = canonical_project(ref)
    if canonical is None:
        return None
    try:
        from sase.bead.cross_project import origin_for_project_ref

        origin = origin_for_project_ref(canonical)
    except Exception:  # noqa: BLE001 - an ambiguous or unreadable ref names none.
        return None
    return None if origin is None else origin.project_key


def project_of_agent(agent: str) -> str | None:
    """Return the project that the known agent *agent* ran in."""
    try:
        from sase.agent.names import find_named_agent
        from sase.core.agent_artifact_paths import parse_agent_artifact_path

        named = find_named_agent(agent)
        artifacts_dir = getattr(named, "artifacts_dir", None)
        info = parse_agent_artifact_path(artifacts_dir) if artifacts_dir else None
    except Exception:  # noqa: BLE001 - an unknown agent has no project.
        return None
    return None if info is None else info.project_name


def _pending_proposal(plan: Path) -> str | None:
    """Return the name of the proposal that still waits for *plan*'s approval."""
    from sase.main.plan_pending import PendingPlanMatch, resolve_pending_plan_selector

    found = resolve_pending_plan_selector(str(plan))
    return found.plan.name if isinstance(found, PendingPlanMatch) else None


def _plan_project(plan: Path, bead_id: str | None, planner: str | None) -> str | None:
    from sase.sdd.plan_project import read_plan_project_file

    named = read_plan_project_file(plan)
    return (
        (enabled_project(named) if named else None)
        or (_project_of_bead_id(bead_id) if bead_id else None)
        or (project_of_agent(planner) if planner else None)
    )


def _project_of_bead_id(bead_id: str) -> str | None:
    """Return the one enabled project whose store a bead ID's prefix names."""
    from sase.bead.cross_project import (
        enabled_project_store_snapshots,
        route_full_id_with_snapshots,
    )

    try:
        route = route_full_id_with_snapshots(bead_id, enabled_project_store_snapshots())
    except Exception:  # noqa: BLE001 - an unreadable registry routes nothing.
        return None
    return None if route is None or route.store is None else route.store.project_key


def _plan_bead_id(plan: Path) -> str | None:
    from sase.sdd.frontmatter import parse_frontmatter

    try:
        content = plan.expanduser().read_text(encoding="utf-8")
        frontmatter, _body, _had_frontmatter = parse_frontmatter(content)
    except Exception:  # noqa: BLE001 - a broken plan just names no bead.
        return None
    bead = frontmatter.get("bead")
    return bead.strip() or None if isinstance(bead, str) else None


__all__ = [
    "PlanTarget",
    "canonical_project",
    "enabled_project",
    "plan_planner",
    "project_of_agent",
    "read_plan_bead",
    "resolve_plan_target",
]
