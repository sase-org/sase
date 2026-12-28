"""Tests for CheckCycleRunner check ordering and workspace lookup skipping."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from sase.ace.patch import CommentEntry, Patch
from sase.axe.check_cycles import CheckCycleRunner


def _make_patch(
    name: str = "my_patch",
    *,
    status: str = "Mailed",
    pr_url: str | None = "https://example.test/pull/1",
    comments: list[CommentEntry] | None = None,
    file_path: str = "/tmp/my_project.sase",
) -> Patch:
    return Patch(
        name=name,
        description=name,
        parent=None,
        pr_url=pr_url,
        status=status,
        comments=comments,
        file_path=file_path,
        line_number=1,
    )


def _noop_log(_msg: str, _style: str | None = None) -> None:
    return None


def _runner() -> CheckCycleRunner:
    return CheckCycleRunner(None, _noop_log)


@pytest.mark.parametrize("status", ["WIP", "Draft", "Ready", "Submitted", "Archived"])
def test_comment_checks_non_mailed_skips_workspace_and_pending_checks(
    status: str,
) -> None:
    runner = _runner()
    p = _make_patch(status=status)

    with (
        patch("sase.axe.check_cycles.has_pending_check") as mock_pending,
        patch("sase.axe.check_cycles.get_workspace_directory") as mock_ws,
        patch("sase.axe.check_cycles.start_reviewer_comments_check") as mock_start,
    ):
        updates = runner._start_comment_checks(p)

    assert updates == []
    mock_pending.assert_not_called()
    mock_ws.assert_not_called()
    mock_start.assert_not_called()


def test_comment_checks_pending_check_skips_workspace_lookup() -> None:
    runner = _runner()
    p = _make_patch(status="Mailed")

    with (
        patch("sase.axe.check_cycles.has_pending_check", return_value=True),
        patch("sase.axe.check_cycles.get_workspace_directory") as mock_ws,
        patch("sase.axe.check_cycles.start_reviewer_comments_check") as mock_start,
    ):
        updates = runner._start_comment_checks(p)

    assert updates == []
    mock_ws.assert_not_called()
    mock_start.assert_not_called()


@pytest.mark.parametrize(
    "suffix",
    [None, "260101_120000"],
)
def test_comment_checks_ineligible_comment_entry_skips_workspace_lookup(
    suffix: str | None,
) -> None:
    runner = _runner()
    p = _make_patch(
        status="Mailed",
        comments=[
            CommentEntry(
                reviewer="critique",
                file_path="~/.sase/comments/my_patch.txt",
                suffix=suffix,
            )
        ],
    )

    with (
        patch("sase.axe.check_cycles.has_pending_check", return_value=False),
        patch("sase.axe.check_cycles.get_workspace_directory") as mock_ws,
        patch("sase.axe.check_cycles.start_reviewer_comments_check") as mock_start,
    ):
        updates = runner._start_comment_checks(p)

    assert updates == []
    mock_ws.assert_not_called()
    mock_start.assert_not_called()


@pytest.mark.parametrize(
    "comments",
    [
        None,
        [
            CommentEntry(
                reviewer="critique",
                file_path="~/.sase/comments/my_patch.txt",
                suffix="7d",
            )
        ],
    ],
)
def test_comment_checks_eligible_mailed_looks_up_workspace_last_and_starts(
    comments: list[CommentEntry] | None,
) -> None:
    runner = _runner()
    p = _make_patch(status="Mailed", comments=comments)
    events: list[str] = []

    def fake_pending(_patch: Patch, _check_type: str) -> bool:
        events.append("has_pending_check")
        return False

    def fake_ws(project: str) -> str:
        events.append(f"get_workspace_directory:{project}")
        return "/ws/my_project"

    def fake_start(_patch: Patch, workspace_dir: str, _log: object) -> str:
        events.append(f"start:{workspace_dir}")
        return "Started reviewer_comments check"

    with (
        patch("sase.axe.check_cycles.has_pending_check", side_effect=fake_pending),
        patch("sase.axe.check_cycles.get_workspace_directory", side_effect=fake_ws),
        patch(
            "sase.axe.check_cycles.start_reviewer_comments_check",
            side_effect=fake_start,
        ),
    ):
        updates = runner._start_comment_checks(p)

    assert updates == ["Started reviewer_comments check"]
    assert events == [
        "has_pending_check",
        "get_workspace_directory:my_project",
        "start:/ws/my_project",
    ]


def test_comment_checks_workspace_runtime_error_skips_start() -> None:
    runner = _runner()
    p = _make_patch(status="Mailed")

    with (
        patch("sase.axe.check_cycles.has_pending_check", return_value=False),
        patch(
            "sase.axe.check_cycles.get_workspace_directory",
            side_effect=RuntimeError("no workspace"),
        ),
        patch("sase.axe.check_cycles.start_reviewer_comments_check") as mock_start,
    ):
        updates = runner._start_comment_checks(p)

    assert updates == []
    mock_start.assert_not_called()


def test_run_comment_check_cycle_starts_same_checks_and_looks_up_only_eligible() -> (
    None
):
    runner = _runner()
    patches = [
        _make_patch("wip_patch", status="WIP", file_path="/tmp/proj_wip.sase"),
        _make_patch("ready_patch", status="Ready", file_path="/tmp/proj_ready.sase"),
        _make_patch(
            "mailed_pending", status="Mailed", file_path="/tmp/proj_pending.sase"
        ),
        _make_patch(
            "mailed_existing",
            status="Mailed",
            comments=[
                CommentEntry(
                    reviewer="critique",
                    file_path="~/.sase/comments/mailed_existing.txt",
                    suffix=None,
                )
            ],
            file_path="/tmp/proj_existing.sase",
        ),
        _make_patch(
            "mailed_eligible", status="Mailed", file_path="/tmp/proj_eligible.sase"
        ),
        _make_patch(
            "mailed_recheck",
            status="Mailed",
            comments=[
                CommentEntry(
                    reviewer="critique",
                    file_path="~/.sase/comments/mailed_recheck.txt",
                    suffix="2a",
                )
            ],
            file_path="/tmp/proj_recheck.sase",
        ),
    ]
    ws_calls: list[str] = []
    started: list[str] = []

    def fake_ws(project: str) -> str:
        ws_calls.append(project)
        return f"/ws/{project}"

    def fake_start(p: Patch, _workspace_dir: str, _log: object) -> str:
        started.append(p.name)
        return "Started reviewer_comments check"

    with (
        patch("sase.axe.check_cycles.find_all_patches", return_value=patches),
        patch("sase.axe.check_cycles.is_edit_locked", return_value=False),
        patch("sase.axe.check_cycles.write_cycle_result"),
        patch(
            "sase.axe.check_cycles.has_pending_check",
            side_effect=lambda p, _kind: p.name == "mailed_pending",
        ),
        patch("sase.axe.check_cycles.get_workspace_directory", side_effect=fake_ws),
        patch(
            "sase.axe.check_cycles.start_reviewer_comments_check",
            side_effect=fake_start,
        ),
    ):
        _ts, processed, updates = runner.run_comment_check_cycle()

    assert processed == len(patches)
    assert ws_calls == ["proj_eligible", "proj_recheck"]
    assert started == ["mailed_eligible", "mailed_recheck"]
    assert [u["patch"] for u in updates] == ["mailed_eligible", "mailed_recheck"]


def test_cl_submitted_check_throttled_skips_throttle_update_and_workspace() -> None:
    runner = _runner()
    p = _make_patch(status="Mailed")

    with (
        patch("sase.axe.check_cycles.should_check", return_value=False),
        patch("sase.axe.check_cycles.update_last_checked") as mock_update,
        patch("sase.axe.check_cycles.has_pending_check") as mock_pending,
        patch("sase.axe.check_cycles.get_workspace_directory") as mock_ws,
        patch("sase.axe.check_cycles.start_cl_submitted_check") as mock_start,
    ):
        updates = runner._start_cl_submitted_check(p, bypass_cache=False)

    assert updates == []
    mock_update.assert_not_called()
    mock_pending.assert_not_called()
    mock_ws.assert_not_called()
    mock_start.assert_not_called()


@pytest.mark.parametrize(
    ("pending", "parent_submitted", "pr_url"),
    [
        (True, True, "https://example.test/pull/1"),
        (False, False, "https://example.test/pull/1"),
        (False, True, None),
    ],
)
def test_cl_submitted_check_updates_throttle_but_skips_workspace_when_ineligible(
    pending: bool,
    parent_submitted: bool,
    pr_url: str | None,
) -> None:
    runner = _runner()
    p = _make_patch(status="Mailed", pr_url=pr_url)

    with (
        patch("sase.axe.check_cycles.should_check", return_value=True),
        patch("sase.axe.check_cycles.update_last_checked") as mock_update,
        patch("sase.axe.check_cycles.has_pending_check", return_value=pending),
        patch(
            "sase.axe.check_cycles.is_parent_submitted",
            return_value=parent_submitted,
        ),
        patch("sase.axe.check_cycles.get_workspace_directory") as mock_ws,
        patch("sase.axe.check_cycles.start_cl_submitted_check") as mock_start,
    ):
        updates = runner._start_cl_submitted_check(p, bypass_cache=False)

    assert updates == []
    mock_update.assert_called_once_with(p.name)
    mock_ws.assert_not_called()
    mock_start.assert_not_called()


def test_cl_submitted_check_looks_up_workspace_last_and_starts() -> None:
    runner = _runner()
    p = _make_patch(status="Mailed")
    events: list[str] = []

    def fake_should(_name: str) -> bool:
        events.append("should_check")
        return True

    def fake_update(name: str) -> None:
        events.append(f"update_last_checked:{name}")

    def fake_pending(_patch: Patch, _kind: str) -> bool:
        events.append("has_pending_check")
        return False

    def fake_parent(_patch: Patch) -> bool:
        events.append("is_parent_submitted")
        return True

    def fake_ws(project: str) -> str:
        events.append(f"get_workspace_directory:{project}")
        return "/ws/my_project"

    def fake_start(_patch: Patch, workspace_dir: str | None, _log: object) -> str:
        events.append(f"start:{workspace_dir}")
        return "Started cl_submitted check"

    with (
        patch("sase.axe.check_cycles.should_check", side_effect=fake_should),
        patch("sase.axe.check_cycles.update_last_checked", side_effect=fake_update),
        patch("sase.axe.check_cycles.has_pending_check", side_effect=fake_pending),
        patch("sase.axe.check_cycles.is_parent_submitted", side_effect=fake_parent),
        patch("sase.axe.check_cycles.get_workspace_directory", side_effect=fake_ws),
        patch("sase.axe.check_cycles.start_cl_submitted_check", side_effect=fake_start),
    ):
        updates = runner._start_cl_submitted_check(p, bypass_cache=False)

    assert updates == ["Started cl_submitted check"]
    assert events == [
        "should_check",
        "update_last_checked:my_patch",
        "has_pending_check",
        "is_parent_submitted",
        "get_workspace_directory:my_project",
        "start:/ws/my_project",
    ]


def test_cl_submitted_check_still_starts_when_workspace_lookup_raises() -> None:
    runner = _runner()
    p = _make_patch(status="Mailed")

    with (
        patch("sase.axe.check_cycles.should_check", return_value=True),
        patch("sase.axe.check_cycles.update_last_checked") as mock_update,
        patch("sase.axe.check_cycles.has_pending_check", return_value=False),
        patch("sase.axe.check_cycles.is_parent_submitted", return_value=True),
        patch(
            "sase.axe.check_cycles.get_workspace_directory",
            side_effect=RuntimeError("missing workspace"),
        ),
        patch(
            "sase.axe.check_cycles.start_cl_submitted_check",
            return_value="Started cl_submitted check",
        ) as mock_start,
    ):
        updates = runner._start_cl_submitted_check(p, bypass_cache=False)

    assert updates == ["Started cl_submitted check"]
    mock_update.assert_called_once_with(p.name)
    mock_start.assert_called_once_with(p, None, runner._log)
