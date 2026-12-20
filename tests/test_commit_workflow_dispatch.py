"""Tests for CommitWorkflow dispatch routing, validation, and properties."""

import json
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

import pytest

from sase.workflows.commit.workflow import CommitWorkflow, RunResult
from tests._commit_workflow_fixtures import (
    no_commit_hooks,  # noqa: F401 (imported for fixture discovery, re-used as fixture arg)
)

_PROVIDER_TARGET = "sase.workflows.commit.workflow.get_vcs_provider"
_PROJECT_NAME_TARGET = "sase.workflows.utils.get_project_from_workspace"


@pytest.fixture(autouse=True)
def _no_commit_hooks(no_commit_hooks):  # type: ignore[no-untyped-def]  # noqa: F811
    yield


@pytest.fixture
def mock_provider() -> MagicMock:
    """Create a mock VCS provider with dispatch methods."""
    provider = MagicMock()
    provider.create_commit.return_value = (True, None)
    provider.create_proposal.return_value = (True, None)
    provider.create_pull_request.return_value = (
        True,
        "https://github.com/org/repo/pull/1",
    )
    return provider


class TestCommitWorkflowDispatch:
    """Verify that CommitWorkflow routes to the correct provider method."""

    @patch(_PROVIDER_TARGET)
    def test_dispatches_create_commit(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {"message": "fix: bug", "files": ["a.py"]}
        wf = CommitWorkflow(payload, "create_commit")

        assert wf.run() == RunResult.OK
        mock_provider.create_commit.assert_called_once_with(payload, ANY)

    @patch(_PROVIDER_TARGET)
    def test_closes_bead_after_successful_commit_tracking(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        events: list[str] = []
        snapshots: list[list[str]] = []
        mock_get.return_value = mock_provider
        mock_provider.create_commit.side_effect = lambda *_args: (
            events.append("dispatch") or (True, "abc123")
        )
        payload = {"message": "fix: bug", "bead_id": "B-123", "bead_action": "close"}
        wf = CommitWorkflow(payload, "create_commit")

        with (
            patch(
                "sase.workflows.commit.workflow.validate_bead_action_before_commit",
                return_value=True,
            ),
            patch(
                "sase.workflows.commit._workflow_tracking.write_result_marker",
                side_effect=lambda *_args, **_kwargs: events.append("marker"),
            ),
            patch(
                "sase.workflows.commit.workflow_publication.run_agent_publication_step",
                side_effect=lambda *_args, **_kwargs: (
                    events.append("publication") or True
                ),
            ),
            patch(
                "sase.workflows.commit._workflow_tracking.append_commits_entry",
                side_effect=lambda *_args, **_kwargs: events.append("append") or "7",
            ),
            patch(
                "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit",
                side_effect=lambda *_args, **_kwargs: events.append("close") or True,
            ) as close_bead,
            patch(
                "sase.workflows.commit._workflow_tracking.checkpoint_save",
                side_effect=lambda cp: (
                    snapshots.append(list(cp.completed_steps)) or None
                ),
            ),
        ):
            assert wf.run() == RunResult.OK

        assert events == [
            "dispatch",
            "marker",
            "publication",
            "append",
            "marker",
            "close",
        ]
        close_bead.assert_called_once()
        assert close_bead.call_args.args[0] is payload
        assert close_bead.call_args.kwargs == {
            "method": "create_commit",
            "strict": True,
        }
        assert "close_bead" in snapshots[-1]

    @patch(_PROJECT_NAME_TARGET, return_value=None)
    @patch(_PROVIDER_TARGET)
    def test_closes_bead_after_successful_pull_request_tracking(
        self,
        mock_get: MagicMock,
        _mock_proj_name: MagicMock,
        mock_provider: MagicMock,
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {
            "name": "feat-branch",
            "message": "feat: add feature",
            "bead_id": "B-123",
            "bead_action": "close",
        }
        wf = CommitWorkflow(payload, "create_pull_request")

        with (
            patch(
                "sase.workflows.commit.workflow.validate_bead_action_before_commit",
                return_value=True,
            ),
            patch(
                "sase.workflows.commit._workflow_tracking.create_patch",
                return_value="proj_feat_1",
            ),
            patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
            patch(
                "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit",
                return_value=True,
            ) as close_bead,
        ):
            assert wf.run() == RunResult.OK

        close_bead.assert_called_once()
        assert close_bead.call_args.args[0] is payload
        assert close_bead.call_args.kwargs == {
            "method": "create_pull_request",
            "strict": True,
        }

    @patch(_PROVIDER_TARGET)
    def test_create_commit_dispatch_message_contains_bead_tag(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {
            "message": "fix: bug",
            "bead_id": "sase-1.2",
            "bead_action": "keep",
        }
        wf = CommitWorkflow(payload, "create_commit")

        assert wf.run() == RunResult.OK
        mock_provider.create_commit.assert_called_once_with(payload, ANY)
        assert payload["message"] == (
            "fix: bug\n\nSASE_BEAD=sase-1.2\nSASE_TYPE=stitch"
        )

    @patch(_PROVIDER_TARGET)
    def test_create_commit_keeps_subject_that_already_mentions_bead_id(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {
            "message": "fix: bug for sase-1.2",
            "bead_id": "sase-1.2",
            "bead_action": "keep",
        }
        wf = CommitWorkflow(payload, "create_commit")

        assert wf.run() == RunResult.OK
        mock_provider.create_commit.assert_called_once_with(payload, ANY)
        assert payload["message"] == (
            "fix: bug for sase-1.2\n\nSASE_BEAD=sase-1.2\nSASE_TYPE=stitch"
        )

    @patch(_PROVIDER_TARGET)
    def test_dispatches_create_proposal(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {"message": "feat: propose new feature"}
        wf = CommitWorkflow(payload, "create_proposal")

        assert wf.run() == RunResult.OK
        mock_provider.create_proposal.assert_called_once_with(payload, ANY)

    @patch(_PROJECT_NAME_TARGET, return_value=None)
    @patch(_PROVIDER_TARGET)
    def test_dispatches_create_pull_request(
        self,
        mock_get: MagicMock,
        mock_proj_name: MagicMock,
        mock_provider: MagicMock,
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {
            "name": "feat-branch",
            "message": "feat: add feature",
            "files": [],
        }
        wf = CommitWorkflow(payload, "create_pull_request")

        assert wf.run() == RunResult.OK
        mock_provider.create_pull_request.assert_called_once_with(payload, ANY)

    @patch(_PROJECT_NAME_TARGET, return_value=None)
    @patch(_PROVIDER_TARGET)
    def test_create_pull_request_dispatch_message_contains_bead_tag(
        self,
        mock_get: MagicMock,
        mock_proj_name: MagicMock,
        mock_provider: MagicMock,
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {
            "name": "feat-branch",
            "message": "feat: add feature",
            "bead_id": "sase-1.2",
            "bead_action": "keep",
        }
        wf = CommitWorkflow(payload, "create_pull_request")

        assert wf.run() == RunResult.OK
        mock_provider.create_pull_request.assert_called_once_with(payload, ANY)
        assert payload["message"] == (
            "feat: add feature\n\nSASE_BEAD=sase-1.2\nSASE_PATCH=feat-branch"
        )

    def test_invalid_method_returns_false(self) -> None:
        wf = CommitWorkflow({"message": "test"}, "invalid_method")
        assert wf.run() == RunResult.FAILED

    @patch(_PROVIDER_TARGET)
    def test_provider_failure_returns_false(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_provider.create_commit.return_value = (False, "git add failed")
        mock_provider.is_sync_in_progress.return_value = False
        mock_provider.get_conflicted_files.return_value = []
        mock_get.return_value = mock_provider
        wf = CommitWorkflow({"message": "test: provider failure"}, "create_commit")

        with patch(
            "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit"
        ) as close_bead:
            assert wf.run() == RunResult.FAILED

        close_bead.assert_not_called()

    @patch(_PROVIDER_TARGET)
    def test_exclude_refused_when_provider_lacks_support(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_provider.supports_commit_excludes.return_value = False
        mock_get.return_value = mock_provider
        payload = {"message": "fix: bug", "exclude": ["a.py"]}
        wf = CommitWorkflow(payload, "create_commit")

        assert wf.run() == RunResult.FAILED
        mock_provider.create_commit.assert_not_called()

    @patch(_PROVIDER_TARGET)
    def test_close_bead_does_not_run_on_conflict(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_provider.create_commit.return_value = (False, "conflict")
        mock_provider.is_sync_in_progress.return_value = True
        mock_provider.get_conflicted_files.return_value = ["a.py"]
        mock_get.return_value = mock_provider
        wf = CommitWorkflow(
            {"message": "fix: bug", "bead_id": "B-123", "bead_action": "keep"},
            "create_commit",
        )

        with patch(
            "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit"
        ) as close_bead:
            assert wf.run() == RunResult.CONFLICT

        close_bead.assert_not_called()


class TestCommitWorkflowValidation:
    """Verify payload validation."""

    def test_non_dict_payload_returns_false(self) -> None:
        wf = CommitWorkflow("not a dict", "create_commit")  # type: ignore[arg-type]
        assert wf.run() == RunResult.FAILED

    def test_missing_message_returns_false(self) -> None:
        wf = CommitWorkflow({"files": ["a.py"]}, "create_commit")
        assert wf.run() == RunResult.FAILED

    def test_missing_message_rejected_for_pull_request(self) -> None:
        """The subject policy rejects a pull request without a message."""
        wf = CommitWorkflow({"name": "feat-x"}, "create_pull_request")
        with patch(_PROJECT_NAME_TARGET, return_value=None):
            with patch(_PROVIDER_TARGET) as mock_get:
                assert wf.run() == RunResult.FAILED
                mock_get.assert_not_called()


class TestCommitWorkflowProperties:
    """Verify workflow metadata."""

    def test_name(self) -> None:
        wf = CommitWorkflow({}, "create_commit")
        assert wf.name == "commit"

    def test_description(self) -> None:
        wf = CommitWorkflow({}, "create_commit")
        assert "VCS" in wf.description


class TestProposalSkipsBeadsAndPlan:
    """Verify that create_proposal skips bead and plan handling."""

    @patch(_PROVIDER_TARGET)
    def test_proposal_skips_handle_beads(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {
            "message": "chore: propose change",
            "bead_id": "b123",
            "bead_action": "keep",
        }
        wf = CommitWorkflow(payload, "create_proposal")

        with (
            patch("sase.workflows.commit.workflow.handle_beads") as mock_beads,
            patch("sase.workflows.commit.workflow.handle_sase_plan") as mock_plan,
            patch(
                "sase.workflows.commit._workflow_tracking.append_commits_entry",
                return_value=None,
            ),
            patch(
                "sase.workflows.commit._workflow_tracking.close_assigned_bead_after_commit"
            ) as close_bead,
        ):
            assert wf.run() == RunResult.OK
            mock_beads.assert_not_called()
            mock_plan.assert_not_called()
            close_bead.assert_not_called()
            mock_provider.create_proposal.assert_called_once_with(payload, ANY)
            assert payload["message"] == "chore: propose change\n\nSASE_BEAD=b123"

    @patch(_PROVIDER_TARGET)
    def test_proposal_records_bead_id_in_result_marker(
        self, mock_get: MagicMock, mock_provider: MagicMock, tmp_path: Path
    ) -> None:
        mock_get.return_value = mock_provider
        mock_provider.create_proposal.return_value = (True, "proposal.diff")
        payload = {
            "message": "chore: propose change",
            "bead_id": "b123",
            "bead_action": "keep",
        }
        wf = CommitWorkflow(payload, "create_proposal")

        with (
            patch.dict("os.environ", {"SASE_ARTIFACTS_DIR": str(tmp_path)}),
            patch(
                "sase.workflows.commit._workflow_tracking.append_commits_entry",
                return_value=None,
            ),
        ):
            assert wf.run() == RunResult.OK

        result = json.loads((tmp_path / "commit_result.json").read_text())
        assert result["bead_id"] == "b123"
        assert result["message"] == "chore: propose change\n\nSASE_BEAD=b123"

    @patch(_PROVIDER_TARGET)
    def test_commit_still_calls_beads_and_plan(
        self, mock_get: MagicMock, mock_provider: MagicMock
    ) -> None:
        mock_get.return_value = mock_provider
        payload = {"message": "fix: bug"}
        wf = CommitWorkflow(payload, "create_commit")

        with (
            patch("sase.workflows.commit.workflow.handle_beads") as mock_beads,
            patch("sase.workflows.commit.workflow.handle_sase_plan") as mock_plan,
            patch(
                "sase.workflows.commit._workflow_tracking.append_commits_entry",
                return_value=None,
            ),
        ):
            assert wf.run() == RunResult.OK
            mock_beads.assert_called_once()
            mock_plan.assert_called_once()


class TestCreatePullRequestValidation:
    """Verify create_pull_request dispatch and Patch creation."""

    @patch(_PROJECT_NAME_TARGET, return_value=None)
    @patch(_PROVIDER_TARGET)
    def test_succeeds_with_none_result_bare_git(
        self,
        mock_get: MagicMock,
        mock_proj_name: MagicMock,
    ) -> None:
        """create_pull_request succeeds when dispatch returns (True, None) (bare_git path)."""
        provider = MagicMock()
        provider.create_pull_request.return_value = (True, None)
        mock_get.return_value = provider
        payload = {"name": "feat-branch", "message": "feat: add feature"}
        wf = CommitWorkflow(payload, "create_pull_request")
        assert wf.run() == RunResult.OK

    @patch(_PROJECT_NAME_TARGET, return_value=None)
    @patch(_PROVIDER_TARGET)
    def test_succeeds_when_dispatch_returns_pr_url(
        self,
        mock_get: MagicMock,
        mock_proj_name: MagicMock,
    ) -> None:
        """create_pull_request succeeds when dispatch returns a PR URL."""
        provider = MagicMock()
        provider.create_pull_request.return_value = (
            True,
            "https://github.com/org/repo/pull/1",
        )
        mock_get.return_value = provider
        payload = {"name": "feat-branch", "message": "feat: add feature"}
        wf = CommitWorkflow(payload, "create_pull_request")
        assert wf.run() == RunResult.OK
