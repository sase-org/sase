"""Schema-checked facade for Rust-owned project-onboarding policy."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.core.rust import require_rust_binding

PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION = 1
"""Must match ``sase_core::project_onboarding``."""


def classify_project_candidates(request: Mapping[str, Any]) -> dict[str, Any]:
    """Classify candidates into grouped and search-only rows."""
    return _call(
        "classify_project_candidates",
        request,
        "project candidate list",
    )


def evaluate_repo_creation_form(
    form: Mapping[str, Any],
    values: Mapping[str, str],
    mode: str,
) -> dict[str, Any]:
    """Evaluate a provider creation form in ``strict`` or ``lenient`` mode."""
    payload = {
        "schema_version": PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION,
        "form": dict(form),
        "values": {str(key): str(value) for key, value in dict(values).items()},
        "mode": mode,
    }
    return _call(
        "evaluate_repo_creation_form",
        payload,
        "repo creation form",
    )


def match_configured_projects(
    entries: list[dict[str, Any]], records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Resolve the entire configuration against one registration snapshot."""
    result = _call(
        "match_configured_projects",
        {"entries": entries, "records": records},
        "configured projects",
    )
    return list(result["rows"])


def match_project_onboarding_record(
    target: Mapping[str, Any], records: list[dict[str, Any]]
) -> dict[str, Any]:
    """Select the planner's registration using the catalog's matching rules."""
    return _call(
        "match_project_onboarding_record",
        {"target": dict(target), "records": records},
        "onboarding record match",
    )


def check_automatic_project_add(
    entries: list[dict[str, Any]],
    records: list[dict[str, Any]],
    expected: Mapping[str, str],
    *,
    requires_management: bool,
    remote: Mapping[str, Any] | None,
    local_managed: bool | None,
) -> dict[str, Any]:
    """Check a launch binding against fresh catalog and management observations."""
    return _call(
        "check_automatic_project_add",
        {
            "entries": entries,
            "records": records,
            "expected": dict(expected),
            "requires_management": requires_management,
            "remote": dict(remote or {}),
            "local_managed": local_managed,
        },
        "automatic project add",
    )


def plan_project_onboarding(
    request: Mapping[str, Any],
    facts: Mapping[str, Any],
) -> dict[str, Any]:
    """Derive the ordered onboarding plan from intent and observed facts."""
    payload = {
        "schema_version": PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION,
        "request": dict(request),
        "facts": dict(facts),
    }
    return _call(
        "plan_project_onboarding",
        payload,
        "project onboarding plan",
    )


def _call(name: str, request: Mapping[str, Any], label: str) -> dict[str, Any]:
    _require_wire_schema()
    payload = dict(request)
    payload.setdefault("schema_version", PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION)
    binding = require_rust_binding(name)
    raw = binding(payload)
    if not isinstance(raw, dict):
        raise RuntimeError(f"sase_core_rs returned an invalid {label}")
    if raw.get("schema_version") != PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION:
        raise RuntimeError(
            f"sase_core_rs returned an incompatible {label}: "
            f"schema_version must be {PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION}"
        )
    return raw


def _require_wire_schema() -> None:
    binding = require_rust_binding("project_onboarding_wire_schema_version")
    version = int(binding())
    if version != PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION:
        raise RuntimeError(
            "sase_core_rs project-onboarding wire is stale: expected "
            f"{PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION}, got {version}"
        )


__all__ = [
    "PROJECT_ONBOARDING_WIRE_SCHEMA_VERSION",
    "check_automatic_project_add",
    "classify_project_candidates",
    "evaluate_repo_creation_form",
    "match_configured_projects",
    "match_project_onboarding_record",
    "plan_project_onboarding",
]
