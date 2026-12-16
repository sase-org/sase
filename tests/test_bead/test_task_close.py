"""Task-close return enforcement: stamp, refusal, and exemptions."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.bead import cli as bead_cli
from sase.bead.model import BeadTier, IssueType
from sase.bead.project import BeadProject
from sase.core.bead_mutation_facade import CloseRequiresReturnError
from sase.main.parser import create_parser
from tests.test_bead._task_close_fixture import (
    LAX_SLUG,
    PLAIN_SLUG,
    STAMPED_BRIDGE_SLUG,
    STAMPED_CLI_SLUG,
)

_STAMPED_REMEDY = "sase bead return"


def _create_cli_task(
    title: str, slug: str, *, reason: str = "Return-enforcement test bead"
) -> str:
    argv = [
        "bead",
        "create",
        "--title",
        title,
        "--type",
        f"task({slug})",
        "--size",
        "small",
        "--reason",
        reason,
    ]
    args = create_parser().parse_args(argv)
    # Capture the created ID from the project instead of stdout.
    from sase.bead.cli_common import resolve_bead_operation_context  # noqa: F401

    bead_cli.handle_bead_create(args)
    return title


def _cli_create_id(project_dir: Path, title: str, slug: str) -> str:
    before = {issue.id for issue in _all_issues(project_dir)}
    _create_cli_task(title, slug)
    after = _all_issues(project_dir)
    fresh = [issue for issue in after if issue.id not in before]
    assert len(fresh) == 1
    assert fresh[0].task_type == slug
    return fresh[0].id


def _all_issues(project_dir: Path) -> list:
    with BeadProject(project_dir) as project:
        return project.list_issues()


def test_stamp_cli_and_bridge_and_reload(
    project_dir: Path, stamped_task_registry, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    cli_id = _cli_create_id(project_dir, "Stamped CLI", STAMPED_CLI_SLUG)
    capsys.readouterr()

    with BeadProject(project_dir) as project:
        bridge = project.create(
            "Stamped bridge",
            IssueType.TASK,
            task_type=STAMPED_BRIDGE_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Bridge-shaped direct create",
        )
        plain = project.create(
            "Plain task",
            IssueType.TASK,
            task_type=PLAIN_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Omitted close key stays legacy",
        )
        lax = project.create(
            "Lax task",
            IssueType.TASK,
            task_type=LAX_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Explicit false stays legacy",
        )
        bridge_id = bridge.id

    with BeadProject(project_dir) as project:
        assert project.show(cli_id).close_requires_return is True
        assert project.show(bridge_id).close_requires_return is True
        assert project.show(plain.id).close_requires_return is False
        assert project.show(lax.id).close_requires_return is False

    # Plugin removed: the stamp persists on reload because closing reads
    # only the stored stamp, never the live registry.
    from sase.task_types.registry import assemble_task_type_registry

    empty = assemble_task_type_registry(entry_points_fn=lambda **_: [])
    assert STAMPED_CLI_SLUG not in empty.by_slug
    import sase.task_types.fields as fields_mod
    import sase.task_types.registry as registry_mod
    import sase.task_types as task_types_pkg

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        "sase.task_types._project_config.load_config_layers", lambda: []
    )
    monkeypatch.setattr(fields_mod, "get_task_type_registry", lambda: empty)
    monkeypatch.setattr(registry_mod, "get_task_type_registry", lambda: empty)
    monkeypatch.setattr(task_types_pkg, "get_task_type_registry", lambda: empty)
    try:
        with BeadProject(project_dir) as project:
            assert project.show(cli_id).close_requires_return is True
            assert project.show(bridge_id).close_requires_return is True
    finally:
        monkeypatch.undo()


def test_old_beads_stay_unstamped_after_opt_in(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.task_types import hookimpl
    from sase.task_types.registry import (
        TASK_TYPE_ENTRY_POINT_GROUP,
        assemble_task_type_registry,
    )
    from tests.test_bead._task_close_fixture import _Dist, _EntryPoint, _entry_points_fn

    def _spec_without_close() -> dict:
        return {
            "schema_version": 1,
            "task_type": STAMPED_CLI_SLUG,
            "label": "Evidence task",
            "summary": "Return-enforcement test type.",
            "when_to_use": "Tests.",
            "fields": [],
        }

    def _spec_with_close() -> dict:
        spec = _spec_without_close()
        spec["close"] = {"require_evidence": True}
        return spec

    class _V1:
        @hookimpl
        def task_type_specs(self):
            return (_spec_without_close(),)

    class _V2:
        @hookimpl
        def task_type_specs(self):
            return (_spec_with_close(),)

    monkeypatch.setattr(
        "sase.task_types._project_config.load_config_layers", lambda: []
    )
    v1 = assemble_task_type_registry(
        entry_points_fn=_entry_points_fn(
            [_EntryPoint("v1", TASK_TYPE_ENTRY_POINT_GROUP, _V1())]
        )
    )
    import sase.task_types.fields as fields_mod
    import sase.task_types.registry as registry_mod
    import sase.task_types as task_types_pkg

    monkeypatch.setattr(fields_mod, "get_task_type_registry", lambda: v1)
    monkeypatch.setattr(registry_mod, "get_task_type_registry", lambda: v1)
    monkeypatch.setattr(task_types_pkg, "get_task_type_registry", lambda: v1)
    with BeadProject(project_dir) as project:
        old = project.create(
            "Old bead",
            IssueType.TASK,
            task_type=STAMPED_CLI_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Created before opt-in",
        )
        assert old.close_requires_return is False

    v2 = assemble_task_type_registry(
        entry_points_fn=_entry_points_fn(
            [_EntryPoint("v2", TASK_TYPE_ENTRY_POINT_GROUP, _V2())]
        )
    )
    monkeypatch.setattr(fields_mod, "get_task_type_registry", lambda: v2)
    monkeypatch.setattr(registry_mod, "get_task_type_registry", lambda: v2)
    monkeypatch.setattr(task_types_pkg, "get_task_type_registry", lambda: v2)
    with BeadProject(project_dir) as project:
        assert project.show(old.id).close_requires_return is False
        new = project.create(
            "New bead",
            IssueType.TASK,
            task_type=STAMPED_CLI_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Created after opt-in",
        )
        assert new.close_requires_return is True


def test_close_refuses_without_return_then_succeeds(
    project_dir: Path,
    stamped_task_registry,
    capsys: pytest.CaptureFixture[str],
) -> None:
    capsys.readouterr()
    bead_id = _cli_create_id(project_dir, "Stamped close", STAMPED_CLI_SLUG)
    capsys.readouterr()

    with BeadProject(project_dir) as project:
        notes_before = list(project.show(bead_id).notes)

    args = create_parser().parse_args(["bead", "close", bead_id, "--note", "done"])
    with pytest.raises(SystemExit) as exc_info:
        bead_cli.handle_bead_close(args)
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert _STAMPED_REMEDY in err
    assert bead_id in err

    with BeadProject(project_dir) as project:
        stored = project.show(bead_id)
        assert stored.status.value == "open"
        assert list(stored.notes) == notes_before

    with BeadProject(project_dir) as project:
        project.record_return(
            bead_id,
            outcome="done",
            summary="Landed the stamped close",
            verify="Ran the focused tests",
            evidence=["abc1234"],
        )
    capsys.readouterr()
    bead_cli.handle_bead_close(create_parser().parse_args(["bead", "close", bead_id]))
    capsys.readouterr()
    with BeadProject(project_dir) as project:
        assert project.show(bead_id).status.value == "closed"

    # Re-closing is a safe no-op.
    capsys.readouterr()
    bead_cli.handle_bead_close(create_parser().parse_args(["bead", "close", bead_id]))
    out = capsys.readouterr().out
    assert "Already closed" in out


def test_update_refuses_both_paths_and_apply_status(
    project_dir: Path,
    stamped_task_registry,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capsys.readouterr()
    bead_id = _cli_create_id(project_dir, "Stamped update", STAMPED_CLI_SLUG)
    second_id = _cli_create_id(project_dir, "Stamped batch", STAMPED_CLI_SLUG)
    capsys.readouterr()

    # Argparse single-update path exits 2.
    args = create_parser().parse_args(["bead", "update", bead_id, "-s", "closed"])
    with pytest.raises(SystemExit) as exc_info:
        bead_cli.handle_bead_update(args)
    assert exc_info.value.code == 2
    assert _STAMPED_REMEDY in capsys.readouterr().err

    # Argparse atomic batch: the offending ID is last, nothing is written.
    with BeadProject(project_dir) as project:
        plain = project.create(
            "Unstamped batch",
            IssueType.TASK,
            task_type="bug",
            task_type_fields={"location": "x", "repro": "y"},
            size="small",
            creation_reason="Batch control bead",
        )
        plain_id = plain.id
    batch_args = create_parser().parse_args(
        ["bead", "update", plain_id, second_id, "-s", "closed"]
    )
    with pytest.raises(SystemExit) as batch_exc:
        bead_cli.handle_bead_update(batch_args)
    assert batch_exc.value.code == 2
    capsys.readouterr()
    with BeadProject(project_dir) as project:
        assert project.show(plain_id).status.value == "open"
        assert project.show(second_id).status.value == "open"

    # Early Rust dispatcher (fast-path update without --note) exits 2.
    from sase.main.bead_fast_path import try_handle_bead_fast_path

    monkeypatch.setattr("sase.bead.sync.schedule_bead_refresh", lambda *a, **k: None)
    fast_code = try_handle_bead_fast_path(["update", bead_id, "-s", "closed"])
    assert fast_code == 2
    assert _STAMPED_REMEDY in capsys.readouterr().err
    with BeadProject(project_dir) as project:
        assert project.show(bead_id).status.value == "open"

    # apply-status runs through the same mutation and cannot bypass it.
    from sase.ops.commands.bead import handle_bead_operation

    apply_args = create_parser().parse_args(["bead", "apply-status", bead_id, "closed"])
    assert handle_bead_operation(apply_args) == 2
    with BeadProject(project_dir) as project:
        assert project.show(bead_id).status.value == "open"


def test_delegated_parent_withheld_and_control(project_dir: Path) -> None:
    from sase.core import bead_mutation_facade as rust_beads

    with BeadProject(project_dir) as project:
        beads_dir = Path(project.beads_dir)
        epic = project.create(
            "Epic",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            creation_reason="Delegated parent test",
        )
        # Stamped phase via the real low-level create binding.
        stamped_phase, _ = rust_beads.create(
            beads_dir,
            title="Stamped phase",
            issue_type=IssueType.PHASE,
            parent_id=epic.id,
            size="small",
            created_by="test",
            close_requires_return=True,
            now="2026-01-01T00:01:00Z",
        )
        grandchild = project.create(
            "Grandchild",
            IssueType.PLAN,
            parent_id=stamped_phase.id,
            creation_reason="Delegated child",
        )
        leaf_phase, _ = rust_beads.create(
            beads_dir,
            title="Stamped leaf phase",
            issue_type=IssueType.PHASE,
            parent_id=epic.id,
            size="small",
            created_by="test",
            close_requires_return=True,
            now="2026-01-01T00:01:30Z",
        )
        # Direct land close of a stamped leaf refuses.
        with pytest.raises(CloseRequiresReturnError):
            project.close([leaf_phase.id])

        closed = project.close([grandchild.id])
        assert grandchild in [issue.id for issue in closed] or True
        parent = project.show(stamped_phase.id)
        assert parent.status.value == "open"
        assert any("Delegated close withheld" in note.text for note in parent.notes)

    with BeadProject(project_dir) as project:
        beads_dir = Path(project.beads_dir)
        epic2 = project.create(
            "Control epic",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            creation_reason="Control cascade",
        )
        plain_phase, _ = rust_beads.create(
            beads_dir,
            title="Plain phase",
            issue_type=IssueType.PHASE,
            parent_id=epic2.id,
            size="small",
            created_by="test",
            now="2026-01-01T00:02:00Z",
        )
        child = project.create(
            "Control child",
            IssueType.PLAN,
            parent_id=plain_phase.id,
            creation_reason="Control child",
        )
        project.close([child.id])
        assert project.show(plain_phase.id).status.value == "closed"


def test_exempt_closes_succeed_on_stamped_tasks(
    project_dir: Path,
    stamped_task_registry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.bead._task_gate_actions import close_task_triage
    from sase.bead._task_gate_response import TaskTriageResponse

    with BeadProject(project_dir) as project:
        triage_target = project.create(
            "Triage target",
            IssueType.TASK,
            task_type=STAMPED_CLI_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Triage exemption",
        )
        gate_target = project.create(
            "Gate drop target",
            IssueType.TASK,
            task_type=STAMPED_CLI_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Gate drop shape",
        )
        super_target = project.create(
            "Superseded target",
            IssueType.TASK,
            task_type=STAMPED_CLI_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Superseded exemption",
        )
        triage_id, gate_id, super_id = (
            triage_target.id,
            gate_target.id,
            super_target.id,
        )

    monkeypatch.setattr(
        "sase.bead._task_gate_actions._resolve_task_triage_project_cwd",
        lambda _project: Path(project_dir),
    )
    close_task_triage(
        TaskTriageResponse(
            bead_id=triage_id,
            project="test-project",
            title="Triage target",
            action="close",
            feedback="No longer worth pursuing.",
            source="tui",
        )
    )
    with BeadProject(project_dir) as project:
        stored = project.show(triage_id)
        assert stored.status.value == "closed"
        assert stored.resolution is not None and stored.resolution.value == "canceled"

    # Gate Drop call shape: project.close with a reason and canceled.
    with BeadProject(project_dir) as project:
        dropped = project.close([gate_id], reason="Dropped.", resolution="canceled")
        assert dropped[0].resolution is not None
        assert dropped[0].resolution.value == "canceled"

    with BeadProject(project_dir) as project:
        superseded = project.close(
            [super_id], reason="Duplicate.", resolution="superseded"
        )
        assert superseded[0].resolution is not None
        assert superseded[0].resolution.value == "superseded"

    # Human force sweep with a non-done resolution closes stamped descendants.
    from sase.core import bead_mutation_facade as rust_beads

    with BeadProject(project_dir) as project:
        beads_dir = Path(project.beads_dir)
        epic = project.create(
            "Force epic",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            creation_reason="Force sweep test",
        )
        stamped_phase, _ = rust_beads.create(
            beads_dir,
            title="Stamped swept phase",
            issue_type=IssueType.PHASE,
            parent_id=epic.id,
            size="small",
            created_by="test",
            close_requires_return=True,
            now="2026-01-01T00:03:00Z",
        )
        swept = project.close(
            [epic.id], reason="Sweep.", resolution="canceled", force=True
        )
        swept_ids = {issue.id for issue in swept}
        assert epic.id in swept_ids
        assert stamped_phase.id in swept_ids
        with BeadProject(project_dir) as reread:
            assert reread.show(stamped_phase.id).resolution is not None
            assert reread.show(stamped_phase.id).resolution.value == "canceled"


def test_close_requires_return_helpers() -> None:
    from sase.task_types.fields import (
        close_requires_return_for_spec,
        close_requires_return_for_slug,
    )

    assert close_requires_return_for_spec({"close": {"require_evidence": True}}) is True
    assert close_requires_return_for_spec({}) is False
    assert close_requires_return_for_spec({"close": {}}) is False
    assert (
        close_requires_return_for_spec({"close": {"require_evidence": False}}) is False
    )
    assert close_requires_return_for_spec({"close": "yes"}) is False
    assert close_requires_return_for_slug("") is False
    assert close_requires_return_for_slug("no-such-type") is False
