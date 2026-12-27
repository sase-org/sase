"""Execution-neutral, rootless agent-clan membership metadata."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
from typing import Any

CLAN_MEMBERSHIP_ENV = "SASE_AGENT_CLAN_MEMBERSHIP"
AGENT_CLAN_FIELD = "agent_clan"
AGENT_CLAN_GENERATION_FIELD = "agent_clan_generation"
AGENT_CLAN_MEMBERS_FIELD = "agent_clan_members"
AGENT_CLAN_TRIBE_FIELD = "agent_clan_tribe"
#: Hands the declared tribe to a member that only joins its clan again.
CLAN_TRIBE_HANDOFF_ENV = "SASE_AGENT_CLAN_TRIBE_HANDOFF"


class ClanMembershipError(RuntimeError):
    """Raised when a clan target or membership payload cannot be resolved."""


@dataclass(frozen=True)
class ClanMembershipPlan:
    """Resolved clan identity delivered from the launcher to one runner.

    ``members`` holds every member name that a macro swarm launched into the
    clan it declared, so the first member to run knows which siblings exist.
    It is empty whenever the launcher cannot name them all: joining an existing
    clan, a clan declared outside a macro swarm, or an older launcher. Empty
    means unknown, never "no other members".

    ``tribe`` is the tribe that the launch which started this member declared
    for the clan. Every member of that launch carries it, not only the one that
    declares the clan. It never changes the clan's effective tribe, which a
    person can edit later. ``None`` means unknown, as for an ordinary joiner.
    """

    clan_name: str
    generation: str
    members: tuple[str, ...] = ()
    tribe: str | None = None


def encode_clan_membership_plan(plan: ClanMembershipPlan) -> str:
    """Encode *plan* for ``SASE_AGENT_CLAN_MEMBERSHIP``."""
    payload = asdict(plan)
    if not plan.members:
        del payload["members"]
    if not plan.tribe:
        del payload["tribe"]
    return json.dumps(payload, sort_keys=True)


def clan_member_names(value: object) -> tuple[str, ...]:
    """Read a stored member list, or ``()`` when it is absent or malformed."""
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(name, str) and name for name in value
    ):
        return ()
    return tuple(value)


def clan_tribe_name(value: object) -> str | None:
    """Read a stored tribe, or ``None`` when it is absent or malformed."""
    return value if isinstance(value, str) and value else None


def consume_clan_membership_plan_from_env() -> ClanMembershipPlan | None:
    """Consume the host-only clan payload so nested launches cannot inherit it.

    The env payload is first-pass only; a refreshed runner pass recovers the
    same plan through ``preserved_clan_membership_plan()``.
    """
    raw = os.environ.pop(CLAN_MEMBERSHIP_ENV, None)
    if not raw:
        return None
    return decode_clan_membership_plan(raw)


def preserved_clan_membership_plan(
    preserved: Mapping[str, Any],
) -> ClanMembershipPlan | None:
    """Rebuild a clan plan from refreshed-runner preserved metadata."""
    clan_name = preserved.get(AGENT_CLAN_FIELD)
    generation = preserved.get(AGENT_CLAN_GENERATION_FIELD)
    if (
        not isinstance(clan_name, str)
        or not clan_name
        or not isinstance(generation, str)
        or not generation
    ):
        return None
    return ClanMembershipPlan(
        clan_name=clan_name,
        generation=generation,
        members=clan_member_names(preserved.get(AGENT_CLAN_MEMBERS_FIELD)),
        tribe=clan_tribe_name(preserved.get(AGENT_CLAN_TRIBE_FIELD)),
    )


def clan_tribe_handoff_env(
    clan_name: str, tribe: str | None, *, generation: str | None = None
) -> dict[str, str]:
    """Return the environment that tells a joining member its declared tribe.

    A relaunched member joins its clan without declaring it, so its prompt no
    longer names the tribe. *generation* limits the handoff to one generation;
    leave it out only when the caller knows which one the member joins.
    """
    if not clan_name or not tribe:
        return {}
    payload = {"clan_name": clan_name, "tribe": tribe}
    if generation:
        payload["generation"] = generation
    return {CLAN_TRIBE_HANDOFF_ENV: json.dumps(payload, sort_keys=True)}


def continued_clan_tribe_env(meta: Mapping[str, Any]) -> dict[str, str]:
    """Return the tribe handoff for a launch that replaces or retries *meta*'s agent."""
    recorded = preserved_clan_membership_plan(meta)
    if recorded is None:
        return {}
    return clan_tribe_handoff_env(
        recorded.clan_name, recorded.tribe, generation=recorded.generation
    )


def with_launch_tribe(
    plan: ClanMembershipPlan | None, *, declared_tribe: str | None
) -> ClanMembershipPlan | None:
    """Fill *plan*'s tribe from this launch when the launcher left it out.

    Always takes the handoff out of the environment, so a nested launch cannot
    inherit it. A handoff for another clan or generation is ignored.
    """
    raw = os.environ.pop(CLAN_TRIBE_HANDOFF_ENV, None)
    if plan is None or plan.tribe:
        return plan
    tribe = declared_tribe or _handed_over_tribe(raw, plan)
    return replace(plan, tribe=tribe) if tribe else plan


def _handed_over_tribe(raw: str | None, plan: ClanMembershipPlan) -> str | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    clan_name = data.get("clan_name")
    if not isinstance(clan_name, str) or not clan_name:
        return None
    if current_owner_agent_name_key(clan_name) != current_owner_agent_name_key(
        plan.clan_name
    ):
        return None
    if data.get("generation") not in (None, plan.generation):
        return None
    return clan_tribe_name(data.get("tribe"))


def resolve_or_create_clan_membership(
    target: str,
    *,
    generation: str,
    claiming_dir: str | Path,
    member_name: str | None = None,
    member_name_template: str | None = None,
) -> ClanMembershipPlan:
    """Join the newest *target* clan, creating it when it is missing."""
    return _reserve_clan_membership(
        target,
        generation=generation,
        claiming_dir=claiming_dir,
        create_only=False,
        member_name=member_name,
        member_name_template=member_name_template,
    )


def declare_clan_membership(
    target: str,
    *,
    generation: str,
    claiming_dir: str | Path,
    member_name: str | None = None,
    member_name_template: str | None = None,
) -> ClanMembershipPlan:
    """Create a newly declared clan, rejecting an existing clan."""
    return _reserve_clan_membership(
        target,
        generation=generation,
        claiming_dir=claiming_dir,
        create_only=True,
        member_name=member_name,
        member_name_template=member_name_template,
    )


def derive_clan_name_from_member(
    target: str,
    *,
    member_name: str | None,
    member_name_template: str | None,
) -> str | None:
    """Render a templated clan *target* with its member's template token."""
    if not member_name or not member_name_template:
        return None

    from sase.agent.names import (
        AgentNameTemplateError,
        match_agent_name_template,
        render_agent_name_template,
    )

    try:
        token = match_agent_name_template(member_name_template, member_name)
        if token is None:
            return None
        return render_agent_name_template(target, token)
    except AgentNameTemplateError:
        return None


def _reserve_clan_membership(
    target: str,
    *,
    generation: str,
    claiming_dir: str | Path,
    create_only: bool,
    member_name: str | None,
    member_name_template: str | None,
) -> ClanMembershipPlan:
    from sase.agent.names import (
        NameCollisionError,
        reserve_registered_clan_name,
    )

    clan_name = _resolve_clan_target(
        target,
        create_only=create_only,
        member_name=member_name,
        member_name_template=member_name_template,
    )
    from sase.core.agent_identity_facade import (
        AgentIdentitySnapshot,
        foreign_agent_owner_root,
        normalize_owned_agent_name,
    )

    _reject_agent_session_marked_clan_name(clan_name)
    identity = AgentIdentitySnapshot.current()
    foreign_machine = foreign_agent_owner_root(clan_name, identity)
    if foreign_machine is not None and identity.owner is not None:
        raise ClanMembershipError(
            f"Clan '{clan_name}' belongs to known machine '{foreign_machine}' "
            f"and cannot be launched on local machine "
            f"'{identity.owner.machine_name}'."
        )
    clan_name = normalize_owned_agent_name(clan_name, identity)

    try:
        reserved_generation = reserve_registered_clan_name(
            clan_name,
            generation,
            claiming_dir,
            create_only=create_only,
        )
    except NameCollisionError as exc:
        raise ClanMembershipError(str(exc)) from exc
    return ClanMembershipPlan(
        clan_name=clan_name,
        generation=reserved_generation,
    )


def _reject_agent_session_marked_clan_name(clan_name: str) -> None:
    """Reject a clan whose members would carry a non-terminal role suffix.

    Clan members are named ``<clan>.<suffix>``, so a clan name carrying a
    agent-session marker pushes that marker out of the final segment and produces a
    name strict identity rules cannot classify.
    """
    from sase.plan_chain import AGENT_SESSION_SEPARATOR

    if AGENT_SESSION_SEPARATOR not in clan_name:
        return
    raise ClanMembershipError(
        f"Clan '{clan_name}' cannot contain '{AGENT_SESSION_SEPARATOR}': its "
        f"members would be named '{clan_name}.<suffix>', placing the agent-session "
        "role suffix outside the final name segment. Choose a clan name "
        "without an agent-session role suffix."
    )


def _resolve_clan_target(
    target: str,
    *,
    create_only: bool,
    member_name: str | None,
    member_name_template: str | None,
) -> str:
    from sase.agent.names import (
        AgentNameTemplateError,
        get_reserved_clan_names,
        is_agent_name_template,
        resolve_agent_name_template_reference,
    )

    if create_only and is_agent_name_template(target):
        derived = derive_clan_name_from_member(
            target,
            member_name=member_name,
            member_name_template=member_name_template,
        )
        if derived is not None:
            return derived
        raise _unresolved_clan_target_error(target, member_name)

    try:
        return resolve_agent_name_template_reference(
            target,
            names=get_reserved_clan_names(),
        )
    except AgentNameTemplateError as exc:
        derived = derive_clan_name_from_member(
            target,
            member_name=member_name,
            member_name_template=member_name_template,
        )
        if derived is not None:
            return derived
        raise _unresolved_clan_target_error(target, member_name) from exc


def _unresolved_clan_target_error(
    target: str,
    member_name: str | None,
) -> ClanMembershipError:
    return ClanMembershipError(
        f"Cannot resolve clan target '{target}' from member name '{member_name or ''}'"
    )


def decode_clan_membership_plan(raw: str) -> ClanMembershipPlan:
    """Decode a clan membership payload without consuming process state."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ClanMembershipError(f"Invalid {CLAN_MEMBERSHIP_ENV} payload") from exc
    if not isinstance(data, dict):
        raise ClanMembershipError(f"Invalid {CLAN_MEMBERSHIP_ENV} payload")

    values: dict[str, str] = {}
    for key in ("clan_name", "generation"):
        value = data.get(key)
        if not isinstance(value, str) or not value:
            raise ClanMembershipError(
                f"Invalid {CLAN_MEMBERSHIP_ENV} payload: missing {key}"
            )
        values[key] = value
    return ClanMembershipPlan(
        clan_name=values["clan_name"],
        generation=values["generation"],
        members=clan_member_names(data.get("members")),
        tribe=clan_tribe_name(data.get("tribe")),
    )


__all__ = [
    "AGENT_CLAN_FIELD",
    "AGENT_CLAN_GENERATION_FIELD",
    "AGENT_CLAN_MEMBERS_FIELD",
    "AGENT_CLAN_TRIBE_FIELD",
    "CLAN_MEMBERSHIP_ENV",
    "CLAN_TRIBE_HANDOFF_ENV",
    "ClanMembershipError",
    "ClanMembershipPlan",
    "clan_member_names",
    "clan_tribe_handoff_env",
    "clan_tribe_name",
    "continued_clan_tribe_env",
    "consume_clan_membership_plan_from_env",
    "declare_clan_membership",
    "decode_clan_membership_plan",
    "derive_clan_name_from_member",
    "encode_clan_membership_plan",
    "preserved_clan_membership_plan",
    "resolve_or_create_clan_membership",
    "with_launch_tribe",
]
