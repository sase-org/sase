"""Refuse bead return or close from a non-owner member of a planned task swarm.

A planned task swarm records both ``launch_bead_id`` and ``swarm_owner`` in
every member's ``agent_meta.json``. Only the recorded owner — including its
later session turns and retries — may return, answer, or close that bead.
Every other member is refused through this single shared check, used by
``sase bead return``, bead closes, finalizer bead actions, and ``sase bob
answer``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.launch_bead import LAUNCH_BEAD_ID_FIELD, SWARM_OWNER_FIELD
from sase.axe.agent_meta import read_live_agent_meta
from sase.bead.close_provenance import (
    ARTIFACTS_DIR_ENV_VAR,
    RECOVERY_AGENT_NAME_ENV_VAR,
    RECOVERY_ARTIFACTS_DIR_ENV_VAR,
)


def swarm_owner_refusal(
    bead_id: str,
    *,
    artifacts_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return a refusal message when the calling run cannot return or close *bead_id*.

    *bead_id* is the full resolved bead ID. Reads only the calling run's own
    ``agent_meta.json`` (never the bead store or other runs, and never guesses
    from agent-name prefixes). Returns ``None`` when the caller is allowed:
    outside a run (a person), without a recorded ``swarm_owner`` (such as
    ``#research_swarm``, a child epic's land agent, a takeover worker, or a
    standalone plan coder), launched for a different bead, or running as the
    recorded owner (including its later turns and retries).
    """
    target = _clean(bead_id)
    if target is None:
        return None
    current_env = os.environ if env is None else env
    meta_dir = _calling_artifacts_dir(artifacts_dir, current_env)
    if meta_dir is None:
        return None
    meta = read_live_agent_meta(meta_dir)
    if not meta:
        return None
    launch_bead_id = _clean(meta.get(LAUNCH_BEAD_ID_FIELD))
    swarm_owner = _clean(meta.get(SWARM_OWNER_FIELD))
    if launch_bead_id != target or swarm_owner is None:
        return None

    caller_name = _caller_name(
        meta,
        current_env,
        explicit_artifacts_dir=artifacts_dir is not None,
    )
    if caller_name is not None and _caller_is_swarm_owner(caller_name, swarm_owner):
        return None

    owner_display = _display_name(swarm_owner)
    caller_display = (
        _display_name(caller_name) if caller_name is not None else "This agent"
    )
    return (
        f"{caller_display} is part of the swarm for {target}. "
        f"Its owner, {owner_display}, returns the task."
    )


def _calling_artifacts_dir(
    artifacts_dir: Path | str | None, env: Mapping[str, str]
) -> Path | None:
    if artifacts_dir is not None:
        raw = _clean(str(artifacts_dir))
    else:
        raw = _clean(env.get(RECOVERY_ARTIFACTS_DIR_ENV_VAR)) or _clean(
            env.get(ARTIFACTS_DIR_ENV_VAR)
        )
    if raw is None:
        return None
    return Path(raw).expanduser()


def _caller_name(
    meta: Mapping[str, Any],
    env: Mapping[str, str],
    *,
    explicit_artifacts_dir: bool,
) -> str | None:
    for key in ("name", "agent_name"):
        value = _clean(meta.get(key))
        if value is not None:
            return value
    if explicit_artifacts_dir:
        return None
    return _clean(env.get(RECOVERY_AGENT_NAME_ENV_VAR)) or _clean(
        env.get("SASE_AGENT_NAME")
    )


def _caller_is_swarm_owner(caller_name: str, swarm_owner: str) -> bool:
    """Return whether *caller_name* is *swarm_owner*, its later turn, or its retry.

    Walks only *caller_name* upward across session turns (``--<role>``) and
    retry suffixes (``.r<token>``), never stripping suffixes from *swarm_owner*,
    so two sibling steps such as ``dev-9.r1`` and ``dev-9.r2`` never collapse
    into one owner.
    """
    from sase.agent.names import retry_source_name
    from sase.core.agent_identity_facade import (
        current_owner_agent_name_key,
        parse_agent_session_name,
    )

    snapshot = _local_identity_snapshot()
    owner_key = _owner_name_key(swarm_owner, snapshot, current_owner_agent_name_key)
    current = _owner_name_key(caller_name, snapshot, current_owner_agent_name_key)
    seen: set[str] = set()
    while current and current not in seen:
        if current == owner_key:
            return True
        seen.add(current)
        try:
            session_name = parse_agent_session_name(
                current, snapshot
            ).agent_session_name
        except ValueError:
            session_name = current
        if session_name and session_name != current:
            current = _owner_name_key(
                session_name, snapshot, current_owner_agent_name_key
            )
            continue
        if "." in current and current.rsplit(".", 1)[-1].startswith("r"):
            try:
                source = retry_source_name(current)
            except ValueError:
                source = None
            if source and source != current:
                current = _owner_name_key(
                    source, snapshot, current_owner_agent_name_key
                )
                continue
        break
    return False


def _owner_name_key(name: str, snapshot: Any, normalize: Any) -> str:
    try:
        return str(normalize(name, snapshot))
    except ValueError:
        return name


def _display_name(name: str) -> str:
    from sase.core.agent_identity_facade import present_agent_name

    try:
        return present_agent_name(name, _local_identity_snapshot())
    except ValueError:
        return name


def _local_identity_snapshot() -> Any:
    from sase.config import get_agent_owner_identity
    from sase.core.agent_identity_facade import AgentIdentitySnapshot

    return AgentIdentitySnapshot(get_agent_owner_identity())


def _clean(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = ["swarm_owner_refusal"]
