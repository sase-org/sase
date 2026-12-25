"""Shared fixtures for macro completion tests."""

from __future__ import annotations

from sase.ace.tui.widgets.macro_arg_assist import MacroAssistEntry, MacroInputHint
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea


def macro_entry(
    name: str,
    *,
    prefix: str = "#",
    kind: str = "macro",
    inputs: tuple[MacroInputHint, ...] = (),
    is_skill: bool = False,
    description: str | None = None,
) -> MacroAssistEntry:
    # Skills carry the namespaced ``skill/foo`` macro reference name while
    # keeping ``foo`` as the provider skill name matched by ``/`` completion.
    reference_name = f"skill/{name}" if is_skill else name
    return MacroAssistEntry(
        name=reference_name,
        insertion=f"{prefix}{reference_name}",
        reference_prefix=prefix,
        kind=kind,
        input_signature=None,
        inputs=inputs,
        content_preview=None,
        description=description,
        is_skill=is_skill,
        skill_name=name if is_skill else None,
    )


def input_hint(
    name: str,
    type_: str,
    *,
    required: bool = True,
    default_display: str | None = None,
    position: int = 0,
) -> MacroInputHint:
    return MacroInputHint(
        name=name,
        type=type_,
        required=required,
        default_display=default_display,
        position=position,
    )


def seed_entries(
    ta: PromptTextArea,
    entries: list[MacroAssistEntry],
    project: str | None = None,
) -> None:
    ta._macro_arg_assist_entries_by_project[project] = entries
