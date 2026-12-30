"""Checks on an authored SASE block before any of it is rendered."""

from __future__ import annotations

from sase.bead._work_sase_block_errors import (
    SaseBlockCompileError,
    SaseBlockRecipeError,
)
from sase.bead.work_types import VCSLaunchContext
from sase.macro.sase_block import (
    SaseBlockAnalysis,
    SaseBlockProjectRef,
    SaseBlockResolvedDirective,
    SaseBlockResolvedMacro,
)


def verify_project_override_agreement(
    analysis: SaseBlockAnalysis,
    *,
    issue_id: str,
    vcs_context: VCSLaunchContext,
) -> None:
    top_refs: tuple[SaseBlockProjectRef, ...] = analysis.top_level_project_refs
    if not top_refs:
        return

    explicit_identity = analysis.explicit_project_identity
    if explicit_identity is None:
        raise SaseBlockCompileError(
            f"Invalid SASE block project override for task {issue_id}"
        )

    expected_identity = _canonical_project_identity(vcs_context.project_name)
    if explicit_identity != expected_identity:
        first_display = _format_project_ref(top_refs[0])
        raise SaseBlockCompileError(
            f"SASE block project override '{first_display}' resolves to "
            f"{explicit_identity!r}, which disagrees with task {issue_id}'s "
            f"resolved project {vcs_context.project_name!r}"
        )


def _canonical_project_identity(project_name: str) -> str:
    from sase.project_tags.catalog import load_project_tag_catalog

    catalog = load_project_tag_catalog()
    folded = project_name.casefold()
    for target in catalog.targets:
        if (
            target.key.casefold() == folded
            or target.name.casefold() == folded
            or any(alias.casefold() == folded for alias in target.aliases)
        ):
            return target.key
    return project_name


def _format_project_ref(ref: SaseBlockProjectRef) -> str:
    if ref.form == "plus_tag":
        return f"+{ref.target}"
    return f"#{ref.workflow or ref.name}:{ref.target}"


def check_local_macro_trust(
    analysis: SaseBlockAnalysis,
    *,
    project: str | None,
) -> None:
    from sase.macro.local_trust import blocked_local_macro_message

    for macro in analysis.macros:
        message = blocked_local_macro_message(macro.name, project=project)
        if message is not None:
            raise SaseBlockCompileError(
                message, safe_reason="a local macro is not trusted on this machine"
            )


def reject_multi_worker_or_unresolved(
    analysis: SaseBlockAnalysis,
    *,
    task_id: str,
) -> None:
    if analysis.has_unresolved_controls:
        raise SaseBlockRecipeError(
            f"SASE block for task {task_id} has unresolvable routing or "
            "delivery controls",
            safe_reason="the block has controls that cannot be resolved",
        )
    workers: tuple[SaseBlockResolvedMacro, ...] = analysis.worker_macros
    if len(workers) > 1:
        raise SaseBlockRecipeError(
            f"SASE block for task {task_id} names competing workers",
            safe_reason="the block names more than one worker",
        )
    directives: tuple[SaseBlockResolvedDirective, ...] = analysis.directives
    if any(directive.canonical_name == "repeat" for directive in directives):
        raise SaseBlockRecipeError(
            f"Single-worker SASE block for task {task_id} cannot use %repeat fan-out",
            safe_reason="the block repeats its worker",
        )
