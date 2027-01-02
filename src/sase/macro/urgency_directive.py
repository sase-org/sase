"""The ``%urgency`` directive: how soon a piece of work should start."""

from __future__ import annotations

import re

from sase.core.rust import require_rust_binding

from ._exceptions import DirectiveError
from .role_directive import single_directive_value

_URGENCY_MENTION = re.compile(r"%u(?:rgency)?\b")


def collect_urgency_occurrence(
    prompt: str, match: re.Match[str], current: int | None
) -> tuple[int, int]:
    """Return the launch's level after one ``%urgency`` match, and the match's end.

    The Rust core owns the grammar and refuses a level that differs from *current*.
    """
    raw, match_end = single_directive_value(prompt, match)
    try:
        level = require_rust_binding("merge_urgency_level")(current, raw)
    except ValueError as exc:
        raise DirectiveError(str(exc)) from exc
    return int(level), match_end


def format_urgency_directive(level: int) -> str:
    """Return the directive that gives a prompt *level*."""
    return f"%urgency:{level}"


def set_prompt_urgency(prompt: str, level: int | None) -> str:
    """Return *prompt* with *level* in place of any level that it names itself.

    Without a *level*, the prompt names none.
    """
    from ._directive_edit_core import set_prompt_directive

    directive = None if level is None else format_urgency_directive(level)
    return set_prompt_directive(prompt, {"urgency"}, directive)


def require_urgency_level(level: int | None) -> None:
    """Refuse a level that this machine does not define, and list those it does."""
    if level is None:
        return
    from sase.core.runner_slots.urgency import problem_text, urgency_config

    config = urgency_config()
    if config.problems:
        raise DirectiveError(f"%u:{level} cannot be used. {problem_text(config)}")
    if config.table is None:
        raise DirectiveError(
            f"%u:{level} names an urgency level, but this machine has none. "
            "Define them under `urgency.levels` in sase.yml."
        )
    levels = config.table["levels"]
    if any(item["level"] == level for item in levels):
        return
    known = "; ".join(f"%u:{item['level']} {item['description']}" for item in levels)
    raise DirectiveError(
        f"%u:{level} is not an urgency level of this machine. Its levels are: "
        f"{known}. Define another one under `urgency.levels` in sase.yml."
    )


def require_known_prompt_urgency(prompt: str) -> None:
    """Refuse a launch whose prompt names a level that this machine lacks.

    This reads only what the prompt itself says, before anything starts. The
    runner checks again, with the macros expanded. A prompt for another machine
    is left to that machine, because each one defines its own levels.
    """
    if _URGENCY_MENTION.search(prompt) is None:
        return
    from .directives import extract_prompt_directives

    directives = extract_prompt_directives(prompt)[1]
    if directives.dispatch is None:
        require_urgency_level(directives.urgency_level)


__all__ = [
    "collect_urgency_occurrence",
    "format_urgency_directive",
    "require_known_prompt_urgency",
    "require_urgency_level",
    "set_prompt_urgency",
]
