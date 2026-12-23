"""Tests for initial_attachments support and binding guards on bead creation."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
from pathlib import Path
from typing import Any

import pytest

from sase.bead.attachments.lifecycle import roster_for_issue
from sase.bead.model import IssueType
from sase.bead.project import BeadProject
from sase.core import _bead_mutation_crud, _bead_mutation_shared, bead_mutation_facade


def _sample_wire(
    *,
    name: str = "shot.png",
    payload: bytes = b"synthetic-png-bytes",
    visibility: str = "public",
) -> dict[str, Any]:
    return {
        "name": name,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
        "mime_type": "image/png",
        "image": {"width": 8, "height": 6},
        "visibility": visibility,
    }


def test_project_create_round_trips_initial_attachments(project: BeadProject) -> None:
    wire = _sample_wire()
    issue = project.create(
        title="Task with imported image",
        issue_type=IssueType.TASK,
        size="small",
        task_type="feature",
        notes="Imported screenshot @attachment:shot.png",
        initial_attachments=[wire],
    )

    assert len(issue.notes) == 1
    roster = roster_for_issue(issue)
    assert "shot.png" in roster
    att = roster["shot.png"]
    assert att.sha256 == wire["sha256"]
    assert att.size_bytes == wire["size_bytes"]
    assert att.mime_type == "image/png"
    assert att.visibility == "public"
    assert att.image == (8, 6)

    rel_beads = str(project.beads_dir.relative_to(project.root_dir))
    reloaded = BeadProject(project.root_dir, beads_dirname=rel_beads)
    fetched = reloaded.show(issue.id)
    fetched_roster = roster_for_issue(fetched)
    assert "shot.png" in fetched_roster
    assert fetched_roster["shot.png"].sha256 == wire["sha256"]
    assert fetched_roster["shot.png"].visibility == "public"


def test_project_create_rejects_invalid_initial_attachment_without_writing(
    project: BeadProject,
) -> None:
    bad_wire = _sample_wire()
    bad_wire["sha256"] = "not-a-valid-sha256"

    with pytest.raises(ValueError):
        project.create(
            title="Invalid attachment create",
            issue_type=IssueType.TASK,
            size="small",
            task_type="feature",
            notes="Broken ref @attachment:shot.png",
            initial_attachments=[bad_wire],
        )

    assert project.list_issues() == []
    jsonl_path = project.beads_dir / "issues.jsonl"
    assert jsonl_path.read_text(encoding="utf-8") == ""


def test_project_create_rejects_initial_attachments_without_note_text(
    project: BeadProject,
) -> None:
    with pytest.raises(ValueError):
        project.create(
            title="Missing initial note text",
            issue_type=IssueType.TASK,
            size="small",
            task_type="feature",
            notes="",
            initial_attachments=[_sample_wire()],
        )

    assert project.list_issues() == []


def test_project_create_empty_or_none_initial_attachments_stays_compatible(
    project: BeadProject,
) -> None:
    first = project.create(
        title="Task without attachments",
        issue_type=IssueType.TASK,
        size="small",
        task_type="feature",
        initial_attachments=None,
    )
    second = project.create(
        title="Task with empty attachment list",
        issue_type=IssueType.TASK,
        size="small",
        task_type="feature",
        initial_attachments=[],
    )

    assert first.notes == []
    assert second.notes == []
    assert roster_for_issue(first) == {}
    assert roster_for_issue(second) == {}


def test_facade_refuses_incompatible_binding_before_bead_create(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[tuple[Any, ...]] = []

    def _fake_optional(name: str) -> Callable[[], object] | None:
        if name == "bead_create_supports_initial_attachments":
            return lambda: False
        if name == "bead_create_wire_schema_version":
            return lambda: 0
        return None

    def _record_create(*args: Any, origin: str) -> dict[str, Any]:
        called.append(args)
        return {"issue": {}}

    def _fake_require(name: str) -> Callable[..., dict[str, Any]]:
        if name == "bead_create":
            return _record_create
        raise AssertionError(f"unexpected binding {name}")

    monkeypatch.setattr(_bead_mutation_crud, "optional_rust_binding", _fake_optional)
    monkeypatch.setattr(_bead_mutation_crud, "require_rust_binding", _fake_require)
    monkeypatch.setattr(_bead_mutation_crud, "guard_bead_store_write", lambda *a: None)

    assert not bead_mutation_facade.bead_create_supports_initial_attachments()

    with pytest.raises(bead_mutation_facade.IncompatibleBeadCreateBindingError):
        bead_mutation_facade.create(
            tmp_path,
            title="Refused create",
            issue_type=IssueType.TASK,
            size="small",
            task_type="feature",
            notes="Attachment @attachment:shot.png",
            initial_attachments=[_sample_wire()],
        )
    assert called == []

    # Missing probe also refuses before touching the store when attachments exist.
    monkeypatch.setattr(_bead_mutation_crud, "optional_rust_binding", lambda _n: None)
    with pytest.raises(bead_mutation_facade.IncompatibleBeadCreateBindingError):
        bead_mutation_facade.create(
            tmp_path,
            title="Refused missing probe",
            issue_type=IssueType.TASK,
            size="small",
            task_type="feature",
            notes="Attachment @attachment:shot.png",
            initial_attachments=[_sample_wire()],
        )
    assert called == []

    # Also verify BeadProject.create enforces the binding guard before writing.
    monkeypatch.setattr(
        bead_mutation_facade,
        "bead_create_supports_initial_attachments",
        lambda: False,
    )
    monkeypatch.setattr(_bead_mutation_crud, "optional_rust_binding", _fake_optional)
    from sase.bead.project import BeadProject

    fake_proj = BeadProject.__new__(BeadProject)
    fake_proj.beads_dir = tmp_path
    with pytest.raises(bead_mutation_facade.IncompatibleBeadCreateBindingError):
        fake_proj.create(
            title="Refused via BeadProject",
            issue_type=IssueType.TASK,
            size="small",
            task_type="feature",
            notes="Attachment @attachment:shot.png",
            initial_attachments=[_sample_wire()],
        )
    assert called == []

    # Omitted/empty attachments stay compatible even against older bindings.
    monkeypatch.setattr(
        _bead_mutation_shared,
        "issue_from_dict",
        lambda wire: wire,
    )
    _, payload = bead_mutation_facade.create(
        tmp_path,
        title="Compatible create",
        issue_type=IssueType.TASK,
        size="small",
        task_type="feature",
        initial_attachments=[],
    )
    assert len(called) == 1
    assert "initial_attachments" not in called[0][1]
    assert payload == {"issue": {}}
