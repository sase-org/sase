"""Model-directive edits for relaunch and CLI restart."""

from __future__ import annotations

from ._directive_edit_core import format_directive_arg, set_prompt_directive


def format_model_directive(model: str, *, short: bool = False) -> str:
    """Return a ``%model`` (or ``%m``) directive for *model*.

    Values containing whitespace or ``,()=`` use parenthesized quoting so
    directive parsers do not split on those delimiters.
    """
    prefix = "%m" if short else "%model"
    if any(ch.isspace() or ch in ",()=" for ch in model):
        return f"{prefix}({format_directive_arg(model)})"
    return f"{prefix}:{model}"


def set_prompt_model(prompt: str, model: str) -> str:
    """Return *prompt* with ``%model`` set to *model*.

    *model* is the same ``[provider/]model[@effort]`` spelling ``%model:``
    accepts. A bare model (``opus``) replaces only ``{"m", "model"}`` and
    leaves a standalone ``%effort:`` / ``%e:`` in place. A combined value
    (``opus@high``) also removes ``{"e", "effort"}`` so the single
    ``%model:opus@high`` directive is the only source of truth.
    """
    from sase.macro.effort import split_model_effort

    _bare_model, effort = split_model_effort(model)
    replacement = format_model_directive(model)
    updated = set_prompt_directive(prompt, {"m", "model"}, replacement)
    if effort is None:
        return updated
    return set_prompt_directive(updated, {"e", "effort"}, None)
