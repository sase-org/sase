"""Detached task-bead launch helper tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from sase.bead.task_launch import (
    TaskLaunchBlocked,
    _active_task_launch,
    _build_task_launch_argv,
    _resolve_task_launch_cwd,
    _task_launch_blocked_message,
    _task_launch_blockers,
    active_task_launch_bead_ids,
    is_task_launch_proc,
    submit_task_launch_for_project,
    submit_task_launch_task,
    task_launch_origin_from_gate_source,
)
from sase.workspace_provider.lease import OperationalLease
from sase.workspace_provider.ownership import (
    AccessKind,
    MutationOrigin,
    OperationContext,
)


def _fake_lease(tmp_path: Path, *, claim_pid: int = 4321) -> OperationalLease:
    checkout = tmp_path / "leased"
    checkout.mkdir(exist_ok=True)
    context = OperationContext(
        project="sase",
        access_kind=AccessKind.LEASED_OPERATIONAL,
        mutation_origin=MutationOrigin.MACHINE,
        workspace_num=10,
        checkout_dir=checkout,
        primary_checkout_dir=tmp_path / "primary",
        claim_pid=claim_pid,
        claim_workflow="task-launch",
    )
    return OperationalLease(
        project="sase",
        workflow="task-launch",
        holder="task-launch:sase-42",
        workspace_num=10,
        checkout_dir=checkout,
        project_file=tmp_path / "sase.sase",
        claim_pid=claim_pid,
        cl_name=None,
        context=context,
    )


def test_build_task_launch_argv_carries_optional_feedback() -> None:
    assert _build_task_launch_argv(
        "sase-42",
        feedback="  Keep the compatibility shim.  ",
    ) == [
        "sase",
        "bead",
        "work",
        "sase-42",
        "--yes-to-all",
        "--launch-feedback",
        "Keep the compatibility shim.",
    ]
    assert _build_task_launch_argv("sase-42", yes_to_all=False) == [
        "sase",
        "bead",
        "work",
        "sase-42",
        "--yes",
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("tui", "ace"),
        ("telegram", "telegram"),
        ("auto_resolution", "axe"),
        ("host", "api"),
        (None, "api"),
    ],
)
def test_task_launch_origin_maps_gate_response_sources(
    source: str | None,
    expected: str,
) -> None:
    assert task_launch_origin_from_gate_source(source) == expected


def test_resolve_task_launch_cwd_reuses_canonical_project_resolution(
    tmp_path: Path,
) -> None:
    project_file = tmp_path / "projects" / "sase" / "sase.sase"
    primary = tmp_path / "primary"
    primary.mkdir()

    with patch(
        "sase.running_field.get_workspace_directory",
        return_value=str(primary),
    ) as get_workspace_directory:
        resolved = _resolve_task_launch_cwd(
            None,
            agent_project_file=project_file,
        )

    assert resolved == primary
    get_workspace_directory.assert_called_once_with("sase", 1)


def test_submit_task_launch_task_submits_via_leased_checkout(
    tmp_path: Path,
) -> None:
    task = SimpleNamespace(task_id="k7m2xyz")
    lease = _fake_lease(tmp_path)
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch("sase.bead.task_launch._task_launch_blockers", return_value=[]),
        patch(
            "sase.workspace_provider.lease.acquire_operational_lease",
            return_value=lease,
        ) as acquire,
        patch(
            "sase.workspace_provider.lease.submit_via_lease",
            return_value=task,
        ) as submit_via_lease,
    ):
        submitted = submit_task_launch_task(
            "sase-42",
            project="sase",
            feedback="Focus on rollback.",
            origin="telegram",
        )

    assert submitted is task
    acquire.assert_called_once_with(
        "sase",
        workflow="task-launch",
        holder="task-launch:sase-42",
    )
    request = submit_via_lease.call_args.args[0]
    assert list(request.argv) == [
        "sase",
        "bead",
        "work",
        "sase-42",
        "--yes-to-all",
        "--launch-feedback",
        "Focus on rollback.",
    ]
    assert request.label == "Task launch · sase-42"
    assert request.cwd == str(lease.checkout_dir)
    assert request.origin == "telegram"
    assert request.project == "sase"
    assert request.session_id is None
    assert request.tags == ("task", "launch")
    assert request.proc_id is None
    assert submit_via_lease.call_args.args[1] is lease


@pytest.mark.parametrize("refused", [False, True])
def test_before_submit_gates_the_planned_proc_after_the_lease(
    tmp_path: Path, refused: bool
) -> None:
    proc = SimpleNamespace(proc_id="unused")
    lease = _fake_lease(tmp_path)
    events: list[str] = []
    planned: list[str] = []

    def _acquire(*_args: object, **_kwargs: object) -> OperationalLease:
        events.append("lease")
        return lease

    def _before_submit(proc_id: str) -> None:
        events.append("callback")
        planned.append(proc_id)
        if refused:
            raise ValueError("admission is paused")

    def _submit(*_args: object) -> SimpleNamespace:
        events.append("submit")
        return proc

    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch("sase.bead.task_launch._task_launch_blockers", return_value=[]),
        patch(
            "sase.workspace_provider.lease.acquire_operational_lease",
            side_effect=_acquire,
        ),
        patch("sase.workspace_provider.lease.release_operational_lease") as release,
        patch(
            "sase.workspace_provider.lease.submit_via_lease", side_effect=_submit
        ) as submit_via_lease,
    ):
        if refused:
            with pytest.raises(ValueError, match="admission is paused"):
                submit_task_launch_for_project(
                    "sase", "sase-42", before_submit=_before_submit
                )
        else:
            submitted = submit_task_launch_for_project(
                "sase", "sase-42", before_submit=_before_submit
            )
            assert submitted is proc

    if refused:
        assert events == ["lease", "callback"]
        release.assert_called_once_with(lease)
        return
    assert events == ["lease", "callback", "submit"]
    release.assert_not_called()
    assert [submit_via_lease.call_args.args[0].proc_id] == planned


def test_submit_task_launch_task_deduplicates_active_bead_id(
    tmp_path: Path,
) -> None:
    existing = SimpleNamespace(
        task_id="existing",
        command=["sase", "bead", "work", "sase-42", "--yes-to-all"],
        cwd=str(tmp_path),
        tags=["launch", "task"],
    )
    before_submit = Mock()
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[existing]) as read_tasks,
        patch("sase.workspace_provider.lease.acquire_operational_lease") as acquire,
    ):
        submitted = submit_task_launch_task(
            "sase-42",
            project="sase",
            feedback="New feedback must not duplicate the launch.",
            before_submit=before_submit,
        )

    assert submitted is existing
    before_submit.assert_not_called()
    assert read_tasks.call_args.kwargs == {
        "status": frozenset({"pending", "running", "settling"}),
        "kind": {"command", "detached"},
    }
    acquire.assert_not_called()


def test_task_launch_blocked_message_names_blockers_and_dep_rm() -> None:
    assert _task_launch_blocked_message("sase-42", ["sase-1", "sase-2"]) == (
        "sase-42 waits on sase-1, sase-2: close them first, or remove the "
        "dependency with sase bead dep rm"
    )


def test_task_launch_blockers_returns_active_ids(tmp_path: Path) -> None:
    beads_dir = tmp_path / "beads"
    with (
        patch(
            "sase.bead.store_locator.canonical_beads_dir_for_project",
            return_value=beads_dir,
        ),
        patch(
            "sase.core.bead_read_facade.active_blocker_ids",
            return_value=["sase-1"],
        ) as read,
    ):
        assert _task_launch_blockers("sase", "sase-42") == ["sase-1"]
    read.assert_called_once_with(beads_dir, "sase-42")


def test_task_launch_blockers_treats_missing_targets_as_unblocked(
    tmp_path: Path,
) -> None:
    beads_dir = tmp_path / "beads"
    with (
        patch(
            "sase.bead.store_locator.canonical_beads_dir_for_project",
            return_value=beads_dir,
        ),
        patch(
            "sase.core.bead_read_facade.active_blocker_ids",
            return_value=[],
        ),
    ):
        assert _task_launch_blockers("sase", "sase-42") == []


def test_task_launch_blockers_fail_closed_when_store_is_missing() -> None:
    with patch(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        return_value=None,
    ):
        with pytest.raises(FileNotFoundError, match="bead store is missing"):
            _task_launch_blockers("sase", "sase-42")


def test_submit_task_launch_task_raises_when_blockers_are_active(
    tmp_path: Path,
) -> None:
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch(
            "sase.bead.task_launch._task_launch_blockers",
            return_value=["sase-1"],
        ),
        patch("sase.workspace_provider.lease.acquire_operational_lease") as acquire,
        patch("sase.workspace_provider.lease.submit_via_lease") as submit,
    ):
        with pytest.raises(TaskLaunchBlocked) as excinfo:
            submit_task_launch_task("sase-42", project="sase")

    assert excinfo.value.bead_id == "sase-42"
    assert excinfo.value.blocker_ids == ("sase-1",)
    assert "sase bead dep rm" in str(excinfo.value)
    acquire.assert_not_called()
    submit.assert_not_called()


def test_submit_task_launch_task_submits_when_blockers_are_satisfied(
    tmp_path: Path,
) -> None:
    task = SimpleNamespace(task_id="k7m2xyz")
    lease = _fake_lease(tmp_path)
    with (
        patch("sase.procs.procs_dir", return_value=tmp_path / "tasks"),
        patch("sase.procs.read_procs", return_value=[]),
        patch("sase.bead.task_launch._task_launch_blockers", return_value=[]),
        patch(
            "sase.workspace_provider.lease.acquire_operational_lease",
            return_value=lease,
        ),
        patch(
            "sase.workspace_provider.lease.submit_via_lease",
            return_value=task,
        ) as submit_via_lease,
    ):
        submitted = submit_task_launch_task("sase-42", project="sase")

    assert submitted is task
    submit_via_lease.assert_called_once()


def _task_row(
    task_id: str,
    *,
    status: str = "running",
    kind: str = "command",
    project: str | None = "sase",
    command: list[str] | None = None,
    tags: list[str] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        task_id=task_id,
        status=status,
        kind=kind,
        project=project,
        command=command or ["sase", "bead", "work", "sase-42", "--yes-to-all"],
        tags=tags or ["task", "launch"],
    )


def test_active_task_launch_bead_ids_returns_active_task_bead_launches() -> None:
    rows = [
        _task_row("active-1", command=["sase", "bead", "work", "sase-42"]),
        _task_row("active-2", command=["sase", "bead", "work", "sase-99"]),
        _task_row("terminal", status="success"),
        _task_row("command-kind", kind="command"),
        _task_row("untagged", tags=["launch"]),
        _task_row("other-command", command=["sase", "agent", "run", "sase-77"]),
        _task_row(
            "epic-plan",
            command=["sase", "bead", "work", "plans/epic.md", "--yes-to-all"],
            tags=["epic", "launch"],
        ),
    ]

    def read_tasks(*, status: frozenset[str], kind: set[str]) -> list[SimpleNamespace]:
        assert status == frozenset({"pending", "running", "settling"})
        assert kind == {"command", "detached"}
        return [row for row in rows if row.status in status and row.kind in kind]

    with patch("sase.procs.read_procs", side_effect=read_tasks):
        assert active_task_launch_bead_ids() == frozenset({"sase-42", "sase-99"})


def test_active_task_launch_returns_newest_matching_active_row() -> None:
    newest = _task_row("newest", command=["sase", "bead", "work", "sase-42"])
    older = _task_row("older", command=["sase", "bead", "work", "sase-42"])
    other = _task_row("other", command=["sase", "bead", "work", "sase-99"])

    with patch("sase.procs.read_procs", return_value=[other, newest, older]):
        assert _active_task_launch("sase-42") is newest


def test_is_task_launch_proc_checks_project_tags_and_exact_bead() -> None:
    row = _task_row("p1", project="sase", command=["sase", "bead", "work", "sase-42"])
    assert is_task_launch_proc(row, project="sase", bead_id="sase-42") is True
    assert is_task_launch_proc(row, project="other", bead_id="sase-42") is False
    assert is_task_launch_proc(row, project="sase", bead_id="sase-420") is False


def test_submit_task_launch_for_project_passes_project_through() -> None:
    task = SimpleNamespace(task_id="submitted")
    with patch(
        "sase.bead.task_launch.submit_task_launch_task", return_value=task
    ) as submit:
        result = submit_task_launch_for_project(
            "sase",
            "sase-42",
            feedback="Focus the fix",
            origin="ace",
        )

    assert result is task
    submit.assert_called_once_with(
        "sase-42",
        project="sase",
        feedback="Focus the fix",
        origin="ace",
        before_submit=None,
    )
