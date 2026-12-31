"""The ``%role`` directive: its value, and the roles that a project defines."""

from __future__ import annotations

import re

from sase.core.rust import require_rust_binding

from ._exceptions import DirectiveError
from ._parsing import find_matching_paren_for_args, parse_args


def collect_role_occurrence(
    prompt: str, match: re.Match[str], current: str | None
) -> tuple[str, int]:
    """Return the launch's role after one ``%role`` match, and the match's end.

    The Rust core owns the grammar and refuses a role that differs from *current*.
    A form without exactly one value goes to it as an empty name.
    """
    raw = ""
    match_end = match.end()
    if match.group(2) is not None:
        paren_end = find_matching_paren_for_args(prompt, match_end - 1)
        if paren_end is not None:
            try:
                values, named = parse_args(prompt[match_end:paren_end])
            except ValueError as exc:
                raise DirectiveError(str(exc)) from exc
            if len(values) == 1 and not named:
                raw = values[0]
            match_end = paren_end + 1
    elif match.group(3) is not None:
        raw = match.group(3).strip("`")
    try:
        role = require_rust_binding("merge_agent_role")(current, raw)
    except ValueError as exc:
        raise DirectiveError(str(exc)) from exc
    return str(role), match_end


def require_project_role(role: str | None, project: str | None) -> None:
    """Refuse a ``%role`` that *project* does not define, and list those it does."""
    if role is None:
        return
    from sase.core.runner_slots import project_roles

    roles = project_roles(project)
    if role in roles:
        return
    where = "this project"
    if project:
        from sase.project_display_names import load_project_ref_display_snapshot

        where = load_project_ref_display_snapshot().label_for_ref(project) or project
    raise DirectiveError(
        f"%role:{role} is not a role of {where}. Its roles are "
        f"{', '.join(sorted(roles))}. Define another one under `roles` in sase.yml."
    )


def require_known_prompt_role(prompt: str, project: str | None) -> None:
    """Refuse a launch whose prompt names a role that *project* lacks.

    This reads only what the prompt itself says, before anything starts. The
    runner checks again, with the macros expanded.
    """
    if "%role" not in prompt:
        return
    from .directives import extract_prompt_directives

    require_project_role(extract_prompt_directives(prompt)[1].agent_role, project)


__all__ = [
    "collect_role_occurrence",
    "require_known_prompt_role",
    "require_project_role",
]
