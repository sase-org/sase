"""Resolve launch-time workspace macros before inserting the home default."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.macro.models import Macro


def expand_workspace_macros(segment: str, local_macros: dict[str, Macro]) -> str:
    """Freeze the expansion for both preflight and launch, including local macros.

    Inline macros may supply a VCS ref. Their leading +tags are still rejected
    by the existing late-tag check, and prose mentioning a project stays prose.
    """
    from sase.agent.launch_configured import launch_catalog, remember_launch_targets
    from sase.macro.alt_inspect import alternations
    from sase.macro.processor import (
        LAUNCH_DEFERRED_MACRO_NAMES,
        process_macro_references,
        prompt_may_reference_macro,
    )
    from sase.project_aliases import canonicalize_project_aliases_in_prompt
    from sase.project_tags import reject_project_tag_clusters_after_macro_expansion
    from sase.macro._directive_alt_project import leading_vcs_tag

    if not launch_catalog().configured:
        return segment
    remember_launch_targets(segment)
    segment = canonicalize_project_aliases_in_prompt(segment)
    if "#" not in segment:
        return segment

    # The marker after 'name=' isn't at a macro boundary until its branch
    # becomes a prompt. Expand each branch as a prompt in its own right.
    for group in reversed(alternations(segment)):
        for value in reversed(group.values):
            if "#" in value.text:
                text = expand_workspace_macros(value.text, local_macros)
                segment = (
                    segment[: value.start]
                    + text
                    + segment[value.start + len(value.text) :]
                )

    if not prompt_may_reference_macro(segment, local_macros):
        return segment
    expanded = process_macro_references(
        segment,
        extra_macros=local_macros or None,
        defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
        raise_on_error=True,
    )
    if expanded != segment:
        # Supply a default only to the syntax check, never to execution.
        reject_project_tag_clusters_after_macro_expansion(
            expanded if leading_vcs_tag(segment) else f"#git:home {expanded}"
        )
    return expanded


def prepare_launch_workspaces(
    segments: Sequence[str], local_macros: dict[str, Macro]
) -> list[str]:
    """Expand all segments and preflight the same prompts the launch will run."""
    from sase.agent.launch_configured import (
        launch_catalog,
        preflight_projects,
        prompt_projects,
    )
    from sase.agent.launch_slots import plan_segment_slots
    from sase.macro.read_only import read_only_expansion

    if not launch_catalog().configured:
        preflight_projects(())
        return list(segments)
    expanded = [expand_workspace_macros(s, local_macros) for s in segments]
    # Command substitutions have already run. Planning the repeat/alt axes
    # must never execute them or consume name reservations.
    with read_only_expansion():
        prompts = [
            slot.prompt
            for segment in expanded
            for slot in plan_segment_slots(
                segment, sole=len(expanded) == 1, local_macros=local_macros
            )
        ]
    preflight_projects(prompt_projects(prompts))
    return expanded
