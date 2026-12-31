"""Stage the next in-session turn, for every command that hands off this way."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from sase.plan_chain import (
    PLAN_CHAIN_CODER_SUFFIX,
    PLAN_CHAIN_COMMIT_SUFFIX,
    PLAN_CHAIN_EPIC_SUFFIX,
    PLAN_CHAIN_ESCALATION_SUFFIX,
    PLAN_CHAIN_GATE_SUFFIX,
    PLAN_CHAIN_MONITOR_SUFFIX,
    PLAN_CHAIN_PLAN_SUFFIX,
    canonical_plan_chain_suffix,
)

_PIPE_NAME_TOKEN_RE = re.compile(r"^[A-Za-z0-9_]+$")
_RESERVED_PIPE_NAME_TOKENS = frozenset(
    suffix.removeprefix("--")
    for suffix in (
        PLAN_CHAIN_PLAN_SUFFIX,
        PLAN_CHAIN_CODER_SUFFIX,
        PLAN_CHAIN_EPIC_SUFFIX,
        PLAN_CHAIN_COMMIT_SUFFIX,
        PLAN_CHAIN_MONITOR_SUFFIX,
        PLAN_CHAIN_GATE_SUFFIX,
        PLAN_CHAIN_ESCALATION_SUFFIX,
    )
)


class PipeStageError(ValueError):
    """Raised when the next turn cannot be staged as asked."""


def validate_pipe_name_token(token: str) -> str:
    """Return a validated role token, or raise :class:`PipeStageError`."""
    cleaned = token.strip()
    if not cleaned or not _PIPE_NAME_TOKEN_RE.fullmatch(cleaned):
        raise PipeStageError(
            f"invalid --name token {token!r}: use letters, digits, or underscore"
        )
    if canonical_plan_chain_suffix(f"--{cleaned}") is None:
        raise PipeStageError(f"invalid --name token {token!r}")
    if cleaned in _RESERVED_PIPE_NAME_TOKENS:
        reserved = ", ".join(sorted(_RESERVED_PIPE_NAME_TOKENS))
        raise PipeStageError(
            f"--name {cleaned!r} collides with a reserved suffix ({reserved})"
        )
    return cleaned


def build_pipe_payload(
    meta: Mapping[str, Any],
    *,
    prompt: str,
    max_chain: int,
    reason: str | None = None,
    model: str | None = None,
    name_token: str | None = None,
    fresh: bool = False,
) -> dict[str, Any]:
    """Return the handoff payload, or raise when the chain is at its limit."""
    raw_depth = meta.get("pipe_depth")
    depth = raw_depth if type(raw_depth) is int and raw_depth >= 0 else 0
    if depth + 1 > max_chain:
        raise PipeStageError(
            f"next link would exceed max_agent_pipe_chain={max_chain} "
            f"(chain length reached: {depth})"
        )
    return {
        "prompt": prompt,
        "reason": reason,
        "model": model,
        "name_token": name_token,
        "fresh": fresh,
        "pipe_depth": depth,
    }


def write_pipe_stage(
    payload: Mapping[str, Any],
    *,
    artifacts_dir: str,
    command: str,
    reservation_id: str,
) -> None:
    """Persist *payload* in the reserved handoff slot of this turn."""
    from sase.agent.staged_handoff import build_pipe_staged_record, write_staged_handoff

    write_staged_handoff(
        build_pipe_staged_record(payload=payload),
        artifacts_dir=artifacts_dir,
        command=command,
        reservation_id=reservation_id,
    )


__all__ = [
    "PipeStageError",
    "build_pipe_payload",
    "validate_pipe_name_token",
    "write_pipe_stage",
]
