"""Shared routing for accepted tale follow-up agents."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from sase.plan_approval_actions import require_plan_approval_validation


class _TaleFollowupRoutingError(RuntimeError):
    """Tale validation succeeded without enough data to choose a follow-up model."""


class _PlanModelRouteSource(Protocol):
    """Structural shape of a validated plan for tale follow-up model routing.

    Matches ``_ValidatedPlan`` without importing that private type. Declared as
    read-only properties: a frozen dataclass field does not satisfy a Protocol
    member that mypy treats as requiring a mutable attribute.
    """

    @property
    def size(self) -> str | None: ...

    @property
    def model(self) -> str | None: ...


@dataclass(frozen=True)
class TaleFollowupModelRoute:
    """The ``%model`` value for a tale coder follow-up and how it was chosen.

    ``directive`` is the bare value consumed by ``%model`` (for example
    ``claude/opus@xhigh`` or ``@medium``). ``explicit_model`` is true when
    that value came from non-empty ``plan.model`` rather than ``@<plan.size>``.
    """

    directive: str
    explicit_model: bool


def tale_followup_model_route_from_plan(
    plan: _PlanModelRouteSource, *, plan_label: str = "plan"
) -> TaleFollowupModelRoute:
    """Return the follow-up model route for an already-validated tale *plan*.

    Non-empty ``plan.model`` takes precedence over the size-derived
    ``@<plan.size>`` alias. Launch-mode validation is expected to have
    already normalized a missing legacy size to ``medium``.
    """
    if not plan.size:
        raise _TaleFollowupRoutingError(
            f"{plan_label} passed tale validation but did not produce a launch size"
        )

    from sase.bead.work_prompt import phase_model_directive_value

    return TaleFollowupModelRoute(
        directive=phase_model_directive_value(plan.model, size=plan.size),
        explicit_model=bool(plan.model),
    )


def validated_tale_followup_model_route(
    plan_file: str | Path,
) -> TaleFollowupModelRoute:
    """Validate *plan_file* as a tale and return its follow-up model route.

    The approval gate and runtime handoff both consume tales in launch mode so
    legacy sizeless tales normalize to ``medium`` before routing. An explicit
    top-level ``plan.model`` wins over ``@<plan.size>``. The size-to-alias
    mapping stays in :mod:`sase.bead.work_prompt`, where bead and task worker
    launches already source it.
    """
    validation = require_plan_approval_validation(Path(plan_file).expanduser(), "tale")
    plan = validation.plan
    if plan is None:
        raise _TaleFollowupRoutingError(
            f"{plan_file} passed tale validation but did not produce a launch size"
        )
    return tale_followup_model_route_from_plan(plan, plan_label=str(plan_file))


def validated_tale_followup_model_directive(plan_file: str | Path) -> str:
    """Return the ``%model`` value for an approved tale plan.

    Prefers non-empty ``plan.model`` over the size-derived ``@<plan.size>``
    alias. See :func:`validated_tale_followup_model_route`.
    """
    return validated_tale_followup_model_route(plan_file).directive


__all__ = [
    "TaleFollowupModelRoute",
    "tale_followup_model_route_from_plan",
    "validated_tale_followup_model_directive",
    "validated_tale_followup_model_route",
]
