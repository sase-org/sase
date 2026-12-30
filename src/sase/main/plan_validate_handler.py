"""Handler for ``sase plan validate``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, NoReturn, cast

from sase.main.plan_explain import (
    INVALID_PLAN_TIER_HINT,
    plan_explanation,
)
from sase.main.plan_research_reminder import (
    plan_research_reminder,
    render_research_reminder,
)
from sase.main.plan_validate_render import (
    render_validation_human,
    validation_json_payload,
)
from sase.output import console, error_console
from sase.sdd.plan_model_validation import validate_plan_models
from sase.sdd.plan_validate import (
    PlanDiagnostic,
    PlanValidationResult,
    plan_frontmatter_schema,
    validate_plan_file,
    with_host_diagnostics,
)
from sase.sdd.plan_tiers import read_plan_tier


def handle_plan_validate_command(args: argparse.Namespace) -> NoReturn:
    """Validate one explicit plan path and exit with 0/1 status."""
    path_arg = str(args.plan_file)
    path = Path(path_arg)
    authored_tier = read_plan_tier(path)
    tier = authored_tier or "tale"
    schema = plan_frontmatter_schema(tier)
    validation = validate_plan_file(path, tier)
    try:
        raw_content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raw_content = ""
    is_json = bool(args.json)
    model_diagnostics = (
        validate_plan_models(raw_content, validation)
        if validation.plan is not None
        else []
    )
    research_diagnostics = _research_host_diagnostics(raw_content, validation, tier)
    validation = _apply_decision_host_checks(
        raw_content, validation, path_arg, tier, json_mode=is_json
    )
    validation = with_host_diagnostics(
        validation, (*model_diagnostics, *research_diagnostics)
    )
    tier_hint = (
        INVALID_PLAN_TIER_HINT
        if authored_tier is None
        and any(
            diagnostic.field_path == "tier" for diagnostic in validation.diagnostics
        )
        else None
    )
    explanation = (
        plan_explanation(authored_tier)
        if args.explain and authored_tier is not None
        else None
    )

    reminder = None if args.quiet else plan_research_reminder(raw_content, tier)

    if args.json:
        payload = validation_json_payload(
            validation,
            tier=tier,
            path=path_arg,
            schema=schema,
            explanation=explanation,
        )
        decision_envelope = _decision_json_envelope(validation, tier=tier)
        if decision_envelope is not None:
            payload["decisions"] = decision_envelope
        if reminder is not None:
            payload["research_reminder"] = reminder
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        if tier_hint is not None:
            error_console.print(tier_hint, style="yellow", soft_wrap=True)
    elif explanation is not None or not args.quiet or not validation.ok:
        render_validation_human(
            validation,
            tier=tier,
            path=path_arg,
            schema=schema,
            console=console if validation.ok else error_console,
            explanation=explanation,
            show_success_summary=not args.quiet,
            tier_hint=tier_hint,
        )

    _print_decision_summary(validation, tier=tier, to_stdout=not is_json)
    if reminder is not None and not is_json:
        output = console if validation.ok else error_console
        output.print()
        output.print(render_research_reminder(reminder), soft_wrap=True)
    sys.exit(0 if validation.ok else 1)


def _research_host_diagnostics(
    content: str, validation: PlanValidationResult, tier: str
) -> list[PlanDiagnostic]:
    """Check a tale's or epic's research while its planner can still fix it.

    Legends get their stricter checks from ``sase plan propose`` alone.
    """
    from sase.sdd.plan_decisions import artifacts_dir_from_env, in_agent_context
    from sase.sdd.plan_research_host import validate_plan_research

    if tier == "legend" or not in_agent_context():
        return []
    return validate_plan_research(content, validation, artifacts_dir_from_env())


def _plan_auto_applies(tier: str) -> bool:
    """Return whether the live ``%auto`` state covers plan *tier*."""
    try:
        from sase._plan_gate_metadata import (
            effective_plan_auto_argument,
            plan_auto_covers_tier,
        )
        from sase.main.plan_approve_handler import (
            get_auto_plan_approval_action,
            get_auto_plan_approval_argument,
        )
        from sase.plan_gate import PlanGateTier
    except Exception:
        return False
    try:
        action = get_auto_plan_approval_action()
        if action is None:
            return False
        argument = get_auto_plan_approval_argument()
        return plan_auto_covers_tier(
            cast(PlanGateTier, tier),
            effective_plan_auto_argument(action, argument),
        )
    except Exception:
        return False


def _decision_json_envelope(
    validation: object, tier: str | None = None
) -> dict[str, object] | None:
    """Build the machine-readable Decision Sheet envelope for ``--json``."""
    plan = getattr(validation, "plan", None)
    if plan is None or not getattr(plan, "decisions", ()):
        return None
    try:
        from sase.sdd._plan_display_decisions import pending_decisions_text
        from sase.sdd.plan_decisions import (
            artifacts_dir_from_env,
            build_definitions,
            in_agent_context,
            resolve_binding,
            sheet_binding,
        )
    except Exception:
        return None
    try:
        definitions = build_definitions(validation, artifacts_dir_from_env())
        if not definitions:
            return None
        resolved = resolve_binding(definitions, {}, "auto")
        values = resolved.get("values")
        if not isinstance(values, dict):
            return None
        sheet = sheet_binding(definitions, dict(values), 0)
        sheet_text = pending_decisions_text(sheet).plain
        if tier is None:
            try:
                from sase.main.plan_approve_handler import (
                    get_auto_plan_approval_action,
                )
            except Exception:
                auto_approved = False
            else:
                try:
                    auto_approved = get_auto_plan_approval_action() is not None
                except Exception:
                    auto_approved = False
        else:
            auto_approved = _plan_auto_applies(tier)
        envelope: dict[str, object] = {
            "sheet": sheet,
            "sheet_text": sheet_text,
            "auto_approved": auto_approved,
            "auto_note": (
                "auto-approved: every decision takes its default"
                if auto_approved
                else None
            ),
        }
        if not in_agent_context():
            envelope["quote_verification"] = "quote verification runs at propose"
        return envelope
    except Exception:
        return None


def _apply_decision_host_checks(
    content: str,
    validation: PlanValidationResult,
    path_arg: str,
    tier: str,
    *,
    json_mode: bool = False,
) -> PlanValidationResult:
    """Run Plan Decision host checks for validate."""
    from sase.sdd.plan_decisions import (
        artifacts_dir_from_env,
        in_agent_context,
        validate_host_checks,
    )

    plan = validation.plan
    if plan is None or not getattr(plan, "decisions", cast("Any", ())):
        return validation
    if not in_agent_context():
        if json_mode:
            print("quote verification runs at propose", file=sys.stderr)
        else:
            print("quote verification runs at propose")
        return validation
    artifacts_dir = artifacts_dir_from_env()
    try:
        extra = validate_host_checks(
            content,
            validation,
            artifacts_dir,
            strict_quotes=True,
        )
    except Exception as exc:
        from sase.sdd.plan_validate import PlanDiagnostic, PlanDiagnosticSeverity

        extra = [
            PlanDiagnostic(
                severity=PlanDiagnosticSeverity.ERROR,
                code="decision-host-check-failed",
                field_path="decisions",
                message=f"plan decision host checks failed: {exc}",
                line=None,
            )
        ]
    return with_host_diagnostics(validation, extra)


def _print_decision_summary(
    validation: object, *, tier: str | None = None, to_stdout: bool = True
) -> None:
    """Print the Decision Sheet, plus the auto-approved note under %auto.

    In ``--json`` mode ``to_stdout`` is False so stdout stays one JSON
    document: the sheet and the ``%auto`` note go to stderr while the same
    content also lives inside the JSON envelope. The note prints only when
    the live ``%auto`` state covers the plan tier.
    """
    plan = getattr(validation, "plan", None)
    if plan is None or not getattr(plan, "decisions", ()):
        return
    _print_decision_sheet(validation, to_stdout=to_stdout)
    try:
        if tier is None:
            from sase.main.plan_approve_handler import get_auto_plan_approval_action

            applies = get_auto_plan_approval_action() is not None
        else:
            applies = _plan_auto_applies(tier)
        if applies:
            if to_stdout:
                print("auto-approved: every decision takes its default")
            else:
                print(
                    "auto-approved: every decision takes its default",
                    file=sys.stderr,
                )
    except Exception:
        return


def _print_decision_sheet(validation: object, *, to_stdout: bool = True) -> None:
    """Render the Decision Sheet the reviewer will see; never fails."""
    try:
        from sase.output import console, error_console
        from sase.sdd._plan_display_decisions import pending_decisions_text
        from sase.sdd.plan_decisions import (
            artifacts_dir_from_env,
            build_definitions,
            resolve_binding,
            sheet_binding,
        )
    except Exception:
        return
    try:
        definitions = build_definitions(validation, artifacts_dir_from_env())
        if not definitions:
            return
        resolved = resolve_binding(definitions, {}, "auto")
        values = resolved.get("values")
        if not isinstance(values, dict):
            return
        sheet = sheet_binding(definitions, dict(values), 0)
        out = console if to_stdout else error_console
        out.print(pending_decisions_text(sheet), soft_wrap=True)
    except Exception:
        return


__all__ = ["handle_plan_validate_command"]
