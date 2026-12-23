"""Session and turn names for the agent execution loop.

``AgentExecContext.agent_name`` is the bare agent-session name when the loop
started as a root (``1mk`` stays ``1mk`` through promotion to ``1mk--plan``).
A turn launched as its own process into an existing session, such as a
plan-approval coder or an out-of-process successor, instead carries its full
member name (``1mx--code``) there. Every new turn composes on the session
(``1mx--plan1``), while the launch turn keeps the name it was launched under.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sase.plan_chain import (
    AGENT_SESSION_SEPARATOR,
    PLAN_CHAIN_PLAN_SUFFIX,
    agent_session_value,
    plan_chain_agent_name,
)

if TYPE_CHECKING:
    from sase.axe.run_agent_exec_types import AgentExecContext, LoopState


def session_and_member_suffix(
    name: str | None, agent_meta: Mapping[str, Any]
) -> tuple[str, str | None] | None:
    """Return ``(session name, member suffix)`` for an agent and its metadata.

    The member suffix is set only when *name* is a ``<session>--<suffix>``
    member of the session recorded in *agent_meta*. A root, an unset session,
    or a foreign session composes on *name* itself.
    """
    if not name:
        return None
    raw_session = agent_session_value(agent_meta)
    session = raw_session.strip() if isinstance(raw_session, str) else ""
    if not session or name == session:
        return name, None
    prefix = f"{session}{AGENT_SESSION_SEPARATOR}"
    if name.startswith(prefix) and len(name) > len(prefix):
        return session, name[len(session) :]

    from sase.core.agent_identity_facade import current_owner_agent_name_key

    name_key = current_owner_agent_name_key(name)
    session_key = current_owner_agent_name_key(session)
    if name_key == session_key:
        return name, None
    key_prefix = f"{session_key}{AGENT_SESSION_SEPARATOR}"
    if name_key.startswith(key_prefix) and len(name_key) > len(key_prefix):
        return session, name_key[len(session_key) :]
    return name, None


def _loop_session_and_member_suffix(
    ctx: AgentExecContext,
) -> tuple[str, str | None] | None:
    return session_and_member_suffix(ctx.agent_name, ctx.agent_meta)


def exec_session_name(ctx: AgentExecContext) -> str | None:
    """Return the agent-session name that new turns of this loop compose on."""
    resolved = _loop_session_and_member_suffix(ctx)
    return resolved[0] if resolved is not None else None


def exec_launch_member_suffix(ctx: AgentExecContext) -> str | None:
    """Return the role suffix of a turn launched into an existing session.

    ``None`` for a loop that started as a root (or has no name), since its
    launch turn has no member suffix until promotion.
    """
    resolved = _loop_session_and_member_suffix(ctx)
    return resolved[1] if resolved is not None else None


def exec_turn_name(
    ctx: AgentExecContext,
    state: LoopState,
    suffix: str | None = None,
) -> str | None:
    """Return the visible name of the loop's current turn.

    A member still on its launch turn keeps its launched name. Otherwise the
    turn is ``<session><suffix>``, where *suffix* defaults to the loop's
    current role suffix and then to the planner suffix.
    """
    resolved = _loop_session_and_member_suffix(ctx)
    if resolved is None:
        return None
    session, member_suffix = resolved
    if member_suffix is not None and not state.current_role_suffix:
        return ctx.agent_name
    return plan_chain_agent_name(
        session,
        suffix or state.current_role_suffix or PLAN_CHAIN_PLAN_SUFFIX,
    )


__all__ = [
    "exec_launch_member_suffix",
    "exec_session_name",
    "exec_turn_name",
    "session_and_member_suffix",
]
