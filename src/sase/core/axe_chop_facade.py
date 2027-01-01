"""Thin JSON facade over the Rust axe chop engine.

Python owns snapshots, YAML/file IO, subprocesses, launches, and persistence.
The functions here only marshal plain JSON-compatible values into the shared
Rust decision layer.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

from sase.core.rust import require_rust_binding

CHOP_ENGINE_SCHEMA_VERSION = 1
CHOP_RESULT_SCHEMA_VERSION = 1
CHOP_STATE_SCHEMA_VERSION = 1
CHOP_BATCH_SCHEMA_VERSION = 1


def parse_chop_result(document: str) -> dict[str, Any]:
    """Parse and fail-closed validate one script result JSON document."""

    binding = require_rust_binding("parse_chop_result")
    return dict(binding(document))


def validate_chop_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed validate an already-decoded result document."""

    binding = require_rust_binding("validate_chop_result")
    return dict(binding(dict(result)))


@lru_cache(maxsize=1)
def supports_undecided_result() -> bool:
    """Return whether this process's core accepts the ``undecided`` status."""

    try:
        validate_chop_result(
            {
                "schema_version": CHOP_RESULT_SCHEMA_VERSION,
                "status": "undecided",
                "reason": "probe",
            }
        )
    except ValueError:
        return False
    return True


def validate_chop_report(report: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed validate a standalone chop report document.

    The result envelope is an implementation detail that lets standalone
    reports reuse the single Rust-owned chop-result schema authority.
    """

    envelope = validate_chop_result(
        {
            "schema_version": CHOP_RESULT_SCHEMA_VERSION,
            "status": "ok",
            "counters": {},
            "proposed_launches": [],
            "report": dict(report),
        }
    )
    validated = envelope.get("report")
    if not isinstance(validated, dict):
        raise ValueError("report document is empty")
    return validated


def validate_chop_proposal(
    proposal: Mapping[str, Any],
    *,
    index: int = 0,
    prior_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Validate one proposal and its optional earlier-proposal reference."""

    binding = require_rust_binding("validate_chop_proposal")
    return dict(binding(dict(proposal), index, list(prior_ids)))


def derive_chop_agent_name(
    chop_name: str,
    *,
    target_key: str | None = None,
    proposal_index: int = 0,
    run_token: str | None = None,
) -> str:
    """Derive a default agent name stable within one chop run."""

    binding = require_rust_binding("derive_chop_agent_name")
    return str(binding(chop_name, target_key, proposal_index, run_token))


def normalize_chop_subprocess_diagnostic(request: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a bounded subprocess output sample into a durable diagnostic."""

    binding = require_rust_binding("normalize_chop_subprocess_diagnostic")
    return dict(binding(dict(request)))


def evaluate_chop_decision(request: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate guards and the trigger against host-provided snapshots."""

    binding = require_rust_binding("evaluate_chop_decision")
    return dict(binding(dict(request)))


def decide_standing_start(request: Mapping[str, Any]) -> dict[str, Any]:
    """Read a standing task's limits from its runs, and whether one may start."""

    binding = require_rust_binding("decide_standing_start")
    return dict(binding({"schema_version": CHOP_ENGINE_SCHEMA_VERSION, **request}))


def decide_standing_verdict(request: Mapping[str, Any]) -> dict[str, Any]:
    """Judge a run that ended by a fresh check, and say whether to pause its task."""

    binding = require_rust_binding("decide_standing_verdict")
    return dict(binding({"schema_version": CHOP_ENGINE_SCHEMA_VERSION, **request}))


def apply_chop_checkpoint_update(
    request: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply a lifecycle event to a checkpoint document."""

    binding = require_rust_binding("apply_chop_checkpoint_update")
    return dict(binding(dict(request)))


def check_and_record_chop_once_per(
    request: Mapping[str, Any],
) -> dict[str, Any]:
    """Check and atomically transform a bounded once-per store."""

    binding = require_rust_binding("check_and_record_chop_once_per")
    return dict(binding(dict(request)))


def release_chop_once_per(request: Mapping[str, Any]) -> dict[str, Any]:
    """Release exact keys from a bounded once-per store."""

    binding = require_rust_binding("release_chop_once_per")
    return dict(binding(dict(request)))


def expand_chop_targets(request: Mapping[str, Any]) -> dict[str, Any]:
    """Expand literal or host-provided source targets into stable instances."""

    binding = require_rust_binding("expand_chop_targets")
    return dict(binding(dict(request)))


def validate_chop_batch_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed validate a crash-safe chop launch batch manifest."""

    binding = require_rust_binding("validate_chop_batch_manifest")
    return dict(binding(dict(manifest)))


def apply_chop_batch_transition(request: Mapping[str, Any]) -> dict[str, Any]:
    """Apply one state-machine event to a chop launch batch manifest."""

    binding = require_rust_binding("apply_chop_batch_transition")
    return dict(binding(dict(request)))


def reconcile_chop_batch(request: Mapping[str, Any]) -> dict[str, Any]:
    """Select the resume work for a batch from explicit spawn observations."""

    binding = require_rust_binding("reconcile_chop_batch")
    return dict(binding(dict(request)))


def summarize_chop_batch(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Return batch identity plus progress counts."""

    binding = require_rust_binding("summarize_chop_batch")
    return dict(binding(dict(manifest)))


def chop_batch_generation_matches(request: Mapping[str, Any]) -> bool:
    """Decide whether an explicit kill targets the requested clan generation."""

    binding = require_rust_binding("chop_batch_generation_matches")
    return bool(binding(dict(request)))


def parse_chop_duration(value: str) -> int:
    """Parse a strict positive compound chop duration into seconds."""

    binding = require_rust_binding("parse_chop_duration")
    return int(binding(value))


def split_axe_description(description: str) -> tuple[str, str]:
    """Normalize and split one AXE description into summary and body."""

    binding = require_rust_binding("split_axe_description")
    summary, body = binding(description)
    return str(summary), str(body)


def validate_axe_config(
    config: Mapping[str, Any],
    *,
    provenance: Mapping[str, str] | None = None,
    require_descriptions: bool = False,
    require_description_shape: bool = False,
) -> list[dict[str, Any]]:
    """Return fail-closed, provenance-aware diagnostics for an axe config."""

    binding = require_rust_binding("validate_axe_config")
    payload = binding(
        {
            "schema_version": CHOP_ENGINE_SCHEMA_VERSION,
            "config": dict(config),
            "provenance": dict(provenance or {}),
            "require_descriptions": require_descriptions,
            "require_description_shape": require_description_shape,
        }
    )
    return [dict(item) for item in payload]
