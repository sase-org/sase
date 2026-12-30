"""Validation facade coverage for tale plans."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from sase.sdd.plan_validate import (
    PlanDiagnosticSeverity,
    plan_frontmatter_schema,
    validate_plan,
)
from tests._plan_validate_helpers import VALID_TALE


def test_facade_rehydrates_valid_tale_and_ordered_schema() -> None:
    result = validate_plan(VALID_TALE, "tale")

    assert result.ok
    assert result.schema_version == 3
    assert result.diagnostics == ()
    assert result.plan is not None
    assert result.plan.tier == "tale"
    assert result.plan.goal == "Ship strict plan validation"
    assert result.plan.size == "small"
    assert result.plan.title == "Strict plan validation"
    assert result.plan.phases == ()
    assert [field.name for field in plan_frontmatter_schema("tale")] == [
        "tier",
        "title",
        "goal",
        "research",
        "size",
        "expect_commit",
        "model",
        "decisions",
        "decisions.<id>.ask",
        "decisions.<id>.choices",
        "decisions.<id>.default",
        "decisions.<id>.why",
        "decisions.<id>.memory",
        "decisions.<id>.requested",
        "decisions.<id>.corrects",
        "decisions.<id>.answer",
        "links",
        "create_time",
        "status",
        "decided_by",
        "decided_via",
        "bead",
        "proposed_by",
        "proposed_with",
        "project",
        "parent",
        "bead_id",
    ]
    tale_fields = {field.name: field for field in plan_frontmatter_schema("tale")}
    assert tale_fields["size"].field_type == "xsmall | small | medium"
    assert "sase/memory/sase_sizes.md" in tale_fields["size"].description


@pytest.mark.parametrize("size", ["xsmall", "small", "medium"])
def test_facade_accepts_canonical_direct_tale_sizes(size: str) -> None:
    result = validate_plan(VALID_TALE.replace("size: small", f"size: {size}"), "tale")

    assert result.ok
    assert result.plan is not None
    assert result.plan.size == size


def test_facade_rehydrates_proposed_model_attribution() -> None:
    result = validate_plan(
        VALID_TALE.replace(
            "goal: Ship strict plan validation\n",
            "goal: Ship strict plan validation\nproposed_with: claude/opus\n",
        ),
        "tale",
    )

    assert result.ok
    assert result.plan is not None
    assert result.plan.proposed_with == "claude/opus"


@pytest.mark.parametrize("size", ["large", "xlarge"])
def test_facade_rejects_over_sized_tales_in_authoring_mode(size: str) -> None:
    result = validate_plan(VALID_TALE.replace("size: small", f"size: {size}"), "tale")

    assert not result.ok
    assert result.plan is None
    assert [
        (diagnostic.severity, diagnostic.code) for diagnostic in result.diagnostics
    ] == [(PlanDiagnosticSeverity.ERROR, "tale-size-invalid")]
    assert result.diagnostics[0].field_path == "size"
    assert "belongs in an epic plan" in result.diagnostics[0].message


def test_tale_size_is_required_for_authoring_and_legacy_safe_for_launch() -> None:
    legacy = VALID_TALE.replace("size: small\n", "")

    authoring = validate_plan(legacy, "tale")
    launch = validate_plan(legacy, "tale", mode="launch")

    assert not authoring.ok
    assert [diagnostic.code for diagnostic in authoring.diagnostics] == [
        "tale-size-missing"
    ]
    assert launch.ok
    assert [diagnostic.severity for diagnostic in launch.diagnostics] == [
        PlanDiagnosticSeverity.WARNING
    ]
    assert [diagnostic.code for diagnostic in launch.diagnostics] == [
        "tale-size-missing"
    ]
    assert launch.plan is not None
    assert launch.plan.size == "medium"


@pytest.mark.parametrize("size", ["large", "xlarge"])
def test_legacy_over_sized_tale_is_normalized_for_launch(size: str) -> None:
    content = VALID_TALE.replace("size: small", f"size: {size}")

    launch = validate_plan(content, "tale", mode="launch")

    assert launch.ok
    assert [diagnostic.severity for diagnostic in launch.diagnostics] == [
        PlanDiagnosticSeverity.WARNING
    ]
    assert [diagnostic.code for diagnostic in launch.diagnostics] == [
        "tale-size-invalid"
    ]
    assert size in launch.diagnostics[0].message
    assert "`medium` for launch" in launch.diagnostics[0].message
    assert launch.plan is not None
    assert launch.plan.size == "medium"


def test_legacy_parent_is_accepted_with_migration_warning() -> None:
    content = VALID_TALE.replace(
        "goal: Ship strict plan validation\n",
        "goal: Ship strict plan validation\nparent: plan:202607/parent.md\n",
    )

    result = validate_plan(content, "tale")

    assert result.ok
    assert result.plan is not None
    assert result.plan.parent == "plan:202607/parent.md"
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "parent-frontmatter-deprecated"
    ]
    parent_field = next(
        field for field in plan_frontmatter_schema("tale") if field.name == "parent"
    )
    assert "PARENT header bullet" in parent_field.description


def test_facade_surfaces_machine_local_project() -> None:
    without = validate_plan(VALID_TALE, "tale")
    assert without.ok and without.plan is not None
    assert without.plan.project is None

    with_project = VALID_TALE.replace(
        "size: small\n", "size: small\nproject: Example Project\n"
    )
    result = validate_plan(with_project, "tale")

    assert result.ok and result.plan is not None
    assert result.plan.project == "Example Project"


def test_facade_rehydrates_all_diagnostics_and_is_frozen() -> None:
    result = validate_plan(
        """---
tier: epic
title: Diagnostic aggregation
goal: '   '
size: small
tyop: value
---
# Plan
""",
        "tale",
    )

    assert not result.ok
    assert result.plan is None
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "unknown-key",
        "tier-mismatch",
        "value-empty",
    ]
    assert result.diagnostics[0].line == 6
    assert result.diagnostics[0].severity is PlanDiagnosticSeverity.ERROR
    with pytest.raises(FrozenInstanceError):
        result.diagnostics[0].code = "changed"  # type: ignore[misc]


def test_facade_rejects_unknown_wire_schema_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.sdd.plan_validate.require_rust_binding",
        lambda _name: (
            lambda _content, _tier, _mode: {
                "schema_version": 999,
                "ok": True,
                "diagnostics": [],
                "plan": None,
            }
        ),
    )

    with pytest.raises(ValueError, match="wire schema version 999"):
        validate_plan(VALID_TALE, "tale")
