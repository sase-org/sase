"""Name a session successor after its role, numbering a name that is taken.

``sase pipe --name review`` asks for a role, not for one exact name. The first
reviewer in session ``foo`` is ``foo--review``, the next ``foo--review_2``, then
``foo--review_3``. The command previews the name with this lookup and the host
repeats it when it adopts the handoff, so a name taken in between is numbered too.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator

from sase.agent import _agent_session_attach_resolution as _resolution
from sase.agent._agent_session_attach_types import (
    AgentSessionAttachDirective,
    AgentSessionAttachError,
    AgentSessionAttachLaunchPlan,
)
from sase.plan_chain import (
    AGENT_SESSION_SEPARATOR,
    canonical_plan_chain_suffix,
    plan_chain_agent_name,
)

#: Highest number tried before a crowded role is reported as an error.
_MAX_ROLE_NUMBER = 100


def resolve_named_successor_plan(
    session_name: str,
    token: str,
    *,
    project_name: str,
    reserved_suffixes: Collection[str] = (),
) -> AgentSessionAttachLaunchPlan:
    """Return the attach plan for the first free ``<session>--<token>[_N]``.

    *reserved_suffixes* are never used, even when their names look free. Only a
    taken member name moves on to the next number; every other attach error is
    raised unchanged. Nothing is reserved, so a later call can return another name.
    """
    reserved = {_canonical_suffix(suffix) for suffix in reserved_suffixes}
    taken: AgentSessionAttachError | None = None
    for suffix in _role_suffixes(token):
        if _canonical_suffix(suffix) in reserved:
            continue
        try:
            return _resolution.resolve_agent_session_attach_plan(
                AgentSessionAttachDirective(parent=session_name, suffix=suffix),
                project_name=project_name,
                exact_names_only=True,
            )
        except AgentSessionAttachError as exc:
            if not _is_taken(exc, plan_chain_agent_name(session_name, suffix)):
                raise
            taken = exc
    raise AgentSessionAttachError(
        f"Cannot attach session member '{token}' to '{session_name}': every name "
        f"up to number {_MAX_ROLE_NUMBER} is taken.",
        reason="name_taken",
    ) from taken


def _role_suffixes(token: str) -> Iterator[str]:
    """Yield ``--token``, ``--token_2``, ``--token_3``, and so on."""
    from sase.agent.names import render_agent_name_template

    suffix = f"{AGENT_SESSION_SEPARATOR}{token}"
    yield suffix
    # Number in decimal here: the template allocator switches to letters after 9
    # and would render ``--review_-a``, which is not a session member suffix.
    for number in range(2, _MAX_ROLE_NUMBER + 1):
        yield render_agent_name_template(f"{suffix}_@", str(number))


def _canonical_suffix(suffix: str) -> str:
    return canonical_plan_chain_suffix(suffix) or suffix


def _is_taken(exc: AgentSessionAttachError, candidate: str) -> bool:
    """Return whether *exc* says that *candidate* itself is unavailable."""
    if exc.taken_name is None:
        return False
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    return current_owner_agent_name_key(exc.taken_name) == current_owner_agent_name_key(
        candidate
    )


__all__ = ["resolve_named_successor_plan"]
