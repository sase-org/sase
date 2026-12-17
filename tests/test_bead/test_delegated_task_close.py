"""Tests for ``close.delegated_parent_close`` and delegated task parent rollup."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.bead.model import IssueType
from sase.bead.project import BeadProject


def test_close_on_delegated_child_helpers() -> None:
    from sase.task_types import (
        close_on_delegated_child_for_slug,
        close_on_delegated_child_for_spec,
    )

    assert (
        close_on_delegated_child_for_spec({"close": {"delegated_parent_close": True}})
        is True
    )
    assert close_on_delegated_child_for_spec({}) is False
    assert close_on_delegated_child_for_spec({"close": {}}) is False
    assert (
        close_on_delegated_child_for_spec({"close": {"delegated_parent_close": False}})
        is False
    )
    assert (
        close_on_delegated_child_for_spec({"close": {"delegated_parent_close": "yes"}})
        is False
    )
    assert close_on_delegated_child_for_spec({"close": "yes"}) is False
    assert close_on_delegated_child_for_slug("") is False
    assert close_on_delegated_child_for_slug("no-such-type") is False


def test_delegated_task_parent_close_stamp_and_rollup(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.core.bead_mutation_facade import CloseRequiresReturnError
    from sase.task_types import hookimpl
    from sase.task_types.registry import (
        TASK_TYPE_ENTRY_POINT_GROUP,
        assemble_task_type_registry,
    )
    from tests.test_bead._task_close_fixture import _Dist, _EntryPoint, _entry_points_fn

    def _spec(
        slug: str,
        *,
        agent_creatable: bool = True,
        close: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        spec: dict[str, Any] = {
            "schema_version": 1,
            "task_type": slug,
            "label": slug,
            "summary": f"Delegated close test type {slug}.",
            "when_to_use": "Use only in delegated close tests.",
            "fields": [],
        }
        if not agent_creatable:
            spec["agent_creatable"] = False
        if close is not None:
            spec["close"] = dict(close)
        return spec

    class _Plugin:
        @hookimpl
        def task_type_specs(self) -> tuple[dict[str, Any], ...]:
            return (
                _spec(
                    "delegated_cli",
                    close={"require_evidence": True, "delegated_parent_close": True},
                ),
                _spec(
                    "delegated_bridge",
                    agent_creatable=False,
                    close={"delegated_parent_close": True},
                ),
                _spec("manual_task", close={"require_evidence": True}),
            )

    monkeypatch.setattr(
        "sase.task_types._project_config.load_config_layers", lambda: []
    )
    registry = assemble_task_type_registry(
        entry_points_fn=_entry_points_fn(
            [
                _EntryPoint(
                    "test-delegated",
                    TASK_TYPE_ENTRY_POINT_GROUP,
                    _Plugin(),
                    dist=_Dist(name="sase-test-delegated"),
                )
            ]
        )
    )
    import sase.task_types as task_types_pkg
    import sase.task_types.fields as fields_mod
    import sase.task_types.registry as registry_mod

    monkeypatch.setattr(fields_mod, "get_task_type_registry", lambda: registry)
    monkeypatch.setattr(registry_mod, "get_task_type_registry", lambda: registry)
    monkeypatch.setattr(task_types_pkg, "get_task_type_registry", lambda: registry)

    with BeadProject(project_dir) as project:
        opted_in = project.create(
            "Opted-in task with return",
            IssueType.TASK,
            task_type="delegated_cli",
            task_type_fields={},
            size="small",
            creation_reason="Delegated task rollup with return",
        )
        bridge_parent = project.create(
            "Bridge delegated task without return req",
            IssueType.TASK,
            task_type="delegated_bridge",
            task_type_fields={},
            size="small",
            creation_reason="Bridge-created task opts in too",
        )
        manual_parent = project.create(
            "Manual task",
            IssueType.TASK,
            task_type="manual_task",
            task_type_fields={},
            size="small",
            creation_reason="No delegated close opt-in",
        )
        assert opted_in.close_requires_return is True
        assert opted_in.close_on_delegated_child is True
        assert bridge_parent.close_requires_return is False
        assert bridge_parent.close_on_delegated_child is True
        assert manual_parent.close_requires_return is True
        assert manual_parent.close_on_delegated_child is False

        # Roll up once return is recorded and child plan closes done.
        child_ok = project.create(
            "Child epic done",
            IssueType.PLAN,
            parent_id=opted_in.id,
            creation_reason="Child epic",
        )
        project.record_return(
            opted_in.id,
            outcome="done",
            summary="Delegated epic implemented changes.",
            verify="sase tool run check",
            evidence=["abcdef1"],
        )
        project.close([child_ok.id])
        assert project.show(opted_in.id).status.value == "closed"

        # Withheld when return is missing: child closes while parent remains open.
        withheld_parent = project.create(
            "Withheld delegated task",
            IssueType.TASK,
            task_type="delegated_cli",
            task_type_fields={},
            size="small",
            creation_reason="Missing return blocks rollup",
        )
        child_withheld = project.create(
            "Child before return",
            IssueType.PLAN,
            parent_id=withheld_parent.id,
            creation_reason="Child closes first",
        )
        project.close([child_withheld.id])
        assert project.show(child_withheld.id).status.value == "closed"
        withheld_reloaded = project.show(withheld_parent.id)
        assert withheld_reloaded.status.value == "open"
        assert any(
            "Delegated close withheld" in n.text for n in withheld_reloaded.notes
        )
        with pytest.raises(CloseRequiresReturnError):
            project.close([withheld_parent.id])

        # Canceled / superseded child plan never closes opted-in task parent.
        for resolution in ("canceled", "superseded"):
            canceled_parent = project.create(
                f"Parent surviving {resolution}",
                IssueType.TASK,
                task_type="delegated_bridge",
                task_type_fields={},
                size="small",
                creation_reason="Negative resolution control",
            )
            child_cancel = project.create(
                f"Child {resolution}",
                IssueType.PLAN,
                parent_id=canceled_parent.id,
                creation_reason="Child canceled",
            )
            project.close([child_cancel.id], reason="Stopped.", resolution=resolution)
            assert project.show(canceled_parent.id).status.value == "open"

        # Non-opted-in task parent stays open even with return recorded on done child.
        child_manual = project.create(
            "Child of manual task",
            IssueType.PLAN,
            parent_id=manual_parent.id,
            creation_reason="No auto close",
        )
        project.record_return(
            manual_parent.id,
            outcome="done",
            summary="Done manually",
            verify="tests",
            evidence=["abcdef1"],
        )
        project.close([child_manual.id])
        assert project.show(manual_parent.id).status.value == "open"
