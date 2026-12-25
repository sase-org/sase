"""Who may change a typed bead's fields after it is created, and which ones."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from sase.bead.changes.origin import BeadEventOrigin, bead_event_origin
from sase.bead.model import BeadTier, Issue, IssueType
from sase.bead.project import BeadProject
from sase.task_types import mutable_task_type_field_names, validate_task_type_spec
from tests._task_type_section_helpers import (
    SECTION_TASK_TYPE,
    install_section_task_type,
)

_FIELDS = {
    "bob_task": "Old text",
    "agent_instructions": "Run the tests.",
    "sase_block": "model: opus",
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[BeadProject]:
    install_section_task_type(monkeypatch)
    with BeadProject.init(tmp_path) as project:
        yield project


def _create(
    project: BeadProject,
    task_type: str = SECTION_TASK_TYPE,
    fields: dict[str, str] = _FIELDS,
) -> Issue:
    return project.create(
        "Typed task",
        IssueType.TASK,
        size="small",
        task_type=task_type,
        task_type_fields=fields,
    )


@pytest.mark.parametrize("origin", ["bridge", "host"])
@pytest.mark.parametrize(
    "edited",
    [
        {**_FIELDS, "bob_task": "New text"},
        {key: value for key, value in _FIELDS.items() if key != "bob_task"},
        _FIELDS,
    ],
    ids=["changed", "removed", "unchanged"],
)
def test_a_bridge_or_the_host_may_change_a_mutable_field(
    project: BeadProject, origin: BeadEventOrigin, edited: dict[str, str]
) -> None:
    bead = _create(project)

    with bead_event_origin(origin):
        project.update(bead.id, task_type_fields=edited)

    assert project.show(bead.id).task_type_fields == edited


@pytest.mark.parametrize("origin", ["human", "agent"])
def test_people_and_agents_are_refused(
    project: BeadProject, origin: BeadEventOrigin
) -> None:
    bead = _create(project)

    with (
        bead_event_origin(origin),
        pytest.raises(ValueError, match="task_type is immutable"),
    ):
        project.update(bead.id, task_type_fields={**_FIELDS, "bob_task": "New text"})

    assert project.show(bead.id).task_type_fields == _FIELDS


@pytest.mark.parametrize(
    ("edited", "named"),
    [
        ({**_FIELDS, "bob_task": "New", "sase_block": "model: haiku"}, "sase_block"),
        ({"bob_task": "New", "sase_block": "model: opus"}, "agent_instructions"),
        ({**_FIELDS, "bob_task": "New", "mirror_digest": "abc"}, "mirror_digest"),
        ({**_FIELDS, "bob_task": "New", "unknown": "x"}, "unknown"),
        ({"bob_task": "New"}, "agent_instructions, sase_block"),
    ],
    ids=["changed", "missing", "added", "undeclared", "several"],
)
def test_any_other_field_refuses_the_whole_edit(
    project: BeadProject, edited: dict[str, str], named: str
) -> None:
    bead = _create(project)

    with bead_event_origin("host"), pytest.raises(ValueError) as refused:
        project.update_many([bead.id], title="New", task_type_fields=edited)

    assert str(refused.value).endswith(f"does not mark these fields mutable: {named}")
    stored = project.show(bead.id)
    assert (stored.title, stored.task_type_fields) == ("Typed task", _FIELDS)


def test_a_value_the_type_does_not_accept_is_refused(
    project: BeadProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.task_types import get_task_type_registry

    bead = _create(project)
    spec = get_task_type_registry().by_slug[SECTION_TASK_TYPE].spec
    monkeypatch.setitem(spec["fields"][0], "max_length", 5)

    with (
        bead_event_origin("bridge"),
        pytest.raises(ValueError, match="invalid task type fields: bob_task: "),
    ):
        project.update(bead.id, task_type_fields={**_FIELDS, "bob_task": "Too long"})


def test_a_type_that_is_not_installed_has_no_mutable_fields(
    project: BeadProject,
) -> None:
    bead = _create(project, task_type="gone")

    with (
        bead_event_origin("bridge"),
        pytest.raises(ValueError, match="'gone' is not installed here"),
    ):
        project.update(bead.id, task_type_fields={**_FIELDS, "bob_task": "New"})


def test_a_bead_without_a_type_has_no_fields_to_change(project: BeadProject) -> None:
    bead = project.create("Epic", IssueType.PLAN, tier=BeadTier.EPIC)

    with (
        bead_event_origin("host"),
        pytest.raises(ValueError, match="task_type is immutable"),
    ):
        project.update(bead.id, task_type_fields={"bob_task": "New"})


@pytest.mark.parametrize("origin", ["human", "bridge", "host"])
def test_a_flag_bead_keeps_its_own_rule(
    project: BeadProject, origin: BeadEventOrigin
) -> None:
    fields = {
        "key": "new_thing",
        "kind": "rollout",
        "remove_by_date": "2027-01-01",
        "remove_by_release": "9.0.0",
    }
    bead = _create(project, task_type="flag", fields=fields)
    later = {**fields, "remove_by_date": "2027-02-01"}

    with bead_event_origin(origin):
        project.update(bead.id, task_type_fields=later)
        with pytest.raises(ValueError, match="only remove_by_date"):
            project.update(bead.id, task_type_fields={**later, "kind": "other"})

    assert project.show(bead.id).task_type_fields == later


def test_leaving_the_mark_out_keeps_the_digest() -> None:
    field = {"name": "report", "type": "string"}
    spec = {
        "schema_version": 1,
        "task_type": "report",
        "label": "Report",
        "summary": "A report kept current by a plugin.",
        "when_to_use": "Never by hand.",
        "fields": [field],
    }
    unmarked = {**spec, "fields": [{**field, "mutable": False}]}
    marked = {**spec, "fields": [{**field, "mutable": True}]}

    assert validate_task_type_spec(unmarked) == validate_task_type_spec(spec)
    assert mutable_task_type_field_names(unmarked) == frozenset()
    assert mutable_task_type_field_names(marked) == {"report"}
