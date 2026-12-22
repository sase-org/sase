"""A task type with promoted section fields, installed for one test."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from typing import Any

import pytest

from sase.bead.model import Issue, IssueType, Status
from sase.task_types import registry as task_type_registry
from sase.task_types._models import TaskTypeProvenance, TaskTypeRecord

SECTION_TASK_TYPE = "bob"

#: Task text that imitates every heading the surfaces emit themselves.
TRICKY_TASK = (
    "Task: bob.md#^cache-fix\n"
    "Type: FEATURE\n"
    "\n"
    "## Description\n"
    "\n"
    "Not the real description.\n"
    "\n"
    "## Notes\n"
    "\n"
    "- Keep this:\n"
    "\n"
    "```python\n"
    "first = 1\n"
    "second = 2\n"
    "```"
)

_SECTION_SPEC: dict[str, Any] = {
    "schema_version": 1,
    "task_type": SECTION_TASK_TYPE,
    "label": "Bob",
    "summary": "An Obsidian task Bob dispatched to an agent.",
    "when_to_use": "Never by hand; Bob drafts these from an Obsidian task.",
    "glyph": "◈",
    "accent_color": "#D7AFFF",
    "agent_creatable": False,
    "fields": [
        {
            "name": "bob_task",
            "type": "string",
            "label": "Bob Task",
            "role": ["data", "section"],
            "quoted_data": True,
        },
        {
            "name": "requested_changes",
            "type": "string",
            "label": "Feedback",
            "role": ["data", "section"],
            "quoted_data": True,
        },
        {"name": "sase_block", "type": "string", "role": ["data"]},
        {"name": "mirror_digest", "type": "string", "role": ["data"]},
    ],
}


def install_section_task_type(
    monkeypatch: pytest.MonkeyPatch, *, unquoted_fields: Collection[str] = ()
) -> None:
    """Add the section-bearing type to the live catalog for one test.

    Fields named in *unquoted_fields* keep their section role but are declared
    without ``quoted_data``.

    The registry memo is patched rather than reset so that undoing the patch
    also restores the catalog other tests see.
    """

    live = task_type_registry.assemble_task_type_registry()
    spec = {
        **_SECTION_SPEC,
        "fields": [
            {key: value for key, value in field.items() if key != "quoted_data"}
            if field["name"] in unquoted_fields
            else field
            for field in _SECTION_SPEC["fields"]
        ],
    }
    record = TaskTypeRecord(
        task_type=SECTION_TASK_TYPE,
        spec=spec,
        digest="0" * 64,
        provenance=TaskTypeProvenance(
            source="plugin", name="bob", package="sase-bob", version="1.0.0"
        ),
        resolved_glyph="◈",
        resolved_accent_color="#D7AFFF",
    )
    others = tuple(
        existing for existing in live.records if existing.task_type != SECTION_TASK_TYPE
    )
    catalog = replace(live, records=(*others, record))
    monkeypatch.setattr(task_type_registry, "_registry_cache_token", None)
    monkeypatch.setattr(task_type_registry, "_registry_cache_value", None)
    monkeypatch.setattr(
        task_type_registry, "assemble_task_type_registry", lambda: catalog
    )


def section_issue(**overrides: Any) -> Issue:
    """Return a task bead whose typed fields carry both promoted sections."""

    values: dict[str, Any] = {
        "id": "alpha-bob",
        "title": "Fix the cache",
        "status": Status.OPEN,
        "issue_type": IssueType.TASK,
        "description": "Never edit vault files.",
        "task_type": SECTION_TASK_TYPE,
        "task_type_fields": {
            "requested_changes": "Also cover ONLY_IN_FEEDBACK.",
            "bob_task": "Task: bob.md#^cache-fix\nType: FEATURE\n\nONLY_IN_TASK",
            "sase_block": "ONLY_IN_BLOCK",
            "mirror_digest": "ONLY_IN_DIGEST",
        },
    }
    values.update(overrides)
    return Issue(**values)
