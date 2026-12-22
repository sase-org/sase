"""Merge preserved unpublished runs with the live post-reset owner runs."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sase.agents_sync._publication_replay_recovery_support import (
    ReplayBaseRun,
    optional_text,
    replay_value_bytes,
)
from sase.agents_sync.inventory import InventoryRun
from sase.agents_sync.inventory_models import InventoryRelationship
from sase.agents_sync.io import AgentsSyncFormatError
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    REPLAY_BYTES_KEEP_CURRENT,
    REPLAY_BYTES_KEEP_PREVIOUS,
    REPLAY_BYTES_REFUSE,
    ReplayByteDivergenceDecision,
    decide_replay_byte_divergence,
)
from sase.plan_chain import AGENT_SESSION_KEY, agent_session_value


def merge_runs(
    preserved: tuple[InventoryRun, ...],
    live: tuple[InventoryRun, ...],
    base_runs: dict[str, ReplayBaseRun],
) -> tuple[InventoryRun, ...]:
    by_id: dict[str, InventoryRun] = {run.source_run_id: run for run in live}
    for run in preserved:
        existing = by_id.get(run.source_run_id)
        if existing is None:
            by_id[run.source_run_id] = run
            continue
        chosen = _choose_run_bytes(existing, run, base_runs.get(run.global_name))
        by_id[run.source_run_id] = chosen
    return tuple(by_id.values())


def _choose_run_bytes(
    current: InventoryRun,
    previous: InventoryRun,
    base_run: ReplayBaseRun | None,
) -> InventoryRun:
    # ``current`` is the live post-reset run, ``previous`` the preserved
    # unpublished run. Payload bytes merge through the audited byte decision
    # in both branches; scalar identity fields refuse true conflicts.
    if base_run is None:
        metadata = _choose_replay_value(
            previous.metadata,
            current.metadata,
            None,
            current.global_name,
            "metadata",
        )
        return replace(
            current,
            state=_choose_replay_value(
                previous.state,
                current.state,
                None,
                current.global_name,
                "state",
            ),
            started_at=_choose_replay_value(
                previous.started_at,
                current.started_at,
                None,
                current.global_name,
                "started_at",
            ),
            finished_at=_choose_replay_value(
                previous.finished_at,
                current.finished_at,
                None,
                current.global_name,
                "finished_at",
            ),
            dismissed_at=_choose_replay_value(
                previous.dismissed_at,
                current.dismissed_at,
                None,
                current.global_name,
                "dismissed_at",
            ),
            metadata=metadata,  # type: ignore[arg-type]
            commits=_merge_commit_histories(current.commits, previous.commits),
            prompt_bytes=_choose_payload_bytes(
                current.prompt_bytes,
                previous.prompt_bytes,
                current.global_name,
                "prompt_bytes",
            ),
            chat_bytes=_choose_payload_bytes(
                current.chat_bytes,
                previous.chat_bytes,
                current.global_name,
                "chat_bytes",
            ),
            embedded_workflows_bytes=_choose_payload_bytes(
                current.embedded_workflows_bytes,
                previous.embedded_workflows_bytes,
                current.global_name,
                "embedded_workflows_bytes",
            ),
            prompt_steps_bytes=_choose_payload_bytes(
                current.prompt_steps_bytes,
                previous.prompt_steps_bytes,
                current.global_name,
                "prompt_steps_bytes",
            ),
            agent_session_name=_merge_optional_identity(
                current.agent_session_name,
                previous.agent_session_name,
                current.global_name,
                "agent_session_name",
            ),
            clan_name=_merge_optional_identity(
                current.clan_name,
                previous.clan_name,
                current.global_name,
                "clan_name",
            ),
            relationships=_merge_relationship_rows(
                current.relationships,
                previous.relationships,
                current.global_name,
            ),
            timestamp=_choose_replay_value(
                previous.timestamp,
                current.timestamp,
                None,
                current.global_name,
                "timestamp",
            ),
        )
    base_record = base_run.record
    metadata = _choose_replay_value(
        previous.metadata,
        current.metadata,
        base_record.metadata,
        current.global_name,
        "metadata",
    )
    metadata_values = dict(metadata)  # type: ignore[arg-type]
    started_at = _choose_replay_value(
        previous.started_at,
        current.started_at,
        base_record.started_at,
        current.global_name,
        "started_at",
    )
    return replace(
        current,
        state=_choose_replay_value(
            previous.state,
            current.state,
            base_record.state,
            current.global_name,
            "state",
        ),
        started_at=started_at,
        finished_at=_choose_replay_value(
            previous.finished_at,
            current.finished_at,
            base_record.finished_at,
            current.global_name,
            "finished_at",
        ),
        dismissed_at=_choose_replay_value(
            previous.dismissed_at,
            current.dismissed_at,
            base_record.dismissed_at,
            current.global_name,
            "dismissed_at",
        ),
        metadata=metadata,  # type: ignore[arg-type]
        commits=_merge_commit_histories(current.commits, previous.commits),
        prompt_bytes=_choose_payload_bytes(
            current.prompt_bytes,
            previous.prompt_bytes,
            current.global_name,
            "prompt_bytes",
            base=base_run.payloads.get("prompt"),
        ),
        chat_bytes=_choose_payload_bytes(
            current.chat_bytes,
            previous.chat_bytes,
            current.global_name,
            "chat_bytes",
            base=base_run.payloads.get("chat"),
        ),
        embedded_workflows_bytes=_choose_payload_bytes(
            current.embedded_workflows_bytes,
            previous.embedded_workflows_bytes,
            current.global_name,
            "embedded_workflows_bytes",
            base=base_run.payloads.get("embedded_workflows"),
        ),
        prompt_steps_bytes=_choose_payload_bytes(
            current.prompt_steps_bytes,
            previous.prompt_steps_bytes,
            current.global_name,
            "prompt_steps_bytes",
            base=base_run.payloads.get("prompt_steps"),
        ),
        agent_session_name=_merge_optional_identity(
            optional_text(agent_session_value(metadata_values))
            or optional_text(metadata_values.get(AGENT_SESSION_KEY)),
            previous.agent_session_name,
            current.global_name,
            "agent_session_name",
        ),
        clan_name=_merge_optional_identity(
            optional_text(metadata_values.get("agent_clan")),
            previous.clan_name,
            current.global_name,
            "clan_name",
        ),
        relationships=_merge_relationship_rows(
            current.relationships,
            previous.relationships,
            current.global_name,
        ),
        timestamp=started_at or current.source_run_id,
    )


def _merge_commit_histories(
    current: tuple[Any, ...], previous: tuple[Any, ...]
) -> tuple[Any, ...]:
    """Union content-addressed commit histories deterministically."""

    by_sha = {commit.sha: commit for commit in (*previous, *current)}
    return tuple(
        sorted(by_sha.values(), key=lambda item: (item.committed_at, item.sha))
    )


def _merge_optional_identity(
    current: str | None,
    previous: str | None,
    run_name: str,
    field: str,
) -> str | None:
    """Fill an empty session/clan identity; refuse genuine conflicts."""

    if current and previous and current != previous:
        raise AgentsSyncFormatError(
            f"{run_name} {field} conflicts: {previous!r} != {current!r}"
        )
    return current or previous


def _merge_relationship_rows(
    current: tuple[InventoryRelationship, ...],
    previous: tuple[InventoryRelationship, ...],
    run_name: str,
) -> tuple[InventoryRelationship, ...]:
    """Union preserved and live relationships; refuse competing one-to-one edges."""

    targets_by_kind: dict[str, set[tuple[str, str]]] = {}
    for relation in (*current, *previous):
        targets_by_kind.setdefault(relation.kind, set()).add(
            (relation.target_kind, relation.target)
        )
    for kind, targets in targets_by_kind.items():
        if kind != "wait" and len(targets) > 1:
            raise AgentsSyncFormatError(
                f"{run_name} conflicting {kind} relationships: {sorted(targets)}"
            )
    required_by_edge: dict[tuple[str, str, str], bool] = {}
    owner_by_edge: dict[tuple[str, str, str], AgentOwnerIdentity | None] = {}
    for relation in (*current, *previous):
        key = (relation.kind, relation.target_kind, relation.target)
        required_by_edge[key] = required_by_edge.get(key, False) or relation.required
        existing_owner = owner_by_edge.get(key)
        if existing_owner is None:
            owner_by_edge[key] = relation.target_owner
        elif (
            relation.target_owner is not None
            and relation.target_owner != existing_owner
        ):
            raise AgentsSyncFormatError(
                f"{run_name} conflicting {relation.kind} target owner for "
                f"{relation.target!r}: {existing_owner!r} != {relation.target_owner!r}"
            )
    return tuple(
        InventoryRelationship(
            kind,
            target,
            target_kind,
            required,
            target_owner=owner_by_edge[kind, target_kind, target],
        )
        for (kind, target_kind, target), required in sorted(required_by_edge.items())
    )


def _choose_replay_value(
    local_value: Any,
    upstream_value: Any,
    base_value: Any,
    run_name: str,
    field: str,
) -> Any:
    decision: ReplayByteDivergenceDecision = decide_replay_byte_divergence(
        _replay_field_bytes(local_value, field),
        _replay_field_bytes(upstream_value, field),
        base=_replay_field_bytes(base_value, field),
    )
    if decision.action == REPLAY_BYTES_REFUSE:
        raise AgentsSyncFormatError(f"{run_name} {field} {decision.reason}")
    if decision.action == REPLAY_BYTES_KEEP_CURRENT:
        return local_value
    return upstream_value


def _replay_field_bytes(value: Any, field: str) -> bytes:
    if field == "metadata":
        value = dict(value)
    elif field == "commits":
        value = [item.to_json_dict() for item in value]
    return replay_value_bytes(value)


def _choose_payload_bytes(
    current_bytes: bytes | None,
    previous_bytes: bytes | None,
    run_name: str,
    field: str,
    *,
    base: bytes | None = None,
) -> bytes | None:
    if current_bytes is None and previous_bytes is None:
        return None
    decision: ReplayByteDivergenceDecision = decide_replay_byte_divergence(
        previous_bytes or b"",
        current_bytes or b"",
        base=base,
    )
    if decision.action == REPLAY_BYTES_REFUSE:
        raise AgentsSyncFormatError(f"{run_name} {field} {decision.reason}")
    if decision.action == REPLAY_BYTES_KEEP_CURRENT:
        return previous_bytes
    if decision.action == REPLAY_BYTES_KEEP_PREVIOUS:
        return current_bytes
    return current_bytes
