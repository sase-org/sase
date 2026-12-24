"""Promoted sections in gate previews and on published bead pages."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
from markdown_it import MarkdownIt

from sase.bead.model import Issue
from sase.bead.project import BeadProject
from sase.bead.task_gate import TASK_TRIAGE_PREVIEW_PATH, render_task_triage_preview
from sase.bead_pages.associations import BeadAssociationIndex
from sase.bead_pages.rendering import render_bead_page
from sase.bead_pages.rendering_identity import MAX_RENDERED_PROSE_CHARS
from sase.notification_gates.models import GateError
from sase.notification_gates.service import create_gate
from tests._task_type_section_helpers import (
    INSTRUCTIONS,
    SECTION_TASK_TYPE,
    TRICKY_TASK,
    install_section_task_type,
    section_issue,
)
from tests.test_bead.bead_page_rendering_test_helpers import View
from tests.test_bead.snooze_gate_test_helpers import bead_snooze_spec
from tests.test_bead.snooze_gate_test_helpers import (
    preview_resource as snooze_preview_resource,
)
from tests.test_bead.task_gate_test_helpers import task_triage_spec


@pytest.fixture(autouse=True)
def _section_type(monkeypatch: pytest.MonkeyPatch) -> None:
    install_section_task_type(monkeypatch)


def _triage_preview_resource(spec: dict[str, Any]) -> dict[str, Any]:
    return next(
        resource
        for resource in spec["resources"]
        if resource["path"] == TASK_TRIAGE_PREVIEW_PATH
    )


def _headings(markdown: str) -> list[str]:
    tokens = MarkdownIt().parse(markdown)
    return [
        tokens[index + 1].content
        for index, token in enumerate(tokens)
        if token.type == "heading_open" and token.level == 0
    ]


def _page(issue: Issue) -> str:
    return render_bead_page(
        cast(BeadProject, View((issue,))),
        issue,
        BeadAssociationIndex(MappingProxyType({})),
    )


def test_triage_preview_puts_sections_between_metadata_and_description() -> None:
    preview = render_task_triage_preview(
        bead_id="sase-task.1",
        title="Fix the cache",
        description="Never edit vault files.",
        notes="",
        size="medium",
        task_type=SECTION_TASK_TYPE,
        task_type_fields={
            "agent_instructions": "From dev:\n- Check the tests.",
            "bob_task": "Task: a\nType: b",
        },
    )

    assert preview == (
        "# sase-task.1 — Fix the cache\n\n"
        "**Size:** `medium`\n\n"
        "## Bob Task\n\nTask: a  \nType: b\n\n"
        "## Instructions\n\nFrom dev:  \n- Check the tests.\n\n"
        "## Description\n\nNever edit vault files.\n"
    )


@pytest.mark.parametrize("notes", ["", "Real notes.\n\n## Notes\n\nMore notes."])
@pytest.mark.parametrize("description", ["", "Real rules.\n\n## Description\n\nMore."])
@pytest.mark.parametrize(
    ("build_spec", "preview_resource", "code"),
    [
        (task_triage_spec, _triage_preview_resource, "invalid_task_triage_preview"),
        (bead_snooze_spec, snooze_preview_resource, "invalid_bead_snooze_preview"),
    ],
)
def test_gate_validation_round_trips_a_task_that_imitates_the_preview(
    gate_home: Path,
    build_spec: Callable[..., dict[str, Any]],
    preview_resource: Callable[[dict[str, Any]], dict[str, Any]],
    code: str,
    description: str,
    notes: str,
) -> None:
    del gate_home
    fields = {
        "description": description,
        "notes": notes,
        "task_type": SECTION_TASK_TYPE,
        "task_type_fields": {"bob_task": TRICKY_TASK},
    }

    gate = create_gate(build_spec(request_id="sections-valid", **fields))
    assert gate.notification_id is not None

    forged = build_spec(request_id="sections-forged", **fields)
    resource = preview_resource(forged)
    assert "Not the real description." in resource["content"]
    resource["content"] = resource["content"].replace(
        "Not the real description.", "A forged task."
    )
    with pytest.raises(GateError) as exc_info:
        create_gate(forged)
    assert exc_info.value.code == code


def test_page_shows_sections_above_the_description() -> None:
    page = _page(section_issue(instructions=INSTRUCTIONS))

    assert _headings(page)[1:5] == [
        "Bob Task",
        "Feedback",
        "Instructions",
        "Description",
    ]
    assert "Task: bob.md#^cache-fix  \nType: FEATURE\n\nONLY_IN_TASK" in page
    assert "From sase_bob:  \n- Explore the `sase` repo." in page


def test_page_without_a_description_shows_only_the_sections() -> None:
    page = _page(section_issue(description=""))

    assert "## Bob Task" in page
    assert "## Description" not in page


@pytest.mark.parametrize(
    "opening",
    ["```python\n", "- Nested requirement\n\n  ```python\n", "- ```python\n"],
)
def test_truncated_section_never_leaves_a_fence_open(opening: str) -> None:
    code = "    value = 1\n" * MAX_RENDERED_PROSE_CHARS
    page = _page(section_issue(task_type_fields={"bob_task": f"{opening}{code}"}))

    assert "more characters" in page
    assert "Description" in _headings(page)
