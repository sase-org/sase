"""Query-time in-flight monitor follow-up evidence for wait aggregates.

Index construction never probes receiver launch receipts. Aggregate entity
queries call :func:`inflight_monitor_dirs_for_members` once per lookup and
cache only the receipt payloads; liveness is rechecked on every query.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

from sase.core.agent_identity_facade import agent_name_in_hood

from ._artifact_state import same_artifact_dir
from ._json_io import read_json_dict
from ._scope import artifact_row_identity
from ._types import SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES, ArtifactCandidate

InFlightKind = Literal["session", "clan", "workflow", "hood"]


class _InflightProbeIndex(Protocol):
    _receiver_launch_cache: dict[tuple[str, str], tuple[dict[str, Any], ...]]

    def _artifact_candidate_for_dir(
        self,
        artifact_dir: str | Path | None,
    ) -> ArtifactCandidate | None: ...

    def _excluded_present_names(
        self,
        exclude_artifact_dir: str | Path | None,
    ) -> frozenset[str]: ...


def inflight_monitor_dirs_for_members(
    index: _InflightProbeIndex,
    members: Sequence[ArtifactCandidate],
    *,
    kind: InFlightKind,
    exclude_artifact_dir: str | Path | None = None,
    launched_at_or_before: str | None = None,
    raw_generation: Sequence[ArtifactCandidate] | None = None,
    selected_clan_generation: str | None = None,
    hood: str | None = None,
    workflow_name: str | None = None,
) -> frozenset[str]:
    """Return artifact dirs of local monitors whose follow-up is still booting.

    Never synthesizes members or counts a receipt as a present successor.
    """

    present_names = {
        member.name for member in members if member.name
    } | index._excluded_present_names(exclude_artifact_dir)
    probes = [
        member for member in members if _should_probe_monitor(member, present_names)
    ]
    if not probes:
        return frozenset()
    from sase.monitor.delivery_receipts import (
        receiver_launch_strictly_alive,
        receiver_launches_for_identity,
        validated_receiver_artifacts_dir,
    )

    inflight: set[str] = set()
    for member in probes:
        identity = member.turn_followup_agent
        assert identity is not None
        receipts = _cached_receipts(
            index, member.artifact_dir, identity, receiver_launches_for_identity
        )
        for receipt in receipts:
            receiver_dir = validated_receiver_artifacts_dir(
                receipt, member.artifact_dir
            )
            if _receipt_is_out_of_scope(
                index,
                member,
                identity,
                receiver_dir,
                kind=kind,
                exclude_artifact_dir=exclude_artifact_dir,
                launched_at_or_before=launched_at_or_before,
                hood=hood,
            ):
                continue
            if receiver_launch_strictly_alive(receipt, identity):
                inflight.add(member.artifact_dir)
                break
            if _stale_published_belongs(
                index,
                member,
                identity,
                receiver_dir,
                kind=kind,
                members=members,
                raw_generation=raw_generation,
                selected_clan_generation=selected_clan_generation,
                hood=hood,
                workflow_name=workflow_name,
                launched_at_or_before=launched_at_or_before,
            ):
                inflight.add(member.artifact_dir)
                break
    return frozenset(inflight)


def _should_probe_monitor(
    member: ArtifactCandidate,
    present_names: set[str],
) -> bool:
    if member.remote:
        return False
    if member.turn_member_kind != "monitor":
        return False
    if member.turn_followup_outcome not in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES:
        return False
    identity = member.turn_followup_agent
    if not isinstance(identity, str) or not identity:
        return False
    return identity not in present_names


def _cached_receipts(
    index: _InflightProbeIndex,
    artifact_dir: str,
    identity: str,
    loader: Any,
) -> tuple[dict[str, Any], ...]:
    key = (artifact_dir, identity)
    cache = index._receiver_launch_cache
    if key not in cache:
        cache[key] = tuple(loader(artifact_dir, identity))
    return cache[key]


def _receipt_is_out_of_scope(
    index: _InflightProbeIndex,
    _member: ArtifactCandidate,
    identity: str,
    receiver_dir: Path | None,
    *,
    kind: InFlightKind,
    exclude_artifact_dir: str | Path | None,
    launched_at_or_before: str | None,
    hood: str | None,
) -> bool:
    if kind == "hood" and hood:
        try:
            in_hood = agent_name_in_hood(identity, hood)
        except Exception:
            in_hood = False
        if not in_hood:
            return True
    if receiver_dir is None:
        return False
    if same_artifact_dir(str(receiver_dir), exclude_artifact_dir):
        return True
    if launched_at_or_before is not None and receiver_dir.name > launched_at_or_before:
        return True
    indexed = index._artifact_candidate_for_dir(receiver_dir)
    if indexed is not None and indexed.name == identity:
        return True
    if kind == "workflow" and indexed is not None and indexed.is_queued:
        return True
    return False


def _stale_published_belongs(
    _index: _InflightProbeIndex,
    member: ArtifactCandidate,
    identity: str,
    receiver_dir: Path | None,
    *,
    kind: InFlightKind,
    members: Sequence[ArtifactCandidate],
    raw_generation: Sequence[ArtifactCandidate] | None,
    selected_clan_generation: str | None,
    hood: str | None,
    workflow_name: str | None,
    launched_at_or_before: str | None,
) -> bool:
    if receiver_dir is None:
        return False
    meta = read_json_dict(receiver_dir / "agent_meta.json")
    if meta is None:
        return False
    row_id = artifact_row_identity(meta)
    if row_id.name != identity:
        return False
    if _conflicting_session(row_id.indexed_agent_session_name, member, members):
        return False
    if kind == "session":
        return _stale_belongs_to_session(row_id, meta, member, raw_generation)
    if kind == "clan":
        return _stale_belongs_to_clan(
            row_id, meta, receiver_dir, member, selected_clan_generation
        )
    if kind == "workflow":
        return _stale_belongs_to_workflow(row_id, meta, members, workflow_name)
    if kind == "hood":
        return _stale_belongs_to_hood(row_id, receiver_dir, hood, launched_at_or_before)
    return False


def _stale_belongs_to_session(
    row_id: Any,
    meta: Mapping[str, Any],
    member: ArtifactCandidate,
    raw_generation: Sequence[ArtifactCandidate] | None,
) -> bool:
    if row_id.indexed_agent_session_name != member.agent_session_name:
        return False
    if raw_generation is None:
        return True
    parent = meta.get("parent_timestamp")
    if not isinstance(parent, str) or not parent:
        return False
    return any(candidate.timestamp == parent for candidate in raw_generation)


def _stale_belongs_to_clan(
    row_id: Any,
    meta: Mapping[str, Any],
    receiver_dir: Path,
    member: ArtifactCandidate,
    selected_clan_generation: str | None,
) -> bool:
    if row_id.clan_name != member.clan_name:
        return False
    if selected_clan_generation is None:
        return False
    generation_value = meta.get("agent_clan_generation")
    parent_timestamp = (
        meta.get("parent_timestamp")
        if isinstance(meta.get("parent_timestamp"), str)
        else None
    )
    generation = (
        generation_value
        if isinstance(generation_value, str) and generation_value
        else parent_timestamp or receiver_dir.name
    )
    return generation == selected_clan_generation


def _stale_belongs_to_workflow(
    row_id: Any,
    meta: Mapping[str, Any],
    members: Sequence[ArtifactCandidate],
    workflow_name: str | None,
) -> bool:
    if row_id.workflow_name != workflow_name:
        return False
    parent = meta.get("parent_timestamp")
    roots = [candidate for candidate in members if not candidate.parent_timestamp]
    if not roots:
        latest = max(members, key=lambda candidate: candidate.timestamp)
        return isinstance(parent, str) and parent == latest.timestamp
    root = max(roots, key=lambda candidate: candidate.timestamp)
    return isinstance(parent, str) and parent == root.timestamp


def _stale_belongs_to_hood(
    row_id: Any,
    receiver_dir: Path,
    hood: str | None,
    launched_at_or_before: str | None,
) -> bool:
    if not hood or not row_id.name:
        return False
    if launched_at_or_before is not None and receiver_dir.name > launched_at_or_before:
        return False
    try:
        return bool(agent_name_in_hood(row_id.name, hood))
    except Exception:
        return False


def _conflicting_session(
    receiver_session: str | None,
    member: ArtifactCandidate,
    members: Sequence[ArtifactCandidate],
) -> bool:
    if not receiver_session:
        return False
    if member.agent_session_name and receiver_session != member.agent_session_name:
        return True
    known = {
        candidate.agent_session_name
        for candidate in members
        if candidate.agent_session_name
    }
    return bool(known) and receiver_session not in known


def inflight_masks_failure(
    candidate: ArtifactCandidate,
    members: Sequence[ArtifactCandidate],
    inflight_monitor_dirs: frozenset[str],
) -> bool:
    """Return whether *candidate*'s failure is covered by an in-flight handoff."""

    if candidate.artifact_dir in inflight_monitor_dirs:
        return True
    for monitor in members:
        if monitor.artifact_dir not in inflight_monitor_dirs:
            continue
        if monitor.parent_timestamp != candidate.timestamp:
            continue
        if (
            candidate.project_name
            and monitor.project_name
            and candidate.project_name != monitor.project_name
        ):
            continue
        if (
            candidate.agent_session_name
            and monitor.agent_session_name
            and candidate.agent_session_name != monitor.agent_session_name
        ):
            continue
        return True
    return False
