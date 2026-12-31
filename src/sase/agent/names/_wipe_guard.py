"""Fail-closed guards on what a name wipe may delete.

A member wipe never deletes its agent-session root, and a wipe that was approved
for a list of turns never reaches another one.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from sase.agent.names._registry_scan_payloads import (
    agent_session_from_payload,
    owner_identity_names,
)
from sase.agent.names._wipe_payload import read_json_object
from sase.agent.names._wipe_plan import WipePlan
from sase.plan_chain import (
    PLAN_CHAIN_ROOT_FIELD,
    agent_session_base,
    agent_session_role_value,
)


def session_root_removal_refusal(
    target_name: str,
    plan: WipePlan,
    batch_names: set[str],
) -> str | None:
    """Return a refusal when *plan* would remove a session root nobody asked for.

    Forced reuse of one session member (``P--code``) must replace only that
    member and its own descendants. A closure that reaches the session root
    (``P--plan``) while the root's own names are not wipe targets means a
    shared name leaked into the plan, so the whole batch is refused rather
    than deleting the session out from under its agent-session-attach parent.
    """
    session = agent_session_base(target_name)
    if session is None:
        return None
    for path in sorted(plan.artifact_dirs):
        meta = read_json_object(path / "agent_meta.json")
        if not _is_session_root(meta, session):
            continue
        root_names = owner_identity_names(meta, read_json_object(path / "done.json"))
        if root_names & batch_names:
            continue
        root_label = ", ".join(sorted(root_names)) or "<unnamed>"
        return (
            f"forced reuse of '{target_name}' would remove agent-session "
            f"root '{root_label}' ({path}); refusing to wipe"
        )
    return None


def new_owner_refusal(
    target_name: str, plan: WipePlan, known_dirs: Collection[Path]
) -> str | None:
    """Return a refusal when a repeated wipe would reach a new agent.

    The first pass freed the name, so another launch may have taken it since.
    Its directory may not exist yet.
    """
    for path in sorted(plan.artifact_dirs):
        if path not in known_dirs:
            return (
                f"agent name '{target_name}' was taken by a new agent ({path}) "
                "while it was being cleaned up; refusing to wipe that agent"
            )
    return None


def unapproved_removal_refusal(
    target_name: str, plan: WipePlan, approved_dirs: Collection[str]
) -> str | None:
    """Return a refusal when *plan* reaches a turn outside *approved_dirs*.

    A closure follows shared names and retry and parent links, so it can grow
    past the turns that somebody reviewed. A dismissed agent counts as approved
    when it is the stored copy of an approved turn, or when *approved_dirs* names
    that copy itself because nothing else is left of the agent.
    """
    approved = {Path(path).expanduser().resolve(strict=False) for path in approved_dirs}
    for path in sorted(plan.artifact_dirs - approved):
        if path.is_dir():
            return _unapproved(target_name, path)
    suffixes = {path.name.removesuffix(".json") for path in approved}
    for path in sorted(plan.bundle_paths - approved):
        bundle = read_json_object(path)
        if bundle is None or bundle.get("raw_suffix") in suffixes:
            continue
        # The steps of a workflow agent are stored beside its own copy.
        if path.stem.partition("__c")[0] in suffixes:
            continue
        stored_dir = bundle.get("artifacts_dir")
        if (
            isinstance(stored_dir, str)
            and Path(stored_dir).expanduser().resolve(strict=False) in approved
        ):
            continue
        return _unapproved(target_name, path)
    return None


def _unapproved(target_name: str, path: Path) -> str:
    return (
        f"replacing '{target_name}' would also remove {path}, which this cleanup "
        "did not list; refusing to wipe"
    )


def _is_session_root(meta: Mapping[str, Any] | None, session: str) -> bool:
    if meta is None or agent_session_from_payload(dict(meta)) != session:
        return False
    return (
        agent_session_role_value(meta) == "root"
        or meta.get(PLAN_CHAIN_ROOT_FIELD) is True
        or not meta.get("parent_timestamp")
    )
