"""Host-side validation for plan frontmatter ``model`` fields."""

from __future__ import annotations

from pathlib import Path

import yaml  # type: ignore[import-untyped]

from sase.core.rust import require_rust_binding
from sase.llm_provider.model_validity import model_validity_snapshot
from sase.sdd.frontmatter import frontmatter_span
from sase.sdd.plan_validate import (
    PlanDiagnostic,
    PlanDiagnosticSeverity,
    PlanValidationResult,
)


def _validate_plan_model_value(
    value: str,
    *,
    field_path: str,
    line: int | None = None,
) -> list[PlanDiagnostic]:
    """Validate one authored plan ``model`` string without mutating cursors."""
    if "|" in value:
        return [
            PlanDiagnostic(
                severity=PlanDiagnosticSeverity.ERROR,
                code="model-selector-unsupported",
                field_path=field_path,
                message=(
                    f"{field_path} {value!r} uses an inline '|' / '||' selector, "
                    "which is not supported in plan frontmatter; use a configured "
                    '@alias (such as "@xlarge") or a single [provider/]model[@effort] token'
                ),
                line=line,
            )
        ]
    if any(ch.isspace() for ch in value):
        return [
            PlanDiagnostic(
                severity=PlanDiagnosticSeverity.ERROR,
                code="model-whitespace",
                field_path=field_path,
                message=(
                    f"{field_path} {value!r} must not contain whitespace; "
                    "use a single @alias[@effort] or [provider/]model[@effort] token"
                ),
                line=line,
            )
        ]
    result = require_rust_binding("classify_model_value")(
        {
            "name": field_path,
            "value": value,
            "snapshot": model_validity_snapshot(),
        }
    )
    if not result.get("ok", False):
        return [
            PlanDiagnostic(
                severity=PlanDiagnosticSeverity.ERROR,
                code="model-invalid",
                field_path=field_path,
                message=str(result.get("message") or f"invalid model value {value!r}"),
                line=line,
            )
        ]
    return []


def validate_plan_models(
    content: str,
    validation: PlanValidationResult,
) -> list[PlanDiagnostic]:
    """Validate top-level and per-phase ``model`` fields on a parsed plan."""
    plan = validation.plan
    if plan is None:
        return []
    has_models = plan.model is not None or any(
        phase.model is not None for phase in plan.phases
    )
    if not has_models:
        return []

    lines = _frontmatter_model_lines(content)
    diagnostics: list[PlanDiagnostic] = []
    if plan.model is not None:
        diagnostics.extend(
            _validate_plan_model_value(
                plan.model,
                field_path="model",
                line=lines.get("model"),
            )
        )
    for idx, phase in enumerate(plan.phases):
        if phase.model is not None:
            field_path = f"phases[{idx}].model"
            diagnostics.extend(
                _validate_plan_model_value(
                    phase.model,
                    field_path=field_path,
                    line=lines.get(field_path),
                )
            )
    return diagnostics


def preflight_tale_plan_model(
    plan_file: Path,
    *,
    coder_model: str | None = None,
    coder_prompt: str | None = None,
    validation: PlanValidationResult | None = None,
) -> PlanDiagnostic | None:
    """Validate the effective tale frontmatter ``model`` before approval.

    Returns ``None`` when a custom prompt ``%model`` directive or explicit
    approval-time ``coder_model`` (other than the ``"worker"`` sentinel)
    overrides ``plan.model``, or when ``plan.model`` is unset or valid.
    """
    if coder_prompt:
        from sase.axe.run_agent_exec_plan_accept_models import (
            custom_coder_prompt_model,
        )

        try:
            if custom_coder_prompt_model(coder_prompt) is not None:
                return None
        except Exception:
            pass
    if coder_model and coder_model.strip() and coder_model.strip() != "worker":
        return None
    if validation is None:
        from sase.plan_approval_actions import require_plan_approval_validation

        validation = require_plan_approval_validation(plan_file, "tale")
    if validation.plan is None or not validation.plan.model:
        return None
    diagnostics = _validate_plan_model_value(
        validation.plan.model,
        field_path="model",
    )
    return diagnostics[0] if diagnostics else None


def _frontmatter_model_lines(content: str) -> dict[str, int]:
    """Return 1-based line numbers for ``model`` and ``phases[i].model``."""
    end = frontmatter_span(content)
    if end is None:
        return {}
    raw = content[4:end]
    try:
        root = yaml.compose(raw)
    except yaml.YAMLError:
        return {}
    if not isinstance(root, yaml.MappingNode):
        return {}
    lines: dict[str, int] = {}
    for key_node, val_node in root.value:
        if not isinstance(key_node, yaml.ScalarNode):
            continue
        if key_node.value == "model":
            lines["model"] = key_node.start_mark.line + 2
        elif key_node.value == "phases" and isinstance(val_node, yaml.SequenceNode):
            for idx, phase_node in enumerate(val_node.value):
                if not isinstance(phase_node, yaml.MappingNode):
                    continue
                for p_key, _p_val in phase_node.value:
                    if isinstance(p_key, yaml.ScalarNode) and p_key.value == "model":
                        lines[f"phases[{idx}].model"] = p_key.start_mark.line + 2
                        break
    return lines


__all__ = [
    "preflight_tale_plan_model",
    "validate_plan_models",
]
