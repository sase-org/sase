"""Attach launches repair or reject inconsistent parent workspace pairs."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.agent_session_attach import (
    AgentSessionAttachError,
    prepare_agent_session_attach_launch,
)
from sase.agent.launch_executor import LaunchExecutionContext
from sase.workspace_provider.registry import record_workspace
from sase.workspace_provider.store import WorkspaceStore
from tests._dynamic_agent_session_attach_helpers import (
    artifact_record,
    patch_attach_snapshot,
)


def _register_workspace_checkout(primary_dir: Path, workspace_num: int) -> str:
    """Record a managed checkout in the workspace registry and return its path."""
    store = WorkspaceStore(str(primary_dir))
    workspace = store.resolve(workspace_num)
    checkout = Path(workspace.checkout_dir.rstrip("/"))
    checkout.mkdir(parents=True, exist_ok=True)
    record_workspace(store, workspace)
    return str(checkout)


def test_agent_session_attach_launch_repairs_a_numbered_directory_missing_its_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The parent's own meta can still record a numbered ``workspace_dir``
    with no ``workspace_num`` (the monitor-claim defect this epic tracks
    separately); the launch must repair the pair via the registry lookup
    rather than leaving the child paired with workspace ``0``."""
    patch_attach_snapshot(
        monkeypatch,
        [artifact_record(name="foo", workspace_dir="/tmp/sase_9", workspace_num=None)],
    )

    with (
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/tmp/sase_primary", None),
        ),
        patch(
            "sase.workspace_provider.resolve_consistent_workspace_pair",
            return_value=("/tmp/sase_9", 9),
        ),
    ):
        context, _ = prepare_agent_session_attach_launch(
            "%i(reviewer, session=foo)\nReview",
            LaunchExecutionContext(
                cl_name="launcher",
                project_file="/tmp/sase.sase",
                project_name="sase",
            ),
            {},
        )

    assert context.workspace_dir == "/tmp/sase_9"
    assert context.workspace_num == 9


def test_agent_session_attach_launch_repairs_a_deferred_running_parent_pairing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [
            artifact_record(
                name="foo",
                workspace_dir="/tmp/sase_9",
                workspace_num=None,
                has_done_marker=False,
            )
        ],
    )

    with (
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/tmp/sase_primary", None),
        ),
        patch(
            "sase.workspace_provider.resolve_consistent_workspace_pair",
            return_value=("/tmp/sase_9", 9),
        ),
    ):
        context, env = prepare_agent_session_attach_launch(
            "%i(reviewer, session=foo)\nReview",
            LaunchExecutionContext(
                cl_name="launcher",
                project_file="/tmp/sase.sase",
                project_name="sase",
            ),
            {},
        )

    assert context.deferred_workspace is True
    assert context.use_preallocated_workspace is False
    assert context.workspace_dir == "/tmp/sase_9"
    assert context.workspace_num == 9
    assert env is not None
    assert env["SASE_AGENT_DEFERRED_TARGET_WORKSPACE_DIR"] == "/tmp/sase_9"
    assert env["SASE_AGENT_DEFERRED_TARGET_WORKSPACE_NUM"] == "9"


def test_agent_session_attach_launch_fails_loudly_when_pairing_is_unresolvable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [artifact_record(name="foo", workspace_dir="/tmp/sase_9", workspace_num=None)],
    )

    with (
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/tmp/sase_primary", None),
        ),
        patch(
            "sase.workspace_provider.resolve_consistent_workspace_pair",
            return_value=None,
        ),
        pytest.raises(AgentSessionAttachError, match="Refusing to launch"),
    ):
        prepare_agent_session_attach_launch(
            "%i(reviewer, session=foo)\nReview",
            LaunchExecutionContext(
                cl_name="launcher",
                project_file="/tmp/sase.sase",
                project_name="sase",
            ),
            {},
        )


def test_agent_session_attach_launch_repairs_a_nested_managed_dir_to_its_owning_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parent's own meta can record a directory nested inside a managed
    checkout -- not just the checkout root -- with no ``workspace_num``; the
    launch must repair via the real registry containment lookup to the
    owning checkout instead of raising ``AgentSessionAttachError`` (plan
    ``202609/monitor_nested_cwd_workspace_resolution.md``)."""
    monkeypatch.setenv("SASE_WORKSPACE_ROOT", str(tmp_path / "managed"))
    primary = tmp_path / "primary"
    primary.mkdir()
    workspace_dir = _register_workspace_checkout(primary, 9)
    nested = Path(workspace_dir) / "sase" / "repos" / "external" / "gh" / "x"
    nested.mkdir(parents=True)

    patch_attach_snapshot(
        monkeypatch,
        [artifact_record(name="foo", workspace_dir=str(nested), workspace_num=None)],
    )

    with patch(
        "sase.running_field.get_workspace_directory_for_num",
        return_value=(str(primary), None),
    ):
        context, _ = prepare_agent_session_attach_launch(
            "%i(reviewer, session=foo)\nReview",
            LaunchExecutionContext(
                cl_name="launcher",
                project_file="/tmp/sase.sase",
                project_name="sase",
            ),
            {},
        )

    assert context.workspace_dir == workspace_dir
    assert context.workspace_num == 9
