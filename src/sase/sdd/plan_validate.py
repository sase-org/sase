"""Typed Python adapter for strict Rust-backed plan validation.

The authoritative frontmatter schema and every content-validation rule live in
``sase-core``.  This module only rehydrates the JSON-shaped binding payloads
into frozen Python records for CLI and workflow callers.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from sase.core.rust import require_rust_binding
from sase.sdd.plan_research import PlanResearchEntry

PLAN_WIRE_SCHEMA_VERSION = 3


class PlanDiagnosticSeverity(StrEnum):
    """Severity values emitted by the plan validator."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class PlanDiagnostic:
    """One actionable plan-validation problem."""

    severity: PlanDiagnosticSeverity
    code: str
    field_path: str
    message: str
    line: int | None

    @property
    def is_error(self) -> bool:
        """Return whether this diagnostic makes validation fail."""
        return self.severity is PlanDiagnosticSeverity.ERROR


@dataclass(frozen=True)
class PlanFrontmatterFieldSpec:
    """Authoritative metadata for one accepted frontmatter field."""

    name: str
    field_type: str
    required: bool
    description: str
    example: Any


@dataclass(frozen=True)
class ValidatedPlanPhase:
    """Normalized epic-phase data returned by the Rust validator."""

    id: str
    title: str
    depends_on: tuple[str, ...]
    description: str | None
    size: str
    model: str | None
    expect_commit: bool = True


@dataclass(frozen=True)
class _PlanDecisionChoice:
    """One authored choice option for a plan decision."""

    key: str
    label: str


@dataclass(frozen=True)
class _PlanDecision:
    """One validated plan decision in author order."""

    id: str
    kind: str
    ask: str
    why: str | None
    choices: tuple[_PlanDecisionChoice, ...]
    default: Any
    memory: tuple[str, ...] | None
    requested: str | None
    corrects: str | None
    answer: Any


@dataclass(frozen=True)
class _PlanDecisionCallout:
    """One parsed decision branch callout."""

    id: str
    key: str | None
    branch: str
    start_line: int
    end_line: int


@dataclass(frozen=True)
class _ValidatedPlan:
    """Normalized plan data available only after error-free validation."""

    tier: str
    goal: str
    size: str | None
    model: str | None
    title: str
    phases: tuple[ValidatedPlanPhase, ...]
    patch: str | None
    bug_id: int | None
    parent_bead: str | None
    bead: str | None
    parent: str | None
    proposed_by: str | None
    proposed_with: str | None
    project: str | None = None
    decisions: tuple[_PlanDecision, ...] = ()
    decision_callouts: tuple[_PlanDecisionCallout, ...] = ()
    decided_by: str | None = None
    decided_via: str | None = None
    # Tale-only: an epic opts out per phase, never at the top level.
    expect_commit: bool = True
    research: tuple[str, ...] = ()
    # The same entries as ``research``, in the same order, with their reasons.
    research_entries: tuple[PlanResearchEntry, ...] = ()


@dataclass(frozen=True)
class PlanValidationResult:
    """Complete strict-validation result from ``sase-core``."""

    schema_version: int
    ok: bool
    diagnostics: tuple[PlanDiagnostic, ...]
    plan: _ValidatedPlan | None


def validate_plan(
    content: str,
    tier: str,
    *,
    mode: str = "authoring",
) -> PlanValidationResult:
    """Validate one complete Markdown plan against ``tier``.

    ``tier`` must be ``"tale"``, ``"epic"``, or ``"legend"``.  Invalid caller tiers are
    rejected by the binding as usage errors; document problems are returned as
    diagnostics so callers receive every problem in one pass.

    ``mode`` defaults to strict authoring validation. Launch consumers may pass
    ``"launch"`` to let core normalize legacy sizes while retaining warnings.
    ``"archived"`` is as strict as authoring and also allows the
    system-written ``answer``, ``decided_by``, and ``decided_via`` fields.
    """
    binding = require_rust_binding("plan_validate")
    content = _content_for_core_plan_validator(content)
    return _validation_result_from_dict(binding(content, tier, mode))


def with_host_diagnostics(
    validation: PlanValidationResult,
    extra: Sequence[PlanDiagnostic],
) -> PlanValidationResult:
    """Add host-check diagnostics; only an error fails the plan."""
    if not extra:
        return validation
    ok = validation.ok and not any(diagnostic.is_error for diagnostic in extra)
    return replace(
        validation,
        ok=ok,
        diagnostics=(*validation.diagnostics, *extra),
        plan=validation.plan if ok else None,
    )


def _content_for_core_plan_validator(content: str) -> str:
    """Translate authored Patch frontmatter to the current Rust schema."""
    from sase.sdd.frontmatter import parse_frontmatter, set_frontmatter_fields

    frontmatter, _body, had_frontmatter = parse_frontmatter(content)
    if (
        not had_frontmatter
        or "patch" not in frontmatter
        or "changespec" in frontmatter  # legacy core field
    ):
        return content
    value = frontmatter["patch"]
    translated = set_frontmatter_fields(
        content,
        {
            "patch": None,
            "changespec": value,  # legacy core field
        },
    )
    return translated.replace("patch: null\n", "")


def validate_plan_file(
    path: Path,
    tier: str,
    *,
    mode: str = "authoring",
) -> PlanValidationResult:
    """Read and validate one UTF-8 plan file against ``tier``.

    File-system and UTF-8 failures use the same diagnostic envelope as
    content-validation failures so approval gates and the CLI can render one
    consistent, actionable result. Launch mode keeps legacy sizeless phases and
    tales consumable while strict authoring mode rejects newly-authored missing
    sizes.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        detail = exc.strerror or str(exc)
        return _file_error("file-unreadable", f"cannot read plan file: {detail}")

    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        line = raw[: exc.start].count(b"\n") + 1
        return _file_error(
            "utf8-invalid",
            "plan file is not valid UTF-8",
            line=line,
        )
    return validate_plan(content, tier, mode=mode)


def plan_frontmatter_schema(tier: str) -> tuple[PlanFrontmatterFieldSpec, ...]:
    """Return the ordered authoritative field specification for ``tier``."""
    binding = require_rust_binding("plan_frontmatter_schema")
    return tuple(_field_spec_from_dict(item) for item in binding(tier))


def _validation_result_from_dict(payload: dict[str, Any]) -> PlanValidationResult:
    schema_version = int(payload["schema_version"])
    if schema_version != PLAN_WIRE_SCHEMA_VERSION:
        raise ValueError(
            "unsupported plan validation wire schema version "
            f"{schema_version}; expected {PLAN_WIRE_SCHEMA_VERSION}"
        )
    plan_payload = payload.get("plan")
    return PlanValidationResult(
        schema_version=schema_version,
        ok=bool(payload["ok"]),
        diagnostics=tuple(
            _diagnostic_from_dict(item) for item in payload["diagnostics"]
        ),
        plan=(
            _validated_plan_from_dict(plan_payload)
            if isinstance(plan_payload, dict)
            else None
        ),
    )


def _diagnostic_from_dict(payload: dict[str, Any]) -> PlanDiagnostic:
    line = payload.get("line")
    return PlanDiagnostic(
        severity=PlanDiagnosticSeverity(payload["severity"]),
        code=str(payload["code"]),
        field_path=str(payload["field_path"]),
        message=str(payload["message"]),
        line=int(line) if line is not None else None,
    )


def _field_spec_from_dict(payload: dict[str, Any]) -> PlanFrontmatterFieldSpec:
    return PlanFrontmatterFieldSpec(
        name=str(payload["name"]),
        field_type=str(payload["type"]),
        required=bool(payload["required"]),
        description=str(payload["description"]),
        example=payload["example"],
    )


def _validated_plan_from_dict(payload: dict[str, Any]) -> _ValidatedPlan:
    return _ValidatedPlan(
        tier=str(payload["tier"]),
        goal=str(payload["goal"]),
        size=_optional_str(payload.get("size")),
        model=_optional_str(payload.get("model")),
        title=str(payload.get("title") or ""),
        phases=tuple(
            _validated_phase_from_dict(item) for item in payload.get("phases", ())
        ),
        patch=_optional_str(
            payload.get("patch", payload.get("changespec"))  # legacy core field
        ),
        bug_id=(int(payload["bug_id"]) if payload.get("bug_id") is not None else None),
        parent_bead=_optional_str(payload.get("parent_bead")),
        bead=_optional_str(payload.get("bead")),
        parent=_optional_str(payload.get("parent")),
        proposed_by=_optional_str(payload.get("proposed_by")),
        proposed_with=_optional_str(payload.get("proposed_with")),
        project=_optional_str(payload.get("project")),
        decisions=tuple(
            _validated_decision_from_dict(item)
            for item in payload.get("decisions", ())
            if isinstance(item, dict)
        ),
        decision_callouts=tuple(
            _validated_callout_from_dict(item)
            for item in payload.get("decision_callouts", ())
            if isinstance(item, dict)
        ),
        decided_by=_optional_str(payload.get("decided_by")),
        decided_via=_optional_str(payload.get("decided_via")),
        expect_commit=payload.get("expect_commit") is not False,
        research=tuple(str(item) for item in payload.get("research") or ()),
        research_entries=tuple(
            PlanResearchEntry(str(item["ref"]), _optional_str(item.get("why")))
            for item in payload.get("research_entries") or ()
        ),
    )


def _validated_decision_from_dict(payload: dict[str, Any]) -> _PlanDecision:
    choices = tuple(
        _PlanDecisionChoice(
            key=str(item.get("key", "")), label=str(item.get("label", ""))
        )
        for item in payload.get("choices", ())
        if isinstance(item, dict)
    )
    memory = payload.get("memory")
    selectors: tuple[str, ...] | None = None
    if isinstance(memory, dict):
        raw_selectors = memory.get("selectors", ())
        selectors = tuple(str(item) for item in raw_selectors or ())
    elif isinstance(memory, (list, tuple)):
        selectors = tuple(str(item) for item in memory)
    return _PlanDecision(
        id=str(payload.get("id", "")),
        kind=str(payload.get("kind", "")),
        ask=str(payload.get("ask", "")),
        why=_optional_str(payload.get("why")),
        choices=choices,
        default=payload.get("default"),
        memory=selectors,
        requested=_optional_str(payload.get("requested")),
        corrects=_optional_str(payload.get("corrects")),
        answer=payload.get("answer"),
    )


def _validated_callout_from_dict(payload: dict[str, Any]) -> _PlanDecisionCallout:
    return _PlanDecisionCallout(
        id=str(payload.get("id", "")),
        key=_optional_str(payload.get("key")),
        branch=str(payload.get("branch", "")),
        start_line=int(payload.get("start_line", 0) or 0),
        end_line=int(payload.get("end_line", 0) or 0),
    )


def _validated_phase_from_dict(payload: dict[str, Any]) -> ValidatedPlanPhase:
    return ValidatedPlanPhase(
        id=str(payload["id"]),
        title=str(payload["title"]),
        depends_on=tuple(str(item) for item in payload["depends_on"]),
        description=_optional_str(payload.get("description")),
        size=str(payload["size"]),
        model=_optional_str(payload.get("model")),
        expect_commit=payload.get("expect_commit") is not False,
    )


def _optional_str(value: Any) -> str | None:
    return str(value) if value is not None else None


def _file_error(
    code: str, message: str, *, line: int | None = None
) -> PlanValidationResult:
    return PlanValidationResult(
        schema_version=PLAN_WIRE_SCHEMA_VERSION,
        ok=False,
        diagnostics=(
            PlanDiagnostic(
                severity=PlanDiagnosticSeverity.ERROR,
                code=code,
                field_path="",
                message=message,
                line=line,
            ),
        ),
        plan=None,
    )


__all__ = [
    "PLAN_WIRE_SCHEMA_VERSION",
    "PlanDiagnostic",
    "PlanDiagnosticSeverity",
    "PlanFrontmatterFieldSpec",
    "PlanValidationResult",
    "ValidatedPlanPhase",
    "plan_frontmatter_schema",
    "validate_plan",
    "validate_plan_file",
    "with_host_diagnostics",
]
