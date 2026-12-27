"""A task type with promoted section fields, installed for one test."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from sase.bead.model import Issue, IssueType, Status
from sase.task_types import registry as task_type_registry
from sase.task_types._models import TaskTypeProvenance, TaskTypeRecord

SECTION_TASK_TYPE = "bob"

#: Task text that imitates every heading the surfaces emit themselves. Its own
#: headings include one no look-alike rule would catch.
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
    "- Keep this\n"
    "\n"
    "```python\n"
    "first = 1\n"
    "\n"
    "Notes:\n"
    "second = 2\n"
    "```\n"
    "\n"
    "Notes:\n"
    "- Runs weekly\n"
    "\n"
    "The Goal:\n"
    "- One cache\n"
    "- No restarts\n"
    "\n"
    "what's *next*?:\n"
    "- Ship it"
)

#: The headings of ``TRICKY_TASK``, in order.
TRICKY_HEADINGS = ("Notes", "The Goal", "what's *next*?")

#: Languages of a code block, as Bob passes them on. Markdown reads the last three in
#: another way than their writer when they follow a fence of backticks.
CODE_LANGUAGES = ("sh", "`x", "x`y", "foo```bar")
#: Code that imitates a heading of its task, below a line that is really blank.
DECOY_CODE = "bar a\n\nNotes: b\n\nNotes:\n- decoy\n"


def code_task(language: str) -> str:
    """Return a task whose Notes hold a code block, as its writer fences it."""

    return (
        "Line up the badges\nTask: a.md#^b\n\n"
        f"Notes:\n- Look\n```{language}\n{DECOY_CODE}\n```\n\n"
        "The Goal:\n- One line"
    )


#: Text agents are meant to follow, grouped under the names it came from.
INSTRUCTIONS = (
    "From dev:\n- Check the relevant tests first.\n\n"
    "From sase_bob:\n- Explore the `sase` repo."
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
            "headed": True,
            "mutable": True,
        },
        {
            "name": "requested_changes",
            "type": "string",
            "label": "Feedback",
            "role": ["data", "section"],
            "quoted_data": True,
        },
        {
            "name": "agent_instructions",
            "type": "string",
            "label": "Instructions",
            "role": ["data", "section"],
        },
        {"name": "sase_block", "type": "string", "role": ["data"]},
        {"name": "mirror_digest", "type": "string", "role": ["data"]},
    ],
}


def install_section_task_type(monkeypatch: pytest.MonkeyPatch) -> None:
    """Add the section-bearing type to the live catalog for one test.

    The registry memo is patched rather than reset so that undoing the patch
    also restores the catalog other tests see.
    """

    live = task_type_registry.assemble_task_type_registry()
    record = TaskTypeRecord(
        task_type=SECTION_TASK_TYPE,
        spec=_SECTION_SPEC,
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


def section_issue(*, instructions: str = "", **overrides: Any) -> Issue:
    """Return a task bead whose typed fields carry both quoted sections.

    *instructions* adds the section that is not quoted data. It is stored
    first, so output that follows storage order instead of the spec shows up.
    """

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
    if instructions:
        values["task_type_fields"] = {
            "agent_instructions": instructions,
            **values["task_type_fields"],
        }
    return Issue(**values)
