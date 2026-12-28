"""Durable preservation refusals quarantine a workspace slot."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_executor_types import LaunchExecutionContext
from sase.agent.launch_executor_workspace import spawn_slot_with_workspace_retry
from sase.axe.runner_workspace import (
    prepare_workspace,
    prepare_workspace_with_reclone,
)
from sase.axe.runner_workspace_errors import WorkspacePreparationError
from sase.axe.runner_workspace_protection import prepare_launch_workspace_repos
from sase.core.agent_launch_wire import LaunchFanoutSlotWire
from sase.notifications.store import load_notifications
from sase.running_field import (
    WorkspaceClaimError,
    claim_next_axe_workspace,
    get_first_available_workspace,
)
from sase.vcs_provider import VCS_DEFAULT_REVISION
from sase.workspace_provider import _snapshot_capture_payload as payload_module
from sase.workspace_provider import (
    _snapshot_capture_payload_objects as payload_objects_module,
)
from sase.workspace_provider.slot_refusal import (
    _DIRTY_PATHS_LIMIT,
    _SLOT_REFUSAL_SENDER,
    _active_refusal,
    bounded_dirty_paths,
    clear_refusal,
    format_actionable_message,
    list_refusals,
    raise_if_workspace_quarantined,
    record_slot_refusal,
    skip_workspace_nums_for_project,
)
from tests.workspace_provider.test_rescue._helpers import (
    git,
    init_repo,
    redirect_state,
)


WORKSPACE_NUM = 10
PROJECT = "demo"


def _isolate_git(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_NAMESPACE",
    ):
        monkeypatch.delenv(key, raising=False)


def _sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, list[tuple[object, ...]]]:
    _isolate_git(monkeypatch)
    return redirect_state(tmp_path, monkeypatch)


def _project_file(tmp_path: Path, name: str = PROJECT) -> Path:
    path = tmp_path / f"{name}.sase"
    path.write_text("# Test Project\n\nNAME: Demo\nSTATUS: Ready\n", encoding="utf-8")
    return path


def _dirty_nested(path: Path) -> Path:
    init_repo(path)
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(path, "add", "--", "tracked.txt")
    git(path, "commit", "-m", "base")
    (path / "tracked.txt").write_text("dirty-working\n", encoding="utf-8")
    (path / "untracked.bin").write_bytes(b"x" * 200)
    return path


def _workspace_with_dirty_nested(tmp_path: Path) -> tuple[Path, Path]:
    workspace = tmp_path / "workspace"
    nested = _dirty_nested(workspace / "sase" / "repos" / "linked" / "plugin")
    return workspace, nested


def _configure_launch(monkeypatch: pytest.MonkeyPatch, workspace: Path) -> None:
    monkeypatch.setattr(
        "sase.axe.runner_workspace_protection.protect_unpushed_sidecar_commits",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.sdd._paths.get_primary_workspace_dir", lambda *_args: str(workspace)
    )
    monkeypatch.setattr(
        "sase.sdd._store_records.is_materialized_record", lambda _r: False
    )
    monkeypatch.setattr(
        "sase.sdd._store_records.read_sdd_store_record", lambda _p: None
    )
    monkeypatch.setattr("sase.sdd.store.auto_connect_sdd_store", lambda *_args: False)
    monkeypatch.setattr(
        "sase.sdd.store.ensure_workspace_sdd_clone", lambda *_a, **_k: None
    )


def _refusal_notifications() -> list[object]:
    return [
        note for note in load_notifications() if note.sender == _SLOT_REFUSAL_SENDER
    ]


def test_record_slot_refusal_notifies_once_and_skips_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sandbox(tmp_path, monkeypatch)
    nested = _dirty_nested(tmp_path / "nested")
    first = record_slot_refusal(
        project=PROJECT,
        workspace_num=WORKSPACE_NUM,
        nested_repo=nested,
        reason="cap exceeded",
    )
    second = record_slot_refusal(
        project=PROJECT,
        workspace_num=WORKSPACE_NUM,
        nested_repo=nested,
        reason="cap exceeded again",
    )
    assert first == second
    assert first.reason == "cap exceeded"
    notes = _refusal_notifications()
    assert len(notes) == 1
    assert "quarantined" in notes[0].notes[0]
    assert f"repair -C {WORKSPACE_NUM} -p {PROJECT}" in notes[0].notes[0]


def test_skip_list_and_pin_fail_fast_while_nested_is_dirty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sandbox(tmp_path, monkeypatch)
    nested = _dirty_nested(tmp_path / "nested")
    record_slot_refusal(
        project=PROJECT,
        workspace_num=WORKSPACE_NUM,
        nested_repo=nested,
        reason="cap exceeded",
        notify=False,
    )
    project_file = _project_file(tmp_path)
    assert skip_workspace_nums_for_project(PROJECT) == frozenset({WORKSPACE_NUM})
    assert get_first_available_workspace(str(project_file)) == 11
    with pytest.raises(WorkspaceClaimError, match="quarantined") as exc_info:
        raise_if_workspace_quarantined(PROJECT, WORKSPACE_NUM)
    assert exc_info.value.workspace_num == WORKSPACE_NUM
    raise_if_workspace_quarantined(PROJECT, 11)


def test_claim_next_forwards_quarantined_slots_to_allocator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sandbox(tmp_path, monkeypatch)
    nested = _dirty_nested(tmp_path / "nested")
    record_slot_refusal(
        project=PROJECT,
        workspace_num=WORKSPACE_NUM,
        nested_repo=nested,
        reason="cap exceeded",
        notify=False,
    )
    project_file = _project_file(tmp_path)
    forwarded: list[tuple[int, ...]] = []
    import sase.running_field._claim as claim_mod

    real = claim_mod.allocate_and_claim_workspace_from_content

    def capture(
        content: str,
        min_workspace: int,
        max_workspace: int,
        request: object,
    ) -> object:
        forwarded.append(tuple(request.skip_workspaces))
        return real(content, min_workspace, max_workspace, request)

    monkeypatch.setattr(claim_mod, "allocate_and_claim_workspace_from_content", capture)
    claim_next_axe_workspace(str(project_file), "spy-demo", 12345, cl_name="demo")
    assert forwarded == [(WORKSPACE_NUM,)]


def test_auto_clear_when_nested_repo_is_clean_or_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sandbox(tmp_path, monkeypatch)
    nested = _dirty_nested(tmp_path / "nested")
    record_slot_refusal(
        project=PROJECT,
        workspace_num=WORKSPACE_NUM,
        nested_repo=nested,
        reason="cap exceeded",
        notify=False,
    )
    git(nested, "checkout", "--", ".")
    git(nested, "clean", "-fd")
    assert _active_refusal(PROJECT, WORKSPACE_NUM) is None
    assert skip_workspace_nums_for_project(PROJECT) == frozenset()

    gone = tmp_path / "gone-nested"
    record_slot_refusal(
        project=PROJECT,
        workspace_num=11,
        nested_repo=gone,
        reason="cap exceeded",
        notify=False,
        dirty_paths=("tracked.txt",),
    )
    assert _active_refusal(PROJECT, 11) is None


def test_bounded_dirty_paths_cap_and_clean_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sandbox(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    init_repo(repo)
    assert bounded_dirty_paths(repo) == ()
    for index in range(_DIRTY_PATHS_LIMIT + 5):
        (repo / f"dirty-{index}.txt").write_text("x\n", encoding="utf-8")
    listed = bounded_dirty_paths(repo)
    assert listed is not None
    assert len(listed) == _DIRTY_PATHS_LIMIT


def test_preservation_refusal_quarantines_slot_and_second_launch_skips_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sandbox(tmp_path, monkeypatch)
    workspace, nested = _workspace_with_dirty_nested(tmp_path)
    _configure_launch(monkeypatch, workspace)
    monkeypatch.setattr(payload_objects_module, "SNAPSHOT_MAX_BYTES", 16)
    project_file = _project_file(tmp_path)

    with pytest.raises(WorkspacePreparationError) as first:
        prepare_launch_workspace_repos(str(workspace), WORKSPACE_NUM, project=PROJECT)
    assert first.value.step == "sidecar-protection"
    assert first.value.reclone_eligible is False
    message = str(first.value)
    assert "quarantined" in message
    assert str(nested.resolve()) in message
    assert f"repair -C {WORKSPACE_NUM} -p {PROJECT}" in message
    assert nested.is_dir()

    with pytest.raises(WorkspacePreparationError):
        prepare_launch_workspace_repos(str(workspace), WORKSPACE_NUM, project=PROJECT)
    notes = _refusal_notifications()
    assert len(notes) == 1
    standing = list_refusals(PROJECT)
    assert len(standing) == 1
    assert standing[0].workspace_num == WORKSPACE_NUM
    assert skip_workspace_nums_for_project(PROJECT) == frozenset({WORKSPACE_NUM})
    assert get_first_available_workspace(str(project_file)) == 11

    spawned: list[object] = []
    with pytest.raises(WorkspaceClaimError, match="quarantined"):
        spawn_slot_with_workspace_retry(
            slot=LaunchFanoutSlotWire(
                prompt="do work", launch_kind="single", slot_index=0
            ),
            context=LaunchExecutionContext(
                cl_name="change",
                project_file=str(project_file),
                project_name=PROJECT,
                workspace_num=WORKSPACE_NUM,
                workspace_dir=str(workspace),
                use_preallocated_workspace=True,
            ),
            workflow_name="run",
            timestamp="ts",
            extra_env=None,
            local_macros_file=None,
            spawn=lambda request: spawned.append(request),
        )
    assert spawned == []

    git(nested, "checkout", "--", ".")
    git(nested, "clean", "-fd")
    monkeypatch.setattr(payload_objects_module, "SNAPSHOT_MAX_BYTES", 16)
    prepare_launch_workspace_repos(str(workspace), WORKSPACE_NUM, project=PROJECT)
    assert list_refusals(PROJECT) == []
    assert skip_workspace_nums_for_project(PROJECT) == frozenset()


def test_manual_clear_unquarantines_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sandbox(tmp_path, monkeypatch)
    nested = _dirty_nested(tmp_path / "nested")
    record = record_slot_refusal(
        project=PROJECT,
        workspace_num=WORKSPACE_NUM,
        nested_repo=nested,
        reason="cap exceeded",
        notify=False,
    )
    assert "Force-clear" in format_actionable_message(record)
    removed = clear_refusal(PROJECT, WORKSPACE_NUM)
    assert removed is not None
    assert skip_workspace_nums_for_project(PROJECT) == frozenset()
    assert clear_refusal(PROJECT, WORKSPACE_NUM) is None


MAIN_PROJECT_KEY = "gh_acme__widgets"
MAIN_PROJECT_LABEL = "widgets"


def _main_project_file(home: Path) -> Path:
    """Write a spec whose storage key differs from its display name."""
    project_dir = home / "projects" / MAIN_PROJECT_KEY
    project_dir.mkdir(parents=True)
    path = project_dir / f"{MAIN_PROJECT_KEY}.sase"
    path.write_text(
        f"PROJECT_NAME: {MAIN_PROJECT_LABEL}\nWORKSPACE_DIR: {home}\n",
        encoding="utf-8",
    )
    return path


def _dirty_main_checkout(tmp_path: Path) -> Path:
    origin = tmp_path / "origin"
    init_repo(origin)
    (origin / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(origin, "add", "--", "tracked.txt")
    git(origin, "commit", "-m", "base")
    checkout = tmp_path / "widgets_10"
    git(tmp_path, "clone", "-q", str(origin), str(checkout))
    git(checkout, "config", "user.email", "test@test.com")
    git(checkout, "config", "user.name", "Test")
    (checkout / "tracked.txt").write_text("dirty\n", encoding="utf-8")
    (checkout / "untracked.bin").write_bytes(b"x" * 200)
    return checkout


def _clean(checkout: Path) -> None:
    git(checkout, "checkout", "--", ".")
    git(checkout, "clean", "-fd")


def _prepare_main(
    checkout: Path,
    project_file: Path,
    *,
    prepare: Callable[..., None] = prepare_workspace,
    workspace_num: int = WORKSPACE_NUM,
) -> None:
    prepare_workspace_with_reclone(
        prepare,
        workspace_dir=str(checkout),
        workspace_num=workspace_num,
        cl_name="change",
        update_target=VCS_DEFAULT_REVISION,
        project_basename=MAIN_PROJECT_KEY,
        project_file=str(project_file),
    )


def _fail_first_pass(checkout: Path) -> Callable[..., None]:
    """Return a prepare that asks for re-creation once, then runs for real."""
    calls: list[object] = []

    def prepare(*args: Any, **kwargs: Any) -> None:
        calls.append(args)
        if len(calls) == 1:
            raise WorkspacePreparationError(
                "worktree is still dirty",
                step="verify",
                workspace_dir=str(checkout),
                reclone_eligible=True,
            )
        prepare_workspace(*args, **kwargs)

    return prepare


def test_main_checkout_refusal_skips_slot_until_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = _sandbox(tmp_path, monkeypatch)
    project_file = _main_project_file(home)
    checkout = _dirty_main_checkout(tmp_path)
    monkeypatch.setattr(payload_objects_module, "SNAPSHOT_MAX_BYTES", 16)

    for _ in range(2):
        with pytest.raises(WorkspacePreparationError) as refused:
            _prepare_main(checkout, project_file)
        assert refused.value.step == "clean"
        assert refused.value.reclone_eligible is False
    assert (checkout / "tracked.txt").read_text(encoding="utf-8") == "dirty\n"
    assert (checkout / "untracked.bin").read_bytes() == b"x" * 200

    (record,) = list_refusals()
    assert (record.project, record.workspace_num) == (MAIN_PROJECT_KEY, WORKSPACE_NUM)
    assert record.nested_repo == str(checkout.resolve())
    assert set(record.dirty_paths) == {"tracked.txt", "untracked.bin"}
    (note,) = _refusal_notifications()
    message = note.notes[0]
    assert f"in project {MAIN_PROJECT_LABEL} is quarantined" in message
    assert f"repair -C {WORKSPACE_NUM} -p {MAIN_PROJECT_LABEL}" in message
    assert MAIN_PROJECT_KEY not in message

    assert get_first_available_workspace(str(project_file)) == 11
    assert claim_next_axe_workspace(str(project_file), "ace(run)-x", 12345) == 11

    # The pin check must find the record even when the launch carries a label.
    with pytest.raises(WorkspaceClaimError, match="quarantined"):
        _launch_pinned(checkout, project_file)

    _clean(checkout)
    assert len(_launch_pinned(checkout, project_file)) == 1
    assert get_first_available_workspace(str(project_file)) == WORKSPACE_NUM
    _prepare_main(checkout, project_file)
    assert list_refusals() == []


def _launch_pinned(checkout: Path, project_file: Path) -> list[object]:
    spawned: list[object] = []
    spawn_slot_with_workspace_retry(
        slot=LaunchFanoutSlotWire(prompt="do work", launch_kind="single", slot_index=0),
        context=LaunchExecutionContext(
            cl_name="change",
            project_file=str(project_file),
            project_name=MAIN_PROJECT_LABEL,
            workspace_num=WORKSPACE_NUM,
            workspace_dir=str(checkout),
            use_preallocated_workspace=True,
        ),
        workflow_name="run",
        timestamp="ts",
        extra_env=None,
        local_macros_file=None,
        spawn=lambda request: spawned.append(request),
    )
    return spawned


def test_main_checkout_with_nested_repository_content_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = _sandbox(tmp_path, monkeypatch)
    project_file = _main_project_file(home)
    checkout = _dirty_main_checkout(tmp_path)
    init_repo(checkout / "vendor")

    with pytest.raises(WorkspacePreparationError, match="nested repository content"):
        _prepare_main(checkout, project_file)
    (record,) = list_refusals(MAIN_PROJECT_KEY)
    assert record.nested_repo == str(checkout.resolve())


def test_main_checkout_refusal_on_second_preparation_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = _sandbox(tmp_path, monkeypatch)
    project_file = _main_project_file(home)
    checkout = _dirty_main_checkout(tmp_path)
    monkeypatch.setattr(payload_objects_module, "SNAPSHOT_MAX_BYTES", 16)
    monkeypatch.setattr(
        "sase.workspace_provider.utils.recreate_managed_workspace",
        lambda *_args, **_kwargs: str(checkout),
    )

    with pytest.raises(WorkspacePreparationError) as refused:
        _prepare_main(checkout, project_file, prepare=_fail_first_pass(checkout))
    assert refused.value.step == "clean"
    assert len(list_refusals(MAIN_PROJECT_KEY)) == 1
    assert len(_refusal_notifications()) == 1


def test_main_checkout_refusal_before_recreation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = _sandbox(tmp_path, monkeypatch)
    project_file = _main_project_file(home)
    checkout = _dirty_main_checkout(tmp_path)
    monkeypatch.setattr(payload_objects_module, "SNAPSHOT_MAX_BYTES", 16)

    with pytest.raises(WorkspacePreparationError, match="refusing to re-create") as exc:
        _prepare_main(checkout, project_file, prepare=_fail_first_pass(checkout))
    assert exc.value.step == "reclone"
    assert (checkout / "tracked.txt").read_text(encoding="utf-8") == "dirty\n"
    assert len(list_refusals(MAIN_PROJECT_KEY)) == 1
    assert len(_refusal_notifications()) == 1


def test_nested_failure_before_recreation_does_not_refuse_main_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = _sandbox(tmp_path, monkeypatch)
    project_file = _main_project_file(home)
    checkout = _dirty_main_checkout(tmp_path)
    _clean(checkout)
    _dirty_nested(checkout / "sase" / "repos" / "linked" / "plugin")
    monkeypatch.setattr(payload_objects_module, "SNAPSHOT_MAX_BYTES", 16)

    with pytest.raises(RuntimeError, match="verified nested preservation"):
        _prepare_main(checkout, project_file, prepare=_fail_first_pass(checkout))
    assert list_refusals() == []


@pytest.mark.parametrize("before_recreation", [False, True])
def test_temporary_snapshot_error_leaves_slot_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before_recreation: bool
) -> None:
    home, _ = _sandbox(tmp_path, monkeypatch)
    project_file = _main_project_file(home)
    checkout = _dirty_main_checkout(tmp_path)

    def disk_full(*_args: object, **_kwargs: object) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(payload_module, "write_pack", disk_full)
    prepare = _fail_first_pass(checkout) if before_recreation else prepare_workspace
    with pytest.raises(RuntimeError, match="no space left on device"):
        _prepare_main(checkout, project_file, prepare=prepare)
    assert (checkout / "tracked.txt").read_text(encoding="utf-8") == "dirty\n"
    assert list_refusals() == []
    assert get_first_available_workspace(str(project_file)) == WORKSPACE_NUM


def test_failed_fetch_leaves_slot_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = _sandbox(tmp_path, monkeypatch)
    project_file = _main_project_file(home)
    checkout = _dirty_main_checkout(tmp_path)
    (tmp_path / "origin").rename(tmp_path / "moved-origin")

    with pytest.raises(WorkspacePreparationError) as failed:
        _prepare_main(checkout, project_file)
    assert failed.value.step == "fetch"
    assert list_refusals() == []


def test_primary_checkout_is_never_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = _sandbox(tmp_path, monkeypatch)
    project_file = _main_project_file(home)
    checkout = _dirty_main_checkout(tmp_path)
    monkeypatch.setattr(payload_objects_module, "SNAPSHOT_MAX_BYTES", 16)

    with pytest.raises(WorkspacePreparationError, match="cap"):
        _prepare_main(checkout, project_file, workspace_num=1)
    assert list_refusals() == []
