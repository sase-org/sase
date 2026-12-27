"""A ``bob`` task type and redo bead whose request lives in section fields."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from sase.bead.model import Issue, IssueType, PhaseSize
from sase.task_types import hookimpl
from sase.task_types.registry import (
    TASK_TYPE_ENTRY_POINT_GROUP,
    assemble_task_type_registry,
)

BOB_ACCENT = "#D7AFFF"
REDO_TITLE = "Remove clean/chore type lead expansion from my chezmoi repo!"
REDO_TASK_BODY = """\
Task: bob.md#^no-clean-chore-type-expand · in bob ‹ dev ‹ root
Type: CLEAN · Priority: high · Created: 2026-12-21

Requirements:
1. [ ] Delete the expansion rule that rewrites clean and chore leads into full titles
  1.1. [ ] Keep `feat` and `fix` leads working exactly as they do today
  1.2. [ ] Check every machine that applies the repo, including those that sync weekly
2. [ ] Add a regression test
```yaml
Requirements:
lead_types: [clean, chore]
```

Retired requirements:
3. [-] Keep a compatibility alias for the old lead names

Notes:
- 2026-12-21 — the rule was added by accident

The Goal:
- Every commit title stays exactly as it was typed

what's next, once this lands?:
- Drop the alias from the docs and every changelog that names it"""
REDO_FEEDBACK = """\
The alias is still there. Drop it completely.

Note: the test may stay as it is."""
INSTRUCTIONS = """\
From dev:
- Check the relevant tests first.

From sase_bob:
- Explore the `sase` repo before deciding on your plan."""
WORKER_RULES = """\
This task lives in Bryan's Bob vault. Never edit vault files.

Your task is this bead's Bob Task section.
Return a short summary when you finish."""


@dataclass
class _Dist:
    name: str = "sase-bob"
    version: str = "1.0.0"

    @property
    def metadata(self) -> dict[str, str]:
        return {"Name": self.name, "Version": self.version}


class _BobTaskTypes:
    @hookimpl
    def task_type_specs(self) -> tuple[dict[str, Any], ...]:
        return (
            {
                "schema_version": 1,
                "task_type": "bob",
                "label": "Bob task",
                "summary": "A task from the Obsidian vault.",
                "when_to_use": "Never file one by hand; dispatch creates them.",
                "glyph": "◈",
                "accent_color": BOB_ACCENT,
                "fields": [
                    {
                        "name": name,
                        "label": label,
                        "type": "string",
                        "required": False,
                        "role": ["data", "section"],
                        "quoted_data": quoted,
                        "headed": name == "bob_task",
                        "help": f"{label} text.",
                    }
                    for name, label, quoted in (
                        ("bob_task", "Bob Task", True),
                        ("requested_changes", "Feedback", True),
                        ("agent_instructions", "Instructions", False),
                    )
                ],
            },
        )


@dataclass
class _EntryPoint:
    name: str = "bob"
    group: str = TASK_TYPE_ENTRY_POINT_GROUP
    value: str = "tests:_BobTaskTypes"
    dist: _Dist = field(default_factory=_Dist)

    def load(self) -> object:
        return _BobTaskTypes


def install_bob_task_type(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve one registry with the ``bob`` type to every display surface."""
    monkeypatch.setattr("sase.task_types._project_config.load_config_layers", list)
    registry = assemble_task_type_registry(
        entry_points_fn=lambda *, group: (
            [_EntryPoint()] if group == TASK_TYPE_ENTRY_POINT_GROUP else []
        )
    )
    assert "bob" in registry.by_slug, registry.diagnostics
    for module in ("sase.task_types.body", "sase.task_type_presentation"):
        monkeypatch.setattr(f"{module}.get_task_type_registry", lambda: registry)


def bob_issue(
    *,
    title: str = REDO_TITLE,
    description: str = WORKER_RULES,
    task_type: str = "bob",
    fields: dict[str, str] | None = None,
    instructions: str = "",
) -> Issue:
    """Return a redo bead with a multi-requirement task and feedback.

    *instructions* adds the section that is not quoted data.
    """
    if fields is None:
        fields = {
            "bob_task": f"{REDO_TITLE}\n{REDO_TASK_BODY}",
            "requested_changes": REDO_FEEDBACK,
        }
    if instructions:
        fields = {"agent_instructions": instructions, **fields}
    return Issue(
        id="bob-cli-120",
        title=title,
        issue_type=IssueType.TASK,
        description=description,
        size=PhaseSize.LARGE,
        created_at="2026-07-03T13:00:00Z",
        task_type=task_type,
        task_type_fields=fields,
    )
