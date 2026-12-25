"""Retry-derived agent-name allocation."""

from __future__ import annotations


def allocate_retry_name(
    base: str,
    *,
    reserved: set[str] | None = None,
) -> str:
    """Return the first available rendering of ``<base>.r@``."""
    from sase.agent.names._templates import allocate_agent_name_template

    return allocate_agent_name_template(
        retry_agent_name_template(base),
        reserved=reserved,
    )


def retry_agent_name_template(base: str) -> str:
    """Return the template used for retry-derived agent names."""
    from sase.agent.names._generation_guard import generated_child_name_base

    return f"{generated_child_name_base(base)}.r@"


def retry_source_name(name: str) -> str | None:
    """Return the agent that the retry name *name* was made from.

    Undoes one :func:`allocate_retry_name`, so a retry of a retry gives the
    first retry. Returns ``None`` when *name* is not a retry name.
    """
    from sase.agent.names._templates import match_agent_name_template

    base = name.rpartition(".")[0]
    if not base:
        return None
    token = match_agent_name_template(retry_agent_name_template(base), name)
    return None if token is None else base
