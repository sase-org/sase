"""Presentation projection for named and artifact-identity agent waits."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
import os
from typing import TYPE_CHECKING, Literal

from sase.ace.tui._agent_completion_wait_models import (
    AgentWaitStatusMaps,
    WaitTargetOwner,
    parse_tribe_target,
)
from sase.ace.tui.models.agent_time import wait_display_agent

if TYPE_CHECKING:
    from sase.ace.tui.models.agent import Agent
    from sase.core.agent_scan_wire_markers_wait_identity import (
        WaitIdentityTargetWire,
    )


WaitTargetOrigin = Literal[
    "bare_previous_prompt",
    "bare_latest_named",
    "explicit",
]


@dataclass(frozen=True, slots=True)
class WaitTargetView:
    """One visible agent wait target with status and resolution provenance."""

    label: str
    bucket: str | None
    identity: object | None
    origin: WaitTargetOrigin
    turn_name: str | None
    reference: str | None = None


def agent_wait_target_views(
    agent: Agent,
    maps: AgentWaitStatusMaps | None,
    *,
    status_buckets: Mapping[str, str] | None = None,
) -> tuple[WaitTargetView, ...]:
    """Merge named waits and identity records into one ordered projection."""
    wait_agent = wait_display_agent(agent)
    views: list[WaitTargetView] = []
    by_reference: dict[str, int] = {}
    for name in wait_agent.waiting_for:
        if parse_tribe_target(name) is not None:
            continue
        owner = maps.target_owners_by_name.get(name) if maps is not None else None
        view = WaitTargetView(
            label=(owner.label if owner is not None and owner.label else name),
            bucket=_bucket_for_name(name, maps, status_buckets, owner),
            identity=owner.identity if owner is not None else None,
            origin=_origin_for(
                bare_wait=getattr(wait_agent, "bare_wait", None),
                maps=maps,
                owner=owner,
                artifact_dir=None,
                names=(name,),
            ),
            turn_name=_turn_name(wait_agent, name),
            reference=name,
        )
        by_reference[name] = len(views)
        views.append(view)

    for target in getattr(wait_agent, "wait_identity_targets", ()) or ():
        target_names = _target_names(target)
        if target_names and all(
            parse_tribe_target(name) is not None for name in target_names
        ):
            continue
        owner = _identity_owner(target, maps)
        name_owner = _named_owner(target_names, maps)
        resolved_owner = owner or name_owner
        reference = next((name for name in target_names if name in by_reference), None)
        label = (
            resolved_owner.label
            if resolved_owner is not None and resolved_owner.label
            else _fallback_target_label(target, maps)
        )
        bucket = (
            owner.bucket
            if owner is not None
            else _bucket_for_names(
                target_names,
                maps,
                status_buckets,
                resolved_owner,
            )
        )
        identity = resolved_owner.identity if resolved_owner is not None else None
        origin = _origin_for(
            bare_wait=getattr(wait_agent, "bare_wait", None),
            maps=maps,
            owner=resolved_owner,
            artifact_dir=target.artifact_dir,
            names=target_names,
        )
        turn_name = _turn_name(wait_agent, reference or next(iter(target_names), None))

        if reference is not None:
            index = by_reference[reference]
            existing = views[index]
            views[index] = replace(
                existing,
                label=label or existing.label,
                bucket=bucket if bucket is not None else existing.bucket,
                identity=identity if identity is not None else existing.identity,
                origin=origin,
                turn_name=turn_name or existing.turn_name,
            )
            continue

        view = WaitTargetView(
            label=label,
            bucket=bucket,
            identity=identity,
            origin=origin,
            turn_name=turn_name,
            reference=next(iter(target_names), None),
        )
        views.append(view)
        if view.reference:
            by_reference.setdefault(view.reference, len(views) - 1)
    return tuple(views)


def _target_names(target: WaitIdentityTargetWire) -> tuple[str, ...]:
    names: list[str] = []
    for value in (target.name, target.requested):
        if isinstance(value, str) and value.strip() and value not in names:
            names.append(value)
    return tuple(names)


def _identity_owner(
    target: WaitIdentityTargetWire,
    maps: AgentWaitStatusMaps | None,
) -> WaitTargetOwner | None:
    if maps is None:
        return None
    artifact_key = _normalized_artifact_dir(target.artifact_dir)
    if artifact_key is not None:
        owner = maps.target_owners_by_artifact_dir.get(artifact_key)
        if owner is not None:
            return owner
    project_name = target.project_name
    timestamp = _normalized_timestamp(target.timestamp)
    if project_name and timestamp:
        owner = maps.target_owners_by_project_timestamp.get((project_name, timestamp))
        if owner is not None:
            return owner
    return _named_owner(_target_names(target), maps)


def _named_owner(
    names: tuple[str, ...],
    maps: AgentWaitStatusMaps | None,
) -> WaitTargetOwner | None:
    if maps is None:
        return None
    return next(
        (
            maps.target_owners_by_name[name]
            for name in names
            if name in maps.target_owners_by_name
        ),
        None,
    )


def _bucket_for_names(
    names: tuple[str, ...],
    maps: AgentWaitStatusMaps | None,
    status_buckets: Mapping[str, str] | None,
    owner: WaitTargetOwner | None,
) -> str | None:
    for name in names:
        bucket = _bucket_for_name(name, maps, status_buckets, owner)
        if bucket is not None:
            return bucket
    return owner.bucket if owner is not None else None


def _bucket_for_name(
    name: str,
    maps: AgentWaitStatusMaps | None,
    status_buckets: Mapping[str, str] | None,
    owner: WaitTargetOwner | None,
) -> str | None:
    if maps is not None and name in maps.buckets:
        return maps.buckets[name]
    if status_buckets is not None and name in status_buckets:
        return status_buckets[name]
    return owner.bucket if owner is not None else None


def _turn_name(agent: Agent, name: str | None) -> str | None:
    if not name:
        return None
    return next(
        (
            binding.turn_name
            for binding in getattr(agent, "wait_turn_bindings", ()) or ()
            if binding.name == name and binding.turn_name
        ),
        None,
    )


def _origin_for(
    *,
    bare_wait: object,
    maps: AgentWaitStatusMaps | None,
    owner: WaitTargetOwner | None,
    artifact_dir: str | None,
    names: tuple[str, ...],
) -> WaitTargetOrigin:
    rule = getattr(bare_wait, "rule", None)
    if rule not in {"previous_prompt", "latest_named"}:
        return "explicit"
    bare_artifact_dir = getattr(bare_wait, "artifact_dir", None)
    if bare_artifact_dir:
        if _normalized_artifact_dir(artifact_dir) == _normalized_artifact_dir(
            bare_artifact_dir
        ):
            return _origin_for_rule(rule)
        if owner is not None and maps is not None:
            bare_key = _normalized_artifact_dir(bare_artifact_dir)
            bare_owner = (
                maps.target_owners_by_artifact_dir.get(bare_key)
                if bare_key is not None
                else None
            )
            if bare_owner is not None and bare_owner.identity == owner.identity:
                return _origin_for_rule(rule)
    bare_name = getattr(bare_wait, "name", None)
    if bare_name and (
        bare_name in names or (owner is not None and bare_name == owner.label)
    ):
        return _origin_for_rule(rule)
    return "explicit"


def _origin_for_rule(rule: str) -> WaitTargetOrigin:
    return "bare_previous_prompt" if rule == "previous_prompt" else "bare_latest_named"


def _fallback_target_label(
    target: WaitIdentityTargetWire,
    maps: AgentWaitStatusMaps | None,
) -> str:
    for candidate in (target.name, target.requested):
        cleaned = _safe_name(candidate)
        if cleaned:
            return cleaned
    project_name = target.project_name
    project_label = (
        maps.project_labels.get(project_name)
        if maps is not None and project_name
        else None
    )
    time_label = _timestamp_time(target.timestamp)
    if project_label and time_label:
        return f"{project_label} {time_label}"
    if project_label:
        return project_label
    if time_label:
        return time_label
    return "unknown target"


def _safe_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned:
        return None
    return cleaned


def _normalized_artifact_dir(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return os.path.normcase(os.path.normpath(os.path.expanduser(value.strip())))


def _normalized_timestamp(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    timestamp = value.strip()
    if len(timestamp) == 14 and timestamp.isdigit():
        return timestamp
    if (
        len(timestamp) == 13
        and timestamp[6] == "_"
        and timestamp[:6].isdigit()
        and timestamp[7:].isdigit()
    ):
        return f"20{timestamp[:6]}{timestamp[7:]}"
    return timestamp


def _timestamp_time(value: object) -> str | None:
    normalized = _normalized_timestamp(value)
    if normalized is None or len(normalized) != 14 or not normalized.isdigit():
        return None
    return f"{normalized[8:10]}:{normalized[10:12]}:{normalized[12:14]}"


__all__ = ["WaitTargetOrigin", "WaitTargetView", "agent_wait_target_views"]
