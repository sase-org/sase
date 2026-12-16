"""Shared stamped-task specs for return-enforcement phases.

Shared by the task-close tests and both completion phases (preaccept and
recovery) through the ``stamped_task_registry`` fixture in
``tests/test_bead/conftest.py``: one registry with a CLI-creatable stamped
type, a bridge-shaped non-creatable stamped type, and two unstamped controls.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

STAMPED_CLI_SLUG = "evidence_task"
STAMPED_BRIDGE_SLUG = "bridge_task"
PLAIN_SLUG = "plain_task"
LAX_SLUG = "lax_task"


def _base_spec(
    slug: str,
    *,
    agent_creatable: bool = True,
    close: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "schema_version": 1,
        "task_type": slug,
        "label": slug.replace("_", " ").title(),
        "summary": f"Return-enforcement test type {slug}.",
        "when_to_use": "Use only inside return-enforcement tests.",
        "fields": [],
    }
    if not agent_creatable:
        spec["agent_creatable"] = False
    if close is not None:
        spec["close"] = dict(close)
    return spec


def stamped_task_specs() -> tuple[dict[str, Any], ...]:
    """Return the four specs the shared fixture installs."""
    return (
        _base_spec(STAMPED_CLI_SLUG, close={"require_evidence": True}),
        _base_spec(
            STAMPED_BRIDGE_SLUG,
            agent_creatable=False,
            close={"require_evidence": True},
        ),
        _base_spec(PLAIN_SLUG),
        _base_spec(LAX_SLUG, close={"require_evidence": False}),
    )


@dataclass
class _Dist:
    name: str = "sase-test-evidence"
    version: str = "0.1.0"

    @property
    def metadata(self) -> dict[str, str]:
        return {"Name": self.name, "Version": self.version}


@dataclass
class _EntryPoint:
    name: str
    group: str
    plugin: object
    dist: _Dist = field(default_factory=_Dist)
    value: str = "tests:Plugin"

    def load(self) -> object:
        return self.plugin


def _entry_points_fn(entries: list[_EntryPoint]) -> Any:
    def load(*, group: str) -> list[_EntryPoint]:
        return [entry for entry in entries if entry.group == group]

    return load


__all__ = [
    "LAX_SLUG",
    "PLAIN_SLUG",
    "STAMPED_BRIDGE_SLUG",
    "STAMPED_CLI_SLUG",
    "_Dist",
    "_EntryPoint",
    "_entry_points_fn",
    "stamped_task_specs",
]
