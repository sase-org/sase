"""Shared fixtures for bead tests."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.test_bead.legacy_sqlite import db
from sase.bead.model import BeadTier, Issue, IssueType
from sase.bead.project import BeadProject
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget
from sase.macro.models import InputArg, InputType, Macro
from sase.macro.workflow_models import Workflow
from tests.test_bead.resolution_test_helpers import isolate_bead_store_resolution


FIXED_BEAD_NOW = datetime(2026, 8, 1, 12, 0, 0)


def cli_work_macro_catalog(*, land_content: str = "Land the epic.") -> dict[str, Macro]:
    bead_input = [InputArg(name="bead_id", type=InputType.WORD)]
    return {
        "bd/work_phase_bead": Macro(
            name="bd/work_phase_bead",
            content="Work phase {{ bead_id }}.",
            inputs=bead_input,
        ),
        "bd/work_task": Macro(
            name="bd/work_task",
            content="Work task {{ bead_id }}.",
            inputs=bead_input,
        ),
        "bd/land_epic": Macro(
            name="bd/land_epic",
            content=land_content,
            inputs=bead_input,
        ),
    }


@pytest.fixture(autouse=True)
def pinned_bead_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze "now" so relative bead ages stay byte-stable in CLI goldens.

    The golden fixture stores carry fixed ``created_at`` values, which pins the
    absolute half of every rendered timestamp; without this the relative half
    would drift with wall-clock time and rot the goldens overnight.
    """
    monkeypatch.setattr("sase.core.time.local_now", lambda: FIXED_BEAD_NOW)


@pytest.fixture(autouse=True)
def pinned_project_tag_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin a tag catalog that knows the ``sase`` and ``owner`` test projects.

    Launch prefixes spell known projects as ``+<project>`` and unknown ones as
    ``#<workflow>:<name>``, so without a pin the rendered prompts would depend
    on the host's real project specs.
    """
    catalog = ProjectTagCatalog(
        targets=tuple(
            ProjectTagTarget(
                key=name,
                name=name,
                tag=f"+{name}",
                workflow_type="git",
                vcs_ref=f"#git:{name}",
            )
            for name in ("sase", "owner")
        ),
        signature=("test_bead",),
    )
    monkeypatch.setattr(
        "sase.project_tags.catalog.load_project_tag_catalog",
        lambda *args, **kwargs: catalog,
    )


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = db.init_db(tmp_path / "test.db")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def project(tmp_path: Path) -> Iterator[BeadProject]:
    """Create a fresh BeadProject in a temporary directory."""
    with BeadProject.init(tmp_path) as bead_project:
        yield bead_project


@pytest.fixture
def project_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Create a fresh beads project and route the CLI's lookups at it."""
    with BeadProject.init(tmp_path):
        pass
    isolate_bead_store_resolution(monkeypatch, tmp_path)
    yield tmp_path


@pytest.fixture
def nested_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict[str, Issue]]:
    """Create a nested epic/phase store for bead show tests."""
    with BeadProject.init(tmp_path):
        pass
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sase.bead.workspace.resolve_primary_workspace", lambda: None)

    plan_paths = {
        name: tmp_path / f"{name}.md"
        for name in ("root", "phase_child", "epic_child", "deep_child")
    }
    for path in plan_paths.values():
        path.write_text(f"# {path.stem}\n", encoding="utf-8")

    with BeadProject(tmp_path) as project:
        root = project.create(
            "Root Epic",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            design=str(plan_paths["root"]),
        )
        phase = project.create("Root Phase", IssueType.PHASE, parent_id=root.id)
        phase = project.update(phase.id, size="medium")
        childless_phase = project.create(
            "Childless Phase",
            IssueType.PHASE,
            parent_id=root.id,
        )
        phase_child = project.create(
            "Phase Child Epic",
            IssueType.PLAN,
            parent_id=phase.id,
            tier=BeadTier.EPIC,
            design=str(plan_paths["phase_child"]),
        )
        nested_phase = project.create(
            "Nested Phase",
            IssueType.PHASE,
            parent_id=phase_child.id,
        )
        nested_phase = project.update(nested_phase.id, size="large")
        deep_child = project.create(
            "Deep Child Epic",
            IssueType.PLAN,
            parent_id=nested_phase.id,
            tier=BeadTier.EPIC,
            design=str(plan_paths["deep_child"]),
        )
        epic_child = project.create(
            "Epic Child Epic",
            IssueType.PLAN,
            parent_id=root.id,
            tier=BeadTier.EPIC,
            design=str(plan_paths["epic_child"]),
        )

    yield {
        "root": root,
        "phase": phase,
        "childless_phase": childless_phase,
        "phase_child": phase_child,
        "nested_phase": nested_phase,
        "deep_child": deep_child,
        "epic_child": epic_child,
    }


@pytest.fixture
def stamped_task_registry(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Install the shared stamped-task registry for return-enforcement tests.

    Shared by task-close and both completion phases: a CLI-creatable stamped
    type, a bridge-shaped non-creatable stamped type, and two unstamped
    controls. Restores the empty-config loader and clears the registry cache
    on teardown.
    """
    from tests.test_bead._task_close_fixture import (
        _entry_points_fn,
        stamped_task_specs,
    )
    from sase.task_types import hookimpl
    from sase.task_types.registry import (
        TASK_TYPE_ENTRY_POINT_GROUP,
        assemble_task_type_registry,
    )
    from tests.test_bead._task_close_fixture import _Dist, _EntryPoint

    class _Plugin:
        @hookimpl
        def task_type_specs(self) -> tuple[dict[str, Any], ...]:
            return stamped_task_specs()

    monkeypatch.setattr(
        "sase.task_types._project_config.load_config_layers", lambda: []
    )
    registry = assemble_task_type_registry(
        entry_points_fn=_entry_points_fn(
            [_EntryPoint("stamped", TASK_TYPE_ENTRY_POINT_GROUP, _Plugin())]
        )
    )
    monkeypatch.setattr(
        "sase.task_types.fields.get_task_type_registry", lambda: registry
    )
    monkeypatch.setattr(
        "sase.task_types.registry.get_task_type_registry", lambda: registry
    )
    monkeypatch.setattr("sase.task_types.get_task_type_registry", lambda: registry)
    try:
        yield registry
    finally:
        from sase.task_types.registry import reset_task_type_registry_cache

        reset_task_type_registry_cache()


@pytest.fixture
def fake_cli_work_macros(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub macro resolution for ``sase bead work`` CLI tests."""
    work_phase = Workflow(name="bd/work_phase_bead")
    work_task = Workflow(name="bd/work_task")
    land_epic = Workflow(name="bd/land_epic")
    from sase.macro.processor import process_macro_references

    catalog = cli_work_macro_catalog()

    def process_with_cli_work_catalog(
        prompt: str,
        *args: Any,
        extra_macros: dict[str, Macro] | None = None,
        **kwargs: Any,
    ) -> str:
        extras = dict(catalog)
        if extra_macros:
            extras.update(extra_macros)
        return process_macro_references(
            prompt,
            *args,
            extra_macros=extras,
            **kwargs,
        )

    monkeypatch.setattr(
        "sase.bead.macros.resolve_work_phase_macro",
        lambda project=None: work_phase,
    )
    monkeypatch.setattr(
        "sase.bead.macros.resolve_work_task_macro",
        lambda project=None: work_task,
    )
    monkeypatch.setattr(
        "sase.bead.macros.resolve_land_epic_macro",
        lambda project=None: land_epic,
    )
    monkeypatch.setattr(
        "sase.bead.work_queue_capacity.process_macro_references",
        process_with_cli_work_catalog,
    )
