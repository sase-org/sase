"""Plan-text validation shared by proposal admission and plan archiving."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from sase.sdd.plan_validate import PlanValidationResult

# Longest source line echoed in a formatted-plan error (keeps `tail` readable).
_SOURCE_LINE_LIMIT = 160


def validate_plan_text(
    text: str, target_tier: str, artifacts_dir: str
) -> PlanValidationResult:
    """Validate plan *text* in authoring mode, including decision host checks.

    A failing host check (or an exception from it) comes back as a failed
    result carrying the extra diagnostics, with no validated plan.
    """
    from sase.sdd.plan_model_validation import validate_plan_models
    from sase.sdd.plan_validate import PlanValidationResult, validate_plan

    validation = validate_plan(text, target_tier)
    if validation.plan is None:
        return validation

    extra = validate_plan_models(text, validation)
    if getattr(validation.plan, "decisions", cast(Any, ())):
        from sase.sdd.plan_decisions import validate_host_checks

        try:
            extra.extend(
                validate_host_checks(
                    text,
                    validation,
                    artifacts_dir,
                    strict_quotes=True,
                )
            )
        except Exception as exc:
            from sase.sdd.plan_validate import PlanDiagnostic, PlanDiagnosticSeverity

            extra.append(
                PlanDiagnostic(
                    severity=PlanDiagnosticSeverity.ERROR,
                    code="decision-host-check-failed",
                    field_path="decisions",
                    message=f"plan decision host checks failed: {exc}",
                    line=None,
                )
            )
    if target_tier == "legend":
        # Layer-2 research resolution and anti-self-creation run only in
        # authoring (``sase plan propose``), never in CI ``mode="archived"``.
        from sase.sdd.plan_research_host import validate_plan_research

        try:
            extra.extend(validate_plan_research(text, validation, artifacts_dir))
        except Exception as exc:
            from sase.sdd.plan_validate import PlanDiagnostic, PlanDiagnosticSeverity

            extra.append(
                PlanDiagnostic(
                    severity=PlanDiagnosticSeverity.ERROR,
                    code="legend-research-host-check-failed",
                    field_path="research",
                    message=f"legend research host checks failed: {exc}",
                    line=None,
                )
            )
    if not extra:
        return validation
    return PlanValidationResult(
        schema_version=validation.schema_version,
        ok=False,
        diagnostics=(*validation.diagnostics, *extra),
        plan=None,
    )


_CalloutSignature = tuple[str, str | None, str]


def _callout_signature(validation: PlanValidationResult) -> list[_CalloutSignature]:
    """The ordered ``(id, key, branch)`` of each callout; lines are ignored."""
    callouts = getattr(validation.plan, "decision_callouts", cast(Any, ()))
    return [(c.id, c.key, c.branch) for c in callouts]


def _callout_label(signature: _CalloutSignature) -> str:
    """Render a callout as it is authored: ``id = key`` or ``id = yes|no``."""
    callout_id, key, branch = signature
    return f"{callout_id} = {key or branch}"


def formatted_plan_failure(
    authored: PlanValidationResult,
    formatted: str,
    target_tier: str,
    artifacts_dir: str,
) -> str | None:
    """Describe how formatting broke an already-valid plan, or ``None``.

    Prettier may reshape the text the agent validated, and the host validates
    the archived copy only after the runner is gone.  This returns a short
    message (agents pipe propose into ``tail``) when the formatted text fails
    validation or its decision callouts differ from the authored ones.
    """
    result = validate_plan_text(formatted, target_tier, artifacts_dir)
    lines: list[str] = []
    source_lines = formatted.splitlines()
    for diagnostic in result.diagnostics:
        if not diagnostic.is_error:
            continue
        if diagnostic.line is None:
            lines.append(f"formatted [{diagnostic.code}] {diagnostic.message}")
            continue
        lines.append(
            f"formatted line {diagnostic.line} [{diagnostic.code}] {diagnostic.message}"
        )
        if 0 < diagnostic.line <= len(source_lines):
            text = source_lines[diagnostic.line - 1].strip()
            if len(text) > _SOURCE_LINE_LIMIT:
                text = text[: _SOURCE_LINE_LIMIT - 1] + "…"
            lines.append(f"    {text}")
    if result.plan is not None:
        before = _callout_signature(authored)
        after = _callout_signature(result)
        if before != after:
            lost = Counter(before) - Counter(after)
            gained = Counter(after) - Counter(before)
            lines.extend(f"lost callout: {_callout_label(c)}" for c in lost.elements())
            lines.extend(
                f"unexpected callout: {_callout_label(c)}" for c in gained.elements()
            )
            if not lost and not gained:
                lines.append("callouts were reordered")
    if result.ok and not lines:
        return None
    return "\n".join(
        [
            "Error: formatting this plan for the archive would change its "
            "meaning; nothing was proposed.",
            *lines,
            "Give each > [!decision] header its own paragraph or rephrase the "
            "affected text, then rerun sase plan propose.",
        ]
    )
