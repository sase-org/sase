"""Promoted sections in gate previews and on published bead pages."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
from markdown_it import MarkdownIt

from sase.ace.tui.modals.bead_preview_render import bead_description_markdown
from sase.bead.model import Issue
from sase.bead.project import BeadProject
from sase.bead.task_gate import TASK_TRIAGE_PREVIEW_PATH, render_task_triage_preview
from sase.bead_pages.associations import BeadAssociationIndex
from sase.bead_pages.rendering import render_bead_page
from sase.bead_pages.rendering_identity import MAX_RENDERED_PROSE_CHARS
from sase.notification_gates.models import GateError
from sase.notification_gates.service import create_gate
from sase.task_types import SECTION_LAYOUTS, render_task_type_sections_markdown
from tests._task_type_section_helpers import (
    CODE_LANGUAGES,
    DECOY_CODE,
    INSTRUCTIONS,
    SECTION_TASK_TYPE,
    TRICKY_TASK,
    code_task,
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


@pytest.mark.parametrize("notes", ["", "Real notes.\n\n### Notes\n\nMore notes."])
@pytest.mark.parametrize(
    ("build_spec", "preview_resource", "code"),
    [
        (task_triage_spec, _triage_preview_resource, "invalid_task_triage_preview"),
        (bead_snooze_spec, snooze_preview_resource, "invalid_bead_snooze_preview"),
    ],
)
def test_gate_validation_accepts_previews_from_before_sections_had_parts(
    gate_home: Path,
    build_spec: Callable[..., dict[str, Any]],
    preview_resource: Callable[[dict[str, Any]], dict[str, Any]],
    code: str,
    notes: str,
) -> None:
    del gate_home
    fields = {
        "description": "Real rules.",
        "notes": notes,
        "task_type": SECTION_TASK_TYPE,
        "task_type_fields": {"bob_task": TRICKY_TASK},
    }
    typed = section_issue(task_type_fields={"bob_task": TRICKY_TASK})
    split = render_task_type_sections_markdown(typed)
    flat = render_task_type_sections_markdown(typed, layout="flat")
    assert "### Notes" in split
    assert "### Notes" not in flat

    def saved(request_id: str, sections: str) -> dict[str, Any]:
        spec = build_spec(request_id=request_id, **fields)
        resource = preview_resource(spec)
        assert resource["content"].count(split) == 1
        resource["content"] = resource["content"].replace(split, sections)
        return spec

    assert create_gate(saved("flat", flat)).notification_id is not None

    forgeries = {
        "flat-forged": flat.replace("No restarts", "Many restarts"),
        "split-forged": split.replace("No restarts", "Many restarts"),
        "mixed": split.replace("### The Goal\n\n", "The Goal:  \n"),
    }
    for request_id, sections in forgeries.items():
        assert sections not in (flat, split)
        with pytest.raises(GateError) as exc_info:
            create_gate(saved(request_id, sections))
        assert exc_info.value.code == code


@pytest.mark.parametrize("language", CODE_LANGUAGES)
@pytest.mark.parametrize(
    ("build_spec", "preview_resource", "code"),
    [
        (task_triage_spec, _triage_preview_resource, "invalid_task_triage_preview"),
        (bead_snooze_spec, snooze_preview_resource, "invalid_bead_snooze_preview"),
    ],
)
def test_gate_validation_knows_every_layout_of_code(
    gate_home: Path,
    build_spec: Callable[..., dict[str, Any]],
    preview_resource: Callable[[dict[str, Any]], dict[str, Any]],
    code: str,
    language: str,
) -> None:
    del gate_home
    fields = {
        "description": "Real rules.",
        "notes": "Real notes.",
        "task_type": SECTION_TASK_TYPE,
        "task_type_fields": {"bob_task": code_task(language)},
    }
    typed = section_issue(task_type_fields=fields["task_type_fields"])
    current, split, flat = (
        render_task_type_sections_markdown(typed, layout=layout)
        for layout in SECTION_LAYOUTS
    )
    assert (current == split) == (language == "sh")

    def saved(request_id: str, sections: str) -> dict[str, Any]:
        spec = build_spec(request_id=request_id, **fields)
        resource = preview_resource(spec)
        assert resource["content"].count(current) == 1
        resource["content"] = resource["content"].replace(current, sections)
        return spec

    for name, sections in (("current", current), ("split", split), ("flat", flat)):
        assert create_gate(saved(name, sections)).notification_id is not None

    before, goal, after = split.partition("### The Goal")
    forgeries = {
        "current-forged": current.replace("- decoy", "- forged"),
        "split-forged": split.replace("- decoy", "- forged"),
        "flat-forged": flat.replace("- decoy", "- forged"),
        "flat-and-split": flat.partition("The Goal:")[0] + goal + after,
        "language": current.replace(language, "py"),
    }
    if language != "sh":
        forgeries["split-and-current"] = before + "~~~\n\n" + goal + after
    for request_id, sections in forgeries.items():
        assert sections not in (current, split, flat)
        with pytest.raises(GateError) as exc_info:
            create_gate(saved(request_id, sections))
        assert exc_info.value.code == code


@pytest.mark.parametrize("language", ["sh", "`x", "x`y"])
def test_every_surface_ends_code_with_its_part(language: str) -> None:
    issue = section_issue(task_type_fields={"bob_task": code_task(language)})
    preview = render_task_triage_preview(
        bead_id=issue.id,
        title=issue.title,
        description=issue.description,
        notes="",
        task_type=issue.task_type,
        task_type_fields=issue.task_type_fields,
    )

    headings = ["Bob Task", "Notes", "The Goal", "Description"]
    card = bead_description_markdown(issue)
    assert _headings(card) == headings
    assert _headings(preview)[1:] == headings
    for markdown in (card, preview):
        [code] = [t for t in MarkdownIt().parse(markdown) if t.type == "fence"]
        assert (code.info, code.content) == (language, f"{DECOY_CODE}\n")
    page = _page(issue)
    assert _headings(page)[1:5] == headings
    assert "### The Goal\n\n- One line\n\n## Description" in page


def test_page_shows_the_headings_inside_a_section() -> None:
    page = _page(section_issue(task_type_fields={"bob_task": TRICKY_TASK}))

    # The task's own `## Description` and `## Notes` are escaped.
    assert _headings(page)[1:6] == [
        "Bob Task",
        "Notes",
        "The Goal",
        r"what's \*next\*?",
        "Description",
    ]
    assert "### The Goal\n\n- One cache  \n- No restarts\n\n### what's" in page


def test_page_parts_share_one_length_limit() -> None:
    filler = "x" * (MAX_RENDERED_PROSE_CHARS - 1_000)
    task = f"Title\n\nNotes:\n{filler}\n\nThe Goal:\n{'y' * 2_000}\n\nLast:\nzzz"
    page = _page(section_issue(task_type_fields={"bob_task": task}))

    shown = MAX_RENDERED_PROSE_CHARS - len("TitleNotesThe Goal") - len(filler)
    assert page.count("y" * shown) == 1
    assert "y" * (shown + 1) not in page
    hidden = 2_000 - shown + len("Lastzzz")
    assert page.count("more characters") == 1
    assert f"yyy\n\n… and {hidden} more characters\n\n## Description" in page
    assert _headings(page)[1:5] == ["Bob Task", "Notes", "The Goal", "Description"]


def test_page_hides_headings_past_the_length_limit() -> None:
    task = f"{'x' * MAX_RENDERED_PROSE_CHARS}\n\nNotes:\nabc\n\nThe Goal:"
    page = _page(section_issue(task_type_fields={"bob_task": task}))

    assert f"… and {len('NotesabcThe Goal')} more characters" in page
    assert _headings(page)[1:3] == ["Bob Task", "Description"]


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
