"""Checkpoint-resume close refusals for stamped return-required tasks."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.bead.project import BeadProject
from sase.core.finalizer_wire import FinalizerAttemptWire, FinalizerDiagnosticWire
from sase.finalizers.commit_checkpoint_recovery import resume_owned_pending_checkpoint
from sase.finalizers.commit_declaration import repository_decision_id
from sase.finalizers.commit_dispatch_followup import (
    rescue_landed_commit_after_bounds_failure,
)
from sase.finalizers.commit_dispatch_types import peek_attempt
from sase.finalizers.commit_types import (
    BuiltinCommitFinalizerError,
    StitchCommandResult,
)
from sase.finalizers.executor import FinalizerExecutionContext
from sase.finalizers.ledger import InstanceLedger
from sase.llm_provider.commit_finalizer_types import DirtyRepo
from sase.llm_provider.types import InvokeResult
from sase.workflows.commit.bead_hooks import close_assigned_bead_after_commit
from sase.workflows.commit.workflow import CommitWorkflow, RunResult
from tests._commit_workflow_resume_helpers import (
    PENDING_CLOSE_STEPS,
    PROVIDER_TARGET,
    make_resume_provider,
    save_resume_checkpoint,
)
from tests.test_finalizer_bead_return_helpers import (
    create_stamped_task,
    record_task_return,
)

_BEAD_REPO_ROOT_TARGET = "sase.workflows.commit.bead_hooks.get_repo_root"
_COMMIT_MESSAGE = "fix: bug"
_OWNED_PUBLICATION_STEPS = [
    *PENDING_CLOSE_STEPS,
    "publish_prompt_archive",
    "publish_agent_hood",
    "drain_artifact_link_outbox",
]


def _repo(path: Path) -> DirtyRepo:
    return DirtyRepo(
        name="main",
        path=str(path),
        changed_files=("src/app.py",),
        kind="main",
    )


def _capture_status(bucket: list[str]) -> object:
    def _print(message: str, *_args: object, **_kwargs: object) -> None:
        bucket.append(str(message))

    return _print


@contextmanager
def _primary_close_env(repo: Path, messages: list[str]) -> Iterator[None]:
    printer = _capture_status(messages)
    with (
        patch(_BEAD_REPO_ROOT_TARGET, return_value=str(repo)),
        patch.dict("os.environ", {"SASE_ACTIVE_PROJECT_DIR": str(repo)}),
        patch(
            "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit",
            close_assigned_bead_after_commit,
        ),
        patch("sase.workflows.commit._workflow_tracking.print_status", printer),
        patch("sase.workflows.commit.bead_hooks.print_status", printer),
        patch("sase.workflows.commit.workflow_resume.print_status", printer),
    ):
        yield


def test_checkpoint_resume_close_refusal_is_stitch_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamped_task_registry: object,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    issue_id = create_stamped_task(repo)
    save_resume_checkpoint(
        cwd=str(repo),
        payload={
            "message": _COMMIT_MESSAGE,
            "bead_id": issue_id,
            "bead_action": "close",
        },
        completed_steps=list(_OWNED_PUBLICATION_STEPS),
        commit_sha="c" * 40,
        commit_tree="d" * 40,
        dispatch_result="c" * 40,
        entry_id="42",
        pushed=True,
        operation_id="op-close-1",
        run_id="run-1",
        publication_agent="agent-1",
    )
    dirty = _repo(repo)
    provider = make_resume_provider(head_subject=_COMMIT_MESSAGE)
    messages: list[str] = []
    ledger = InstanceLedger(instance_id="commit", max_attempts=2)
    context = FinalizerExecutionContext(
        artifacts_dir=str(artifacts),
        plan_digest="sha256:test",
        run_id="run-1",
        agent_id="agent-1",
        assigned_bead_id=issue_id,
    )
    decisions = {
        repository_decision_id(dirty): {
            "action": "commit",
            "message": _COMMIT_MESSAGE,
            "bead_action": "close",
        }
    }

    def resume_runner(
        _repo_arg: DirtyRepo,
        _context: FinalizerExecutionContext,
        *,
        bead_action: str | None = None,
        **_kwargs: object,
    ) -> StitchCommandResult:
        del bead_action
        result = CommitWorkflow.resume()
        return StitchCommandResult(
            returncode=0 if result is RunResult.OK else 1,
            stderr="\n".join(messages),
        )

    with (
        patch(PROVIDER_TARGET, return_value=provider),
        _primary_close_env(repo, messages),
    ):
        with pytest.raises(BuiltinCommitFinalizerError) as exc_info:
            resume_owned_pending_checkpoint(
                (dirty,),
                decisions=decisions,
                artifacts=artifacts,
                context=context,
                instance_id="commit",
                resume_runner=resume_runner,
                ledger=ledger,
                current_result=InvokeResult(content="done"),
                repository_decision_id=repository_decision_id,
                peek_attempt=peek_attempt,
            )

    assert exc_info.value.code == "stitch_failed"
    assert exc_info.value.result.status == "failed"
    assert any(
        attempt.status == "failed" and attempt.diagnostic_code == "stitch_failed"
        for attempt in exc_info.value.result.attempts
    )
    assert f"sase bead return {issue_id}" in str(exc_info.value)
    assert not any(item.kind == "commit_sha" for item in exc_info.value.result.evidence)
    with BeadProject(repo) as project:
        assert project.show(issue_id).status.value == "in_progress"
    checkpoint = json.loads((artifacts / "commit_state.json").read_text())
    assert "close_bead" not in checkpoint["completed_steps"]
    provider.finalize_commit.assert_not_called()

    record_task_return(repo, issue_id, no_evidence=True)
    messages.clear()
    with (
        patch(PROVIDER_TARGET, return_value=provider),
        _primary_close_env(repo, messages),
    ):
        attempt_id, attempts, evidence = resume_owned_pending_checkpoint(
            (dirty,),
            decisions=decisions,
            artifacts=artifacts,
            context=context,
            instance_id="commit",
            resume_runner=resume_runner,
            ledger=ledger,
            current_result=InvokeResult(content="done"),
            repository_decision_id=repository_decision_id,
            peek_attempt=peek_attempt,
        )

    assert attempt_id == 2
    assert attempts[0].status == "success"
    assert any(
        item.kind == "commit_sha" and item.value == "c" * 40 for item in evidence
    )
    with BeadProject(repo) as project:
        assert project.show(issue_id).status.value == "closed"
    provider.finalize_commit.assert_not_called()
    assert not (artifacts / "commit_state.json").exists()


def test_marker_rescue_cannot_claim_open_stamped_task(
    tmp_path: Path,
    stamped_task_registry: object,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    issue_id = create_stamped_task(repo)
    dirty = _repo(repo)
    (artifacts / "commit_results.json").write_text(
        json.dumps(
            [
                {
                    "cwd": str(repo),
                    "result": "c" * 40,
                    "commit_sha": "c" * 40,
                    "commit_tree": "d" * 40,
                }
            ]
        ),
        encoding="utf-8",
    )
    attempts = [FinalizerAttemptWire(attempt=1, status="failed")]
    diagnostics: list[FinalizerDiagnosticWire] = []
    with pytest.raises(BuiltinCommitFinalizerError) as exc_info:
        rescue_landed_commit_after_bounds_failure(
            StitchCommandResult(returncode=-9, timed_out=True, stderr="killed"),
            repo=dirty,
            before_markers=[],
            artifacts=artifacts,
            instance_id="commit",
            attempt_id=1,
            attempts=attempts,
            evidence=[],
            diagnostics=diagnostics,
            current_result=InvokeResult(content="done"),
            bead_action="close",
            assigned_bead_id=issue_id,
        )

    assert exc_info.value.code == "stitch_timeout_bead_not_closed"
    assert f"assigned bead {issue_id} is in_progress, not closed" in str(exc_info.value)
    with BeadProject(repo) as project:
        assert project.show(issue_id).status.value == "in_progress"


def test_stale_positive_preflight_still_fails_store_close_on_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamped_task_registry: object,
) -> None:
    from sase.workflows.commit.bead_hooks import BeadCloseFacts

    repo = tmp_path / "repo"
    repo.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    issue_id = create_stamped_task(repo)
    save_resume_checkpoint(
        cwd=str(repo),
        payload={
            "message": _COMMIT_MESSAGE,
            "bead_id": issue_id,
            "bead_action": "close",
        },
        completed_steps=list(PENDING_CLOSE_STEPS),
        commit_sha="c" * 40,
        commit_tree="d" * 40,
        dispatch_result="c" * 40,
        entry_id="42",
        pushed=True,
        operation_id="op-close-1",
        run_id="run-1",
    )
    provider = make_resume_provider(head_subject=_COMMIT_MESSAGE)
    messages: list[str] = []

    def stale_positive_facts(_bead_id: str, _cwd: str) -> BeadCloseFacts:
        return BeadCloseFacts("in_progress", True, True)

    with (
        patch(PROVIDER_TARGET, return_value=provider),
        patch(
            "sase.workflows.commit.bead_hooks.bead_close_facts",
            stale_positive_facts,
        ),
        _primary_close_env(repo, messages),
    ):
        assert CommitWorkflow.resume() == RunResult.FAILED

    assert any(
        f"Explicit close failed for bead {issue_id}" in message for message in messages
    )
    with BeadProject(repo) as project:
        assert project.show(issue_id).status.value == "in_progress"
    checkpoint = json.loads((artifacts / "commit_state.json").read_text())
    assert "close_bead" not in checkpoint["completed_steps"]
    provider.finalize_commit.assert_not_called()
