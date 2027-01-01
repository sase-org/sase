"""Bead attachments carried onto the Agents bead summary."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

import sase.ace.tui.models.agent_associated_plan as plan_model
from sase.ace.tui.models.agent_associated_plan import (
    _plan_free_bead_summary,
    resolve_agent_plan_enrichment,
)
from sase.bead.model import (
    BeadNote,
    BeadNoteAttachment,
    Issue,
    IssueType,
    TaskPlusOneEvidence,
)
from tests._bead_attachment_fixtures import attachment
from tests.ace.tui.models._agent_associated_plan_helpers import write_epic
from tests.ace.tui.widgets._agent_display_helpers import make_agent


@pytest.fixture(autouse=True)
def _clear_plan_caches() -> Iterator[None]:
    plan_model._PLAN_FILE_CACHE.clear()
    plan_model._PLAN_ASSOCIATION_CACHE.clear()
    yield
    plan_model._PLAN_FILE_CACHE.clear()
    plan_model._PLAN_ASSOCIATION_CACHE.clear()


def _note(number: int, *files: BeadNoteAttachment) -> BeadNote:
    return BeadNote(
        id=f"note-{number}",
        timestamp="2026-08-01T14:00:00Z",
        author="bryan",
        text="files",
        attachments=files,
    )


def _issue(
    *notes: BeadNote,
    issue_type: IssueType = IssueType.TASK,
    task_type: str = "",
    issue_id: str = "demo-7",
    evidence: tuple[TaskPlusOneEvidence, ...] = (),
) -> Issue:
    return Issue(
        id=issue_id,
        title="Work",
        issue_type=issue_type,
        parent_id="sase-1" if issue_type is IssueType.PHASE else None,
        task_type=task_type,
        notes=list(notes),
        plus_one_evidence=evidence,
    )


@pytest.mark.parametrize("task_type", ["", "flag"])
def test_the_latest_record_of_each_name_wins(task_type: str) -> None:
    old, new = attachment("a.txt", b"old"), attachment("a.txt", b"new")
    other = attachment("b.txt")
    reported = attachment("b.txt", b"from a +1")
    evidence = TaskPlusOneEvidence(
        timestamp="2026-08-01T15:00:00Z",
        reporter="peer",
        note="same here",
        attachments=(reported,),
    )

    summary = _plan_free_bead_summary(
        _issue(
            _note(1, old, other),
            _note(2, new),
            task_type=task_type,
            evidence=(evidence,),
        )
    )

    assert summary.attachments == (new, reported)


def _phase_agent(tmp_path: Path, **overrides: object):
    values: dict[str, object] = {
        "agent_name": "sase-1.2",
        "epic_bead_id": "sase-1",
        "phase_bead_id": "sase-1.2",
        "epic_plan_ref": "plans/epic.md",
        "sdd_plan_path": "plans/epic.md",
        "plan_committed": True,
        "workspace_dir": str(tmp_path),
    }
    return make_agent(**{**values, **overrides})


def _serve(monkeypatch: pytest.MonkeyPatch, issue: Issue) -> list[str]:
    lookups: list[str] = []

    def lookup(_agent: object, bead_id: str, **_kwargs: object) -> Issue | None:
        lookups.append(bead_id)
        return issue if bead_id == "sase-1.2" else None

    monkeypatch.setattr(plan_model, "_lookup_issue", lookup)
    return lookups


@pytest.mark.parametrize("plan_exists", [True, False])
def test_a_phase_keeps_its_own_files_without_a_readable_plan(
    plan_exists: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if plan_exists:
        write_epic(tmp_path / "plans" / "epic.md")
    image = attachment("image.png")
    _serve(
        monkeypatch,
        _issue(_note(1, image), issue_type=IssueType.PHASE, issue_id="sase-1.2"),
    )

    summary = resolve_agent_plan_enrichment(_phase_agent(tmp_path)).phase_bead

    assert summary is not None
    assert summary.plan_exists is plan_exists
    assert summary.attachments == (image,)


def test_another_beads_files_are_never_borrowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_epic(tmp_path / "plans" / "epic.md")
    _serve(
        monkeypatch,
        _issue(
            _note(1, attachment("image.png")),
            issue_type=IssueType.PHASE,
            issue_id="sase-1.3",
        ),
    )

    summary = resolve_agent_plan_enrichment(_phase_agent(tmp_path)).phase_bead

    assert summary is not None
    assert summary.attachments == ()


def test_a_phase_row_that_skips_the_bead_lookup_still_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_epic(tmp_path / "plans" / "epic.md")
    lookups = _serve(monkeypatch, _issue(issue_type=IssueType.PHASE))
    agent = _phase_agent(
        tmp_path,
        phase_bead_id=None,
        epic_plan_ref=None,
        agent_session_role="phase",
    )

    summary = resolve_agent_plan_enrichment(agent).phase_bead

    assert summary is not None
    assert summary.attachments == ()
    assert lookups == []
