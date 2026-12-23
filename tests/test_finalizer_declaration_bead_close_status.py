"""Submit-time live bead status for primary-repository close."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.finalizers.commit_declaration import load_accepted_commit_declaration
from sase.finalizers.declaration import (
    FINAL_CONTEXT_HOST_FILENAME,
    FINAL_SUBMISSION_FILENAME,
    FinalizerDeclarationError,
    final_submission_is_current,
    publish_final_context,
    submit_final_manifest,
)
from sase.llm_provider.commit_finalizer_types import DirtyRepo, DirtyState
from sase.workflows.commit.bead_hooks import BeadCloseFacts

from .finalizer_declaration_channel_test_helpers import (
    attempt_records,
    prepare_dirty_declaration,
    valid_manifest,
)
from .test_finalizer_bead_return_helpers import (
    create_stamped_task,
    record_task_return,
)


def _close_manifest(publication, *, bead_status: str | None = None) -> dict:
    manifest = valid_manifest(publication)
    decision = manifest["payloads"][0]["payload"]["repositories"][0]
    decision["bead_action"] = "close"
    if bead_status is not None:
        decision["bead_status"] = bead_status
    return manifest


def _patch_facts(monkeypatch: pytest.MonkeyPatch, value: str, calls: list) -> None:
    def reader(bead_id: str, cwd: str) -> BeadCloseFacts:
        calls.append((bead_id, cwd))
        return BeadCloseFacts(value, False, False)

    monkeypatch.setattr(
        "sase.finalizers.declaration_manifest_commit._assigned_bead_close_facts",
        reader,
    )


def test_close_accepted_when_live_status_in_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()
    repo_id = publication.context.obligations[0].obligation_id
    assert publication.context.assigned_bead is not None
    assert publication.context.assigned_bead.primary_repo_obligation_id == repo_id

    calls: list = []
    _patch_facts(monkeypatch, "in_progress", calls)

    submit_final_manifest(_close_manifest(publication))

    assert calls == [("sase-zq.1", str(tmp_path))]


def test_close_accepted_when_live_status_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-17d.1")
    publication = publish_final_context()

    calls: list = []
    _patch_facts(monkeypatch, "closed", calls)

    submit_final_manifest(_close_manifest(publication))

    assert calls == [("sase-17d.1", str(tmp_path))]


def test_close_refused_when_live_status_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()

    calls: list = []
    _patch_facts(monkeypatch, "other", calls)

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(_close_manifest(publication))

    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "close_ineligible_status" in str(exc_info.value)
    assert calls == [("sase-zq.1", str(tmp_path))]
    records = attempt_records(tmp_path)
    assert records[-1]["accepted"] is False


def test_close_refused_when_live_status_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()

    calls: list = []
    _patch_facts(monkeypatch, "unreadable", calls)

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(_close_manifest(publication))

    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "unreadable_bead_status" in str(exc_info.value)
    assert records_last_refused(tmp_path)


def test_close_refused_when_status_reader_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()

    calls: list = []

    def boom(bead_id: str, cwd: str) -> BeadCloseFacts:
        calls.append((bead_id, cwd))
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "sase.finalizers.declaration_manifest_commit._assigned_bead_close_facts",
        boom,
    )

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(_close_manifest(publication))

    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "unreadable_bead_status" in str(exc_info.value)
    assert calls == [("sase-zq.1", str(tmp_path))]
    assert records_last_refused(tmp_path)


def records_last_refused(root: Path) -> bool:
    records = attempt_records(root)
    return records[-1]["accepted"] is False


def test_host_fact_wins_over_agent_authored_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()

    calls: list = []
    _patch_facts(monkeypatch, "other", calls)
    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(_close_manifest(publication, bead_status="closed"))
    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "close_ineligible_status" in str(exc_info.value)

    _patch_facts(monkeypatch, "unreadable", calls)
    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(_close_manifest(publication, bead_status="closed"))
    assert "unreadable_bead_status" in str(exc_info.value)

    calls.clear()
    _patch_facts(monkeypatch, "in_progress", calls)
    submit_final_manifest(_close_manifest(publication, bead_status="unreadable"))
    assert calls == [("sase-zq.1", str(tmp_path))]


def test_keep_never_calls_status_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()
    manifest = valid_manifest(publication)
    manifest["payloads"][0]["payload"]["repositories"][0]["bead_action"] = "keep"

    calls: list = []

    def fail_reader(bead_id: str, cwd: str) -> BeadCloseFacts:
        calls.append((bead_id, cwd))
        raise AssertionError("status helper must not be called for keep")

    monkeypatch.setattr(
        "sase.finalizers.declaration_manifest_commit._assigned_bead_close_facts",
        fail_reader,
    )

    submit_final_manifest(manifest)

    assert calls == []


def test_close_without_assigned_bead_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    publication = publish_final_context()
    manifest = valid_manifest(publication)
    manifest["payloads"][0]["payload"]["repositories"][0]["bead_action"] = "close"

    calls: list = []
    _patch_facts(monkeypatch, "in_progress", calls)

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(manifest)

    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "close_without_assigned_bead" in str(exc_info.value)
    assert calls == []


def test_close_on_non_primary_refused_without_status_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = tmp_path / "linked"
    linked.mkdir()
    dirty = DirtyState(
        project_dir=str(tmp_path),
        repos=(
            DirtyRepo(
                name="main",
                path=str(tmp_path),
                changed_files=("src/app.py",),
                kind="main",
            ),
            DirtyRepo(
                name="tooling",
                path=str(linked),
                changed_files=("tool.py",),
                kind="sibling",
            ),
        ),
        details="dirty",
    )
    prepare_dirty_declaration(monkeypatch, tmp_path, collect=lambda _root: dirty)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()
    assert publication.context.assigned_bead is not None
    primary_id = publication.context.assigned_bead.primary_repo_obligation_id

    manifest = valid_manifest(publication)
    repositories = manifest["payloads"][0]["payload"]["repositories"]
    assert len(repositories) == 2
    for decision in repositories:
        decision["message"] = "fix(final): submit declaration"
        if decision["repo_id"] == primary_id:
            decision["bead_action"] = "keep"
        else:
            decision["bead_action"] = "close"

    calls: list = []

    def fail_reader(bead_id: str, cwd: str) -> BeadCloseFacts:
        calls.append((bead_id, cwd))
        raise AssertionError("status helper must not be called for linked close")

    monkeypatch.setattr(
        "sase.finalizers.declaration_manifest_commit._assigned_bead_close_facts",
        fail_reader,
    )

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(manifest)

    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "close_requires_primary_repository" in str(exc_info.value)
    assert calls == []


def test_missing_primary_host_record_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()
    (tmp_path / FINAL_CONTEXT_HOST_FILENAME).unlink()

    calls: list = []
    _patch_facts(monkeypatch, "in_progress", calls)

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(_close_manifest(publication))

    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "unreadable_bead_status" in str(exc_info.value)
    assert calls == []


def test_accepted_close_reloads_with_live_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()

    calls: list = []
    _patch_facts(monkeypatch, "in_progress", calls)
    submit_final_manifest(_close_manifest(publication))

    assert final_submission_is_current() is True
    _envelope, _context, _host_records, _deferrals = load_accepted_commit_declaration(
        str(tmp_path)
    )

    _patch_facts(monkeypatch, "closed", calls)
    assert final_submission_is_current() is True
    load_accepted_commit_declaration(str(tmp_path))

    _patch_facts(monkeypatch, "other", calls)
    with pytest.raises(FinalizerDeclarationError) as exc_info:
        load_accepted_commit_declaration(str(tmp_path))
    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "close_ineligible_status" in str(exc_info.value)


def test_stamped_task_submit_refuses_then_accepts_reason_return(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamped_task_registry,
) -> None:
    issue_id = create_stamped_task(tmp_path)
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", issue_id)
    publication = publish_final_context()
    manifest = _close_manifest(publication)

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(manifest)

    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "close_requires_return" in str(exc_info.value)
    assert f"sase bead return {issue_id}" in str(exc_info.value)
    assert attempt_records(tmp_path)[-1]["accepted"] is False
    assert not (tmp_path / FINAL_SUBMISSION_FILENAME).exists()

    # The context is intentionally reused: the host reads fresh bead facts at
    # submit time after this mutation.
    record_task_return(tmp_path, issue_id, no_evidence=True)
    submit_final_manifest(manifest)
    assert attempt_records(tmp_path)[-1]["accepted"] is True


def test_submit_refuses_a_close_that_lacks_a_required_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()
    facts = {"answer_present": False}
    monkeypatch.setattr(
        "sase.finalizers.declaration_manifest_commit._assigned_bead_close_facts",
        lambda _bead_id, _cwd: BeadCloseFacts(
            "in_progress", True, True, answer_required=True, **facts
        ),
    )
    manifest = _close_manifest(publication)

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(manifest)
    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "cannot done-close sase-zq.1 without an answer" in str(exc_info.value)

    facts["answer_present"] = True
    submit_final_manifest(manifest)
    assert attempt_records(tmp_path)[-1]["accepted"] is True


def test_stamped_task_submit_rejects_injected_return_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()
    manifest = _close_manifest(publication)
    decision = manifest["payloads"][0]["payload"]["repositories"][0]
    decision["return_required"] = False
    decision["return_present"] = True

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(manifest)

    assert exc_info.value.code == "commit_decision_unknown_key"
    assert "return_present" in str(exc_info.value)
    assert records_last_refused(tmp_path)


def test_stamped_task_submit_refuses_unreadable_live_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamped_task_registry,
) -> None:
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", "sase-missing.1")
    publication = publish_final_context()

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(_close_manifest(publication))

    assert exc_info.value.code == "commit_bead_action_invalid"
    assert "unreadable_bead_status" in str(exc_info.value)
    assert records_last_refused(tmp_path)


def test_unstamped_task_close_stays_compatible(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamped_task_registry,
) -> None:
    from sase.bead.model import IssueType
    from sase.bead.project import BeadProject
    from tests.test_bead._task_close_fixture import PLAIN_SLUG

    with BeadProject.init(tmp_path):
        pass
    with BeadProject(tmp_path) as project:
        issue = project.create(
            "Legacy task",
            IssueType.TASK,
            task_type=PLAIN_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Confirm unstamped task close behavior remains compatible.",
        )
        project.update(issue.id, status="in_progress")
    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_BEAD_ID", issue.id)
    publication = publish_final_context()

    submit_final_manifest(_close_manifest(publication))

    assert attempt_records(tmp_path)[-1]["accepted"] is True


def test_clean_no_payload_turn_does_not_read_assigned_bead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .finalizer_declaration_channel_test_helpers import clean_state

    prepare_dirty_declaration(
        monkeypatch,
        tmp_path,
        collect=lambda _root: clean_state(tmp_path),
    )
    monkeypatch.setenv("SASE_BEAD_ID", "sase-zq.1")
    publication = publish_final_context()
    assert not publication.context.obligations

    def fail_reader(_bead_id: str, _cwd: str) -> BeadCloseFacts:
        raise AssertionError("a no-payload turn must not read bead close facts")

    monkeypatch.setattr(
        "sase.finalizers.declaration_manifest_commit._assigned_bead_close_facts",
        fail_reader,
    )
    submit_final_manifest(publication.payload["manifest_template"])
    assert attempt_records(tmp_path)[-1]["accepted"] is True
