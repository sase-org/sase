"""Prompt-stack predecessor context shared between launcher and runner."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
import json
import os
from typing import Any

from sase.core.agent_launch_wire import (
    BATCH_PREDECESSOR_CONTEXT_SCHEMA_VERSION,
    BatchPredecessorContextWire,
    agent_launch_wire_to_json_dict,
    batch_predecessor_context_from_dict,
)

SASE_AGENT_PREDECESSOR_CONTEXT_ENV = "SASE_AGENT_PREDECESSOR_CONTEXT"


def batch_predecessor_context(
    *,
    project_name: str,
    timestamp: str,
    artifact_dir: str,
    name: str | None,
) -> BatchPredecessorContextWire:
    """Build a schema-versioned predecessor context payload."""

    return BatchPredecessorContextWire(
        schema_version=BATCH_PREDECESSOR_CONTEXT_SCHEMA_VERSION,
        project_name=project_name,
        timestamp=timestamp,
        artifact_dir=artifact_dir,
        name=name,
    )


def encode_batch_predecessor_context(
    context: BatchPredecessorContextWire | Sequence[BatchPredecessorContextWire],
) -> str:
    """Serialize one or more predecessor contexts for launch env transport.

    A single predecessor encodes as an object for compatibility with single-slot
    readers; multiple predecessors encode as an ordered JSON array.
    """

    if isinstance(context, BatchPredecessorContextWire):
        return json.dumps(
            agent_launch_wire_to_json_dict(context),
            separators=(",", ":"),
            sort_keys=True,
        )
    if not context:
        raise ValueError("at least one predecessor context is required")
    if len(context) == 1:
        return json.dumps(
            agent_launch_wire_to_json_dict(context[0]),
            separators=(",", ":"),
            sort_keys=True,
        )
    return json.dumps(
        [agent_launch_wire_to_json_dict(item) for item in context],
        separators=(",", ":"),
        sort_keys=True,
    )


def _decode_batch_predecessor_contexts(
    value: str,
) -> list[BatchPredecessorContextWire]:
    """Deserialize one or more predecessor contexts from launch env transport."""

    payload = json.loads(value)
    if isinstance(payload, dict):
        return [batch_predecessor_context_from_dict(payload)]
    if isinstance(payload, list):
        if not payload or not all(isinstance(item, dict) for item in payload):
            raise ValueError("context list payload must be a non-empty list of objects")
        return [batch_predecessor_context_from_dict(item) for item in payload]
    raise ValueError("context payload must be an object or list of objects")


def consume_batch_predecessor_contexts_from_env(
    env: MutableMapping[str, str] | None = None,
) -> list[BatchPredecessorContextWire]:
    """Pop and decode predecessor contexts from *env* or ``os.environ``."""

    target = os.environ if env is None else env
    raw = target.pop(SASE_AGENT_PREDECESSOR_CONTEXT_ENV, None)
    if not raw:
        return []
    try:
        return _decode_batch_predecessor_contexts(raw)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(
            f"Invalid {SASE_AGENT_PREDECESSOR_CONTEXT_ENV}: {exc}"
        ) from exc


def preserved_batch_predecessor_contexts(
    preserved: Mapping[str, Any],
) -> list[BatchPredecessorContextWire]:
    """Return persisted predecessor contexts from runner metadata, if present."""

    raw_list = preserved.get("batch_predecessor_contexts")
    if (
        isinstance(raw_list, list)
        and raw_list
        and all(isinstance(item, Mapping) for item in raw_list)
    ):
        return [batch_predecessor_context_from_dict(dict(item)) for item in raw_list]
    payload = preserved.get("batch_predecessor_context")
    if not isinstance(payload, Mapping):
        return []
    return [batch_predecessor_context_from_dict(dict(payload))]
