"""Decide where the agent that implements a plan starts.

It joins the session of the agent that wrote the plan, if that session can still
take a member, and starts on its own otherwise.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from sase.agent.agent_session_attach import AgentSessionAttachLaunchPlan

PlacementMode = Literal["session", "standalone"]

#: How many members a session may have before :func:`place_coder` stops looking
#: for a free number.
_MAX_MEMBERS = 200


@dataclass(frozen=True)
class CoderPlacement:
    mode: PlacementMode
    parent: str | None = None
    member_name: str | None = None
    agent_session: str | None = None
    reason: str | None = None
    planner_artifacts_dir: str | None = None
    suffix: str = "code"
    planner_is_running: bool = False


def place_coder(
    planner: str | None,
    project: str,
    *,
    planner_artifacts_dir: str | None = None,
    exact_name: bool = False,
) -> CoderPlacement:
    """Return where a coder for a plan of *planner* starts in *project*.

    The first coder of a session is its ``code`` member. A later one gets the
    suffix ``@``, which the launch turns into a number. With *exact_name* it gets
    that number here. Two launches that saw the same session then want the same
    name, and names are claimed one at a time, so only one of them starts.
    """

    def standalone(reason: str, artifacts_dir: str | None = None) -> CoderPlacement:
        return CoderPlacement(
            mode="standalone",
            parent=planner or None,
            reason=reason,
            planner_artifacts_dir=planner_artifacts_dir or artifacts_dir,
        )

    if not planner:
        return standalone("this plan records no planner")
    try:
        from sase.agent.agent_session_attach import AgentSessionAttachError
    except Exception:  # noqa: BLE001 - a coder can always start on its own.
        return standalone("agent session lookup is unavailable")
    try:
        suffix, attach = (_exact_member if exact_name else _member)(planner, project)
    except AgentSessionAttachError as exc:
        return standalone(
            _strip_attach_prefix(str(exc)), getattr(exc, "artifacts_dir", None)
        )
    except Exception as exc:  # noqa: BLE001 - a coder can always start on its own.
        return standalone(str(exc) or "agent session lookup failed")
    return CoderPlacement(
        mode="session",
        parent=planner,
        member_name=attach.agent_name,
        agent_session=attach.parent_base,
        planner_artifacts_dir=planner_artifacts_dir or attach.parent_artifacts_dir,
        suffix=suffix,
        planner_is_running=attach.parent_is_running,
    )


def _member(planner: str, project: str) -> tuple[str, AgentSessionAttachLaunchPlan]:
    from sase.agent.agent_session_attach import AgentSessionAttachError

    try:
        return "code", _attach(planner, "code", project)
    except AgentSessionAttachError as exc:
        if exc.reason != "name_taken":
            raise
        return "@", _attach(planner, "@", project)


def _exact_member(
    planner: str, project: str
) -> tuple[str, AgentSessionAttachLaunchPlan]:
    from sase.agent.agent_session_attach import AgentSessionAttachError
    from sase.agent.names import reserved_spellings_of

    # Only a number is cheap to look up, so ask with one whether to join at all.
    number, attach = _next_number(planner, project)
    if reserved_spellings_of([f"{attach.parent_base}--code"]):
        return number, attach
    try:
        return "code", _attach(planner, "code", project)
    except AgentSessionAttachError as exc:
        if exc.reason != "name_taken":
            raise
        return number, attach


def _next_number(
    planner: str, project: str
) -> tuple[str, AgentSessionAttachLaunchPlan]:
    from sase.agent.agent_session_attach import AgentSessionAttachError

    for number in range(1, _MAX_MEMBERS):
        try:
            return str(number), _attach(planner, str(number), project, exact=True)
        except AgentSessionAttachError as exc:
            if exc.reason != "name_taken":
                raise
    raise AgentSessionAttachError(f"the session of {planner} has no free name left")


def _attach(
    planner: str, suffix: str, project: str, *, exact: bool = False
) -> AgentSessionAttachLaunchPlan:
    from sase.agent.agent_session_attach import (
        AgentSessionAttachDirective,
        resolve_agent_session_attach_plan,
    )

    directive = AgentSessionAttachDirective(parent=planner, suffix=suffix)
    if not exact:
        return resolve_agent_session_attach_plan(directive, project_name=project)
    return resolve_agent_session_attach_plan(
        directive, project_name=project, exact_names_only=True
    )


def _strip_attach_prefix(message: str) -> str:
    stripped = re.sub(
        r"^Cannot attach session member to '[^']*':\s*", "", message.strip()
    )
    return stripped or message.strip() or "agent session lookup failed"


__all__ = ["CoderPlacement", "PlacementMode", "place_coder"]
