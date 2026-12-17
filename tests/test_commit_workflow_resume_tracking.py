"""Tests for replaying CommitWorkflow.resume() tracking steps."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.workflows.commit.bead_hooks import close_assigned_bead_after_commit
from sase.workflows.commit.workflow import CommitWorkflow, RunResult
from tests._commit_workflow_fixtures import (
    commit_artifacts_dir,  # noqa: F401 (imported for fixture discovery)
    no_commit_hooks,  # noqa: F401 (imported for fixture discovery)
)
from tests._commit_workflow_resume_helpers import (
    PENDING_CLOSE_STEPS,
    PROVIDER_TARGET,
    make_resume_provider,
    save_resume_checkpoint,
)

_BEAD_REPO_ROOT_TARGET = "sase.workflows.commit.bead_hooks.get_repo_root"


def _capture_status(bucket: list[str]) -> object:
    def _print(message: str, *_args: object, **_kwargs: object) -> None:
        bucket.append(str(message))

    return _print


@contextmanager
def _resume_with_real_close(tmp_path: Path, messages: list[str]) -> Iterator[None]:
    """Restore the real post-commit close and capture its teaching text."""
    printer = _capture_status(messages)
    with (
        patch(_BEAD_REPO_ROOT_TARGET, return_value=str(tmp_path)),
        patch.dict("os.environ", {"SASE_ACTIVE_PROJECT_DIR": str(tmp_path)}),
        patch(
            "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit",
            close_assigned_bead_after_commit,
        ),
        patch("sase.workflows.commit._workflow_tracking.print_status", printer),
        patch("sase.workflows.commit.bead_hooks.print_status", printer),
        patch("sase.workflows.commit.workflow_resume.print_status", printer),
    ):
        yield


@pytest.fixture(autouse=True)
def _no_commit_hooks(no_commit_hooks):  # type: ignore[no-untyped-def]  # noqa: F811
    """Keep resume tracking independent of project hooks and shell PATH."""
    yield


@patch(PROVIDER_TARGET)
def test_resume_reaches_close_bead_step(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider

    save_resume_checkpoint(
        cwd=str(tmp_path),
        payload={"message": "fix: bug", "bead_id": "B-123", "bead_action": "close"},
    )

    snapshots: list[list[str]] = []
    with (
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="42",
        ),
        patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
        patch(
            "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit",
            return_value=True,
        ) as close_bead,
        patch(
            "sase.workflows.commit._workflow_tracking.checkpoint_save",
            side_effect=lambda cp: snapshots.append(list(cp.completed_steps)) or None,
        ),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    close_bead.assert_called_once()
    assert close_bead.call_args.kwargs == {"method": "create_commit", "strict": True}
    assert "close_bead" in snapshots[-1]
    assert not (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_skips_completed_close_bead_step(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider

    save_resume_checkpoint(
        cwd=str(tmp_path),
        payload={"message": "fix: bug", "bead_id": "B-123", "bead_action": "close"},
        completed_steps=[
            "dispatch",
            "after_hook",
            "write_result_marker",
            "append_commits_entry",
            "final_result_marker",
            "close_bead",
        ],
        entry_id="42",
    )

    with (
        patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
        patch(
            "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit"
        ) as close_bead,
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    close_bead.assert_not_called()
    assert not (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_after_hook_failure_does_not_finalize_or_duplicate_dispatch(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(tmp_path),
        completed_steps=["dispatch"],
        dispatch_result="abc123",
    )

    with (
        patch(
            "sase.workflows.commit.workflow.run_after_commit_hook",
            return_value=True,
        ) as after_hook,
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="42",
        ),
        patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    provider.finalize_commit.assert_not_called()
    after_hook.assert_called_once_with(str(tmp_path))
    assert not (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_publishes_agent_hood_without_redispatching_primary_commit(
    mock_get: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
) -> None:
    from sase.agents_sync._commit_publication_types import CommitPublicationOutcome

    provider = make_resume_provider(head_subject="fix: bug")
    provider.revision_id.return_value = "a" * 40
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(tmp_path),
        completed_steps=["dispatch", "after_hook", "write_result_marker"],
        dispatch_result="not-a-sha",
        publication_agent="foo--code",
    )

    with (
        patch(
            "sase.agents_sync.commit_publication.publish_committed_agent_hood",
            return_value=CommitPublicationOutcome(published=True),
        ) as publish,
        patch(
            "sase.workflows.commit._workflow_tracking.get_vcs_provider",
            return_value=provider,
        ),
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value=None,
        ),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    provider.finalize_commit.assert_not_called()
    provider.revision_id.assert_called_once_with("HEAD", str(tmp_path))
    publish.assert_called_once_with(
        "foo--code",
        "a" * 40,
        commit_cwd=str(tmp_path),
        artifacts_dir=str(artifacts_dir),
        run_id=None,
    )
    assert not (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_skips_completed_after_hook(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(tmp_path),
        completed_steps=["dispatch", "after_hook"],
        dispatch_result="abc123",
    )

    with (
        patch("sase.workflows.commit.workflow.run_after_commit_hook") as after_hook,
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="42",
        ),
        patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    provider.finalize_commit.assert_not_called()
    after_hook.assert_not_called()


@patch(PROVIDER_TARGET)
def test_resume_skips_already_completed_tracking_steps(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider

    save_resume_checkpoint(
        cwd=str(tmp_path),
        payload={"message": "fix: bug"},
        completed_steps=["dispatch", "write_result_marker"],
        cl_name="feature",
        project_file=str(tmp_path),
        entry_id=None,
    )

    with (
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="7",
        ) as mock_append,
        patch(
            "sase.workflows.commit._workflow_tracking.refresh_deltas_after_commits_change",
            return_value=True,
        ) as mock_refresh,
        patch(
            "sase.workflows.commit._workflow_tracking.write_result_marker"
        ) as mock_marker,
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    # write_result_marker already done → only the final entry-id marker runs.
    assert mock_marker.call_count == 1
    assert mock_marker.call_args.kwargs["commit_cwd"] == str(tmp_path)
    mock_append.assert_called_once()
    mock_refresh.assert_called_once_with(str(tmp_path), "feature", str(tmp_path))


@patch(PROVIDER_TARGET)
def test_resume_close_refuses_stamped_task_without_return_then_succeeds(
    mock_get: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
    stamped_task_registry: object,
) -> None:
    from sase.bead.project import BeadProject
    from tests.test_finalizer_bead_return_helpers import (
        create_stamped_task,
        record_task_return,
    )

    issue_id = create_stamped_task(tmp_path)
    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(tmp_path),
        payload={
            "message": "fix: bug",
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

    messages: list[str] = []
    with _resume_with_real_close(tmp_path, messages):
        assert CommitWorkflow.resume() == RunResult.FAILED

    with BeadProject(tmp_path) as project:
        assert project.show(issue_id).status.value == "in_progress"
    assert any(f"sase bead return {issue_id}" in message for message in messages)
    checkpoint = json.loads((artifacts_dir / "commit_state.json").read_text())
    assert "close_bead" not in checkpoint["completed_steps"]
    provider.finalize_commit.assert_not_called()

    record_task_return(tmp_path, issue_id, no_evidence=True)
    messages.clear()
    with _resume_with_real_close(tmp_path, messages):
        assert CommitWorkflow.resume() == RunResult.OK

    with BeadProject(tmp_path) as project:
        assert project.show(issue_id).status.value == "closed"
    provider.finalize_commit.assert_not_called()
    assert not (artifacts_dir / "commit_state.json").exists()
