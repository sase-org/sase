"""Uniform ``Model: PROVIDER(model) @ <effort> ← @<alias>`` Rich rendering.

Shared by sase's TUI agent panels and the ``sase agent show`` CLI so the
effective model / provider / reasoning-effort reads identically regardless of
which surface renders it. Alias provenance is a launch-time fact recorded in
metadata and never re-resolved here. This module is intentionally free of
Textual imports so lightweight CLI paths can render the same label without
paying the TUI import cost.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.cells import cell_len
from rich.text import Text

if TYPE_CHECKING:
    from sase.core.runner_slots._capacity_view import CapacityModelIdentity

MODEL_ALIAS_REFERENCE_STYLE = "bold #87D7FF"
MODEL_ALIAS_CONNECTIVE_STYLE = "dim #9E9E9E"


def middle_truncate(value: str, width: int) -> str:
    """Fit *value* to *width* terminal cells, keeping both ends visible."""
    if width <= 0:
        return ""
    if cell_len(value) <= width:
        return value
    if width == 1:
        return "…"
    target = width - 1
    left_target = (target + 1) // 2
    right_target = target - left_target
    left = _take_cells(value, left_target)
    right = _take_cells(value, right_target, from_end=True)
    while cell_len(left) + cell_len(right) > target:
        if cell_len(left) >= cell_len(right) and left:
            left = left[:-1]
        elif right:
            right = right[1:]
        else:
            break
    return f"{left}…{right}"


def _take_cells(value: str, width: int, *, from_end: bool = False) -> str:
    """Take up to *width* terminal cells from *value* (or its end)."""
    if width <= 0:
        return ""
    result = ""
    iterable = reversed(value) if from_end else iter(value)
    for char in iterable:
        if cell_len(result) + cell_len(char) > width:
            break
        result = f"{char}{result}" if from_end else f"{result}{char}"
    return result


def _append_model_alias_provenance(value: Text, model_alias: str | None) -> None:
    """Append the launch-time alias provenance chip, when present."""
    if not model_alias:
        return
    value.append(" ← ", style=MODEL_ALIAS_CONNECTIVE_STYLE)
    value.append(
        f"@{model_alias.lstrip('@')}",
        style=MODEL_ALIAS_REFERENCE_STYLE,
    )


def recorded_model_value_text(
    model: str | None,
    llm_provider: str | None,
    reasoning_effort: str | None = None,
    model_alias: str | None = None,
    advisory_severity: str | None = None,
) -> Text | None:
    """Return the styled ``PROVIDER(model) @ <effort> ← @<alias>`` value.

    This is a pure formatter over recorded facts: it performs no alias or
    provider resolution and no registry lookups beyond memory-only display
    hues. Callers resolve names, gate effort, and look up the advisory first
    (see :func:`model_value_text`), so the grammar stays single-sourced.

    Args:
        model: Recorded model name string (legacy ``claude/opus``-style
            values pass through untouched).
        llm_provider: Recorded provider name, or None for the plain fallback.
        reasoning_effort: Recorded effort level, already gated by the caller.
        model_alias: Bare launch-time alias name, rendered verbatim.
        advisory_severity: Advisory severity recorded for the model, or None.

    Returns:
        The styled value, or None when ``model`` is falsy.
    """
    if not model:
        return None

    provider = llm_provider
    value = Text()

    if provider == "claude":
        # Hotrod theme: flame orange for name, amber/gold for model
        value.append("CLAUDE", style="bold #FF5F00")
        value.append("(", style="#D75F00")
        value.append(model, style="#FFAF00")
        value.append(")", style="#D75F00")
    elif provider == "codex":
        # OpenAI theme: chartreuse/lime for name, lighter lime for model
        value.append("CODEX", style="bold #87FF00")
        value.append("(", style="#5FAF00")
        value.append(model, style="#AFFF5F")
        value.append(")", style="#5FAF00")
    elif provider:
        from sase.llm_provider.registry import provider_cli_status_color_map_memory

        color = provider_cli_status_color_map_memory().get(provider, "#AF87D7")
        value.append(provider.upper(), style=f"bold {color}")
        value.append("(", style=color)
        value.append(model, style=color)
        value.append(")", style=color)
    else:
        from sase.llm_provider.registry import format_provider_model_label

        value.append(format_provider_model_label(provider, model), style="#AF87D7")

    # An advisory-flagged model is marked for the run's whole life, not just at
    # selection time, so agent rows and status surfaces keep showing what the
    # run agreed to. The glyph alone keeps these width-constrained surfaces
    # stable; the model picker carries the full sentence.
    if advisory_severity is not None:
        from sase.llm_provider.registry import (
            model_advisory_color,
            model_advisory_marker,
        )

        value.append(" ")
        value.append(
            model_advisory_marker(advisory_severity),
            style=f"bold {model_advisory_color(advisory_severity)}",
        )

    if reasoning_effort:
        value.append(" @ ", style="#878787")
        value.append(reasoning_effort, style="bold #AF87FF")
    _append_model_alias_provenance(value, model_alias)

    return value


def model_value_text(
    model: str | None,
    llm_provider: str | None,
    reasoning_effort: str | None = None,
    model_alias: str | None = None,
) -> Text | None:
    """Return the styled ``PROVIDER(model) @ <effort> ← @<alias>`` value.

    Format: ``PROVIDER(model)`` with provider-specific colors, plus a uniform
    ``@ <effort>`` suffix (identical across every provider) when an effective
    reasoning effort is set, plus ``← @<alias>`` when metadata recorded that
    the launch used a model alias. Alias provenance is rendered verbatim and
    never re-resolved here. Falls back to plain model display when the provider
    is unknown.

    Args:
        model: Model name string (e.g., "opus", "gemini-3.6-flash-high").
        llm_provider: Provider name (e.g., "claude", "agy"), or None.
        reasoning_effort: Effective reasoning-effort level (e.g. "xhigh"), or
            None to omit the suffix.
        model_alias: Bare launch-time alias name, or None to omit the
            provenance chip.

    Returns:
        The styled value, or None when ``model`` is falsy.
    """
    if not model:
        return None

    # Infer provider from model name if not explicitly stored
    provider = llm_provider
    if not provider:
        from sase.llm_provider.registry import resolve_model_provider

        resolved_provider, resolved_model = resolve_model_provider(model)
        if resolved_provider:
            provider = resolved_provider
            model = resolved_model
    else:
        from sase.llm_provider.config import resolve_model_alias

        resolved_model = resolve_model_alias(model)
        prefix, sep, rest = resolved_model.partition("/")
        if sep and prefix == provider:
            model = rest
        elif not sep:
            model = resolved_model

    # Preserve effort for providers with unknown capability, but suppress a
    # recorded level when the provider explicitly says it cannot apply it.
    from sase.llm_provider.registry import provider_supported_reasoning_efforts

    supported_efforts = provider_supported_reasoning_efforts(provider)
    if reasoning_effort and not (
        supported_efforts is None or reasoning_effort in supported_efforts
    ):
        reasoning_effort = None

    advisory_severity: str | None = None
    from sase.llm_provider.registry import model_advisory_for

    advisory = model_advisory_for(model)
    if advisory is not None:
        severity = advisory.get("severity")
        advisory_severity = severity if isinstance(severity, str) else None

    return recorded_model_value_text(
        model, provider, reasoning_effort, model_alias, advisory_severity
    )


def compact_model_token(
    identity: CapacityModelIdentity | Any | None,
    *,
    show_effort: bool = True,
    max_cells: int | None = None,
    planned: bool = False,
    dark: bool = True,
) -> Text:
    """Return the one-line ``slug[@effort][ ⚠]`` row token for an identity.

    The slug renders in the provider's subject hue and ``@effort`` in its
    detail hue — the same two-tone recipe as ``build_calm_default_pill`` —
    with a trailing ``⚠`` only for ``warning`` severity (info advisories stay
    off rows). Middle-truncation applies to the slug alone so ``@effort`` and
    ``⚠`` always survive. ``planned`` uses recessive styling throughout.
    ``dark=False`` picks light-theme-safe hues (the ``secondary_style`` tier
    of :func:`provider_style_for`). An unknown identity renders a dim ``—``.
    No provider emoji is ever added.
    """
    model = getattr(identity, "model", None)
    if not isinstance(model, str) or not model:
        return Text("—", style="dim")
    provider = getattr(identity, "provider", None)
    if not isinstance(provider, str) or not provider:
        provider = None
    qualified = bool(getattr(identity, "qualified", False))
    slug = f"{provider}/{model}" if qualified and provider else model
    if max_cells is not None:
        slug = middle_truncate(slug, max_cells)

    from sase.integrations.provider_palette import (
        provider_style_for,
        provider_text_palette,
    )

    if dark:
        palette = provider_text_palette(provider)
        subject_style = palette.subject_style
        detail_style = palette.detail_style
    else:
        secondary = provider_style_for(provider).secondary_style
        subject_style = secondary
        detail_style = secondary if secondary.startswith("dim") else f"dim {secondary}"
    if planned:
        subject_style = detail_style

    text = Text(slug, style=subject_style)
    effort = getattr(identity, "effort", None)
    if show_effort and isinstance(effort, str) and effort:
        text.append(f"@{effort}", style=detail_style)
    if getattr(identity, "advisory_severity", None) == "warning":
        from sase.llm_provider.registry import model_advisory_color

        warning_color = model_advisory_color("warning")
        warning_style = f"dim {warning_color}" if planned else f"bold {warning_color}"
        text.append(" ⚠", style=warning_style)
    return text


def append_model_field(
    header_text: Text,
    model: str | None,
    llm_provider: str | None,
    reasoning_effort: str | None = None,
    model_alias: str | None = None,
) -> None:
    """Append the Model field with provider-themed styling.

    Args:
        header_text: Rich Text object to append to.
        model: Model name string (e.g., "opus", "gemini-3.6-flash-high").
        llm_provider: Provider name (e.g., "claude", "agy"), or None.
        reasoning_effort: Effective reasoning-effort level (e.g. "xhigh"), or
            None to omit the suffix.
        model_alias: Bare launch-time alias name, or None to omit the
            provenance chip.
    """
    value = model_value_text(model, llm_provider, reasoning_effort, model_alias)
    if value is None:
        return
    header_text.append("Model: ", style="bold #87D7FF")
    header_text.append_text(value)
    header_text.append("\n")
