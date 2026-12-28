"""Description-strip rendering for Models panel rows."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from rich.text import Text

from sase.ace.tui.models.agent_runner_slots import format_capacity_value
from sase.ace.tui.model_alias_styles import append_pool_weight
from sase.llm_provider import AliasView, BucketView
from sase.llm_provider.usage.hints import (
    capacity_hint_style,
    member_capacity_hint,
    model_id_from_target,
    providers_by_name,
)
from sase.llm_provider.usage.peek import cached_usage_peek

from .models_panel_pacing_rendering import pacing_description
from .models_panel_rendering_layout import (
    _DESCRIPTION_MISSING_STYLE,
    _DESCRIPTION_STYLE,
    _PAUSED_OVERRIDE_TAG_STYLE,
    _POOL_AVAILABLE_STYLE,
    _POOL_UNAVAILABLE_STYLE,
    _WARNING_STYLE,
)
from .models_panel_rows import (
    BigEpicPhaseThresholdSettingRow,
    DefaultEffortSettingRow,
    LaunchModelSettingRow,
    ModelsPanelDisplayRow,
    RunnerLimitSettingRow,
)

_POOL_SOFT_STYLE = "bold #FFD75F"
_POOL_PRIORITY_STYLE = "bold #87D7FF"
_POOL_BACKUP_STYLE = "#87AFC7"

_CUSTOM_ALIASES_PATH = "llm_provider.model_aliases.custom"
_BUILTIN_ALIASES_PATH = "llm_provider.model_aliases.builtin"


def custom_builtin_shadow_warning_message(names: Iterable[str]) -> str:
    """Return actionable opening-toast text for misplaced builtin aliases."""
    aliases = tuple(f"@{name}" for name in sorted(names))
    if len(aliases) == 1:
        return (
            f"Builtin alias {aliases[0]} is configured under {_CUSTOM_ALIASES_PATH}. "
            f"Move its model value from {_CUSTOM_ALIASES_PATH} to "
            f"{_BUILTIN_ALIASES_PATH}."
        )
    return (
        f"Builtin aliases {', '.join(aliases)} are configured under "
        f"{_CUSTOM_ALIASES_PATH}. Move each custom entry's model value from "
        f"{_CUSTOM_ALIASES_PATH} to {_BUILTIN_ALIASES_PATH}."
    )


def _custom_builtin_shadow_description(names: Iterable[str]) -> Text:
    """Return the two-line persistent warning for highlighted problem rows."""
    aliases = tuple(f"@{name}" for name in sorted(names))
    noun = "alias" if len(aliases) == 1 else "aliases"
    pronoun = "its model value" if len(aliases) == 1 else "their model values"
    text = Text(style=_WARNING_STYLE, no_wrap=True, overflow="ellipsis")
    text.append(f"! Misplaced builtin {noun}: {', '.join(aliases)}")
    text.append(
        f"\nMove {pronoun} from {_CUSTOM_ALIASES_PATH} to {_BUILTIN_ALIASES_PATH}."
    )
    return text


def _format_provider_model(provider: str | None, model: str, effort: str | None) -> str:
    label = f"{provider.upper()}({model})" if provider else model
    return f"{label} @ {effort}" if effort else label


def _description_text_for_launch_setting(row: LaunchModelSettingRow) -> Text:
    snapshot = row.snapshot
    text = Text()
    if row.is_override_paused:
        disable = snapshot.override_paused_by_provider_disable
        assert disable is not None
        text.append(
            f"Stored override is paused because {disable.provider.upper()} is disabled.",
            style=_PAUSED_OVERRIDE_TAG_STYLE,
        )
        text.append(
            f"\nConfigured {snapshot.config_path}: {snapshot.raw_value}", style="dim"
        )
        return text
    if snapshot.pacing:
        return pacing_description(snapshot.pacing)
    text.append(row.detail, style=_DESCRIPTION_STYLE)
    text.append("\n")
    text.append(f"{snapshot.config_path}: {snapshot.raw_value}", style="dim")
    text.append(" · effective ", style="dim")
    text.append(
        _format_provider_model(snapshot.provider, snapshot.model, snapshot.effort),
        style="dim",
    )
    if snapshot.override is not None:
        text.append(" · temporary override active", style="bold #AF87FF")
    return text


def _description_text_for_default_effort(
    row: DefaultEffortSettingRow,
    *,
    now: float,
) -> Text:
    text = Text()
    override = row.snapshot.active_override(now)
    if override is not None:
        text.append(
            "Temporary launch-default effort override.", style=_DESCRIPTION_STYLE
        )
        text.append("\nconfigured: ", style="dim")
        text.append(row.snapshot.configured_effort or "provider default", style="dim")
        return text
    text.append(
        "Default reasoning effort for launches without explicit effort.",
        style=_DESCRIPTION_STYLE,
    )
    text.append("\nconfigured: ", style="dim")
    text.append(row.snapshot.configured_effort or "provider default", style="dim")
    return text


def _description_text_for_runner_limit(
    row: RunnerLimitSettingRow,
    *,
    now: float,
) -> Text:
    text = Text()
    override = row.snapshot.active_override(now)
    configured = format_capacity_value(float(row.snapshot.configured_limit))
    if override is not None:
        text.append("Temporary runner-capacity override.", style=_DESCRIPTION_STYLE)
        text.append(f"\nconfigured: {configured} capacity units", style="dim")
        return text
    text.append(
        "Maximum weighted agent capacity admitted locally.",
        style=_DESCRIPTION_STYLE,
    )
    text.append(f"\nconfigured: {configured} capacity units", style="dim")
    return text


def _description_text_for_threshold(row: BigEpicPhaseThresholdSettingRow) -> Text:
    text = Text()
    text.append(
        "Epics with "
        f"{row.threshold} or more authored phases use the big epic lander; "
        "smaller epics use the regular epic lander.",
        style=_DESCRIPTION_STYLE,
    )
    text.append(f"\n{row.config_path}: {row.threshold}", style="dim")
    return text


def description_text_for_view(
    view: AliasView | None,
    default_effort: str | None = None,
    *,
    usage_providers: Sequence[Mapping[str, Any]] | None = None,
) -> Text:
    """Return the two-line description strip content for *view*."""
    if view is None:
        return Text("", style=_DESCRIPTION_STYLE)
    if view.is_custom_builtin_shadow:
        return _custom_builtin_shadow_description((view.name,))
    if view.pacing and view.override is None:
        return pacing_description(view.pacing)
    text = Text()
    if view.is_override_paused:
        disable = view.override_paused_by_provider_disable
        assert disable is not None
        provider = disable.provider.upper()
        if view.override is not None:
            target = f"{view.override.provider}/{view.override.model}"
            if view.override.effort:
                target = f"{target}@{view.override.effort}"
        else:
            target = provider
        text.append(
            f"Stored override {target} is paused because {provider} is disabled.",
            style=_PAUSED_OVERRIDE_TAG_STYLE,
        )
        if disable.expires_at is None:
            text.append("\nIt resumes when the provider is enabled.", style="dim")
        else:
            text.append(
                "\nIt resumes when the provider disable expires or is cleared.",
                style="dim",
            )
    elif view.description:
        text.append(view.description, style=_DESCRIPTION_STYLE)
    elif view.kind == "user":
        text.append(
            "no description - set "
            f"llm_provider.model_aliases.custom.{view.name}.description",
            style=_DESCRIPTION_MISSING_STYLE,
        )
    if view.selector_members:
        usage_by_name = _usage_provider_index(usage_providers)
        if text:
            text.append("\n")
        label = "pool" if view.selector_mode == "round_robin" else "fallback"
        suspended = view.is_overridden
        if suspended:
            label = f"{label} (suspended by override)"
        text.append(f"{label}: ", style="dim")
        for index, member in enumerate(view.selector_members):
            if index:
                previous = view.selector_members[index - 1]
                if member.last_resort and not previous.last_resort:
                    text.append(" · fallback: ", style="dim")
                else:
                    text.append(" · ", style="dim")
            if member.selected and not suspended:
                if not member.valid or member.sparing:
                    arrow_style = _POOL_SOFT_STYLE
                else:
                    arrow_style = f"bold {'#87D787' if member.available else '#D78787'}"
                text.append("→ ", style=arrow_style)
            if member.valid:
                target = member.target
                if member.effort:
                    target = f"{target}@{member.effort}"
                if member.sparing:
                    marker = "✓" if member.selected else "×"
                    style = _member_sparing_style(member, suspended=suspended)
                else:
                    marker = "✓" if member.available else "×"
                    dimmed = suspended or not member.selected
                    if "priority" in member.provenance:
                        style = "dim #87D7FF" if dimmed else _POOL_PRIORITY_STYLE
                    else:
                        color = (
                            _POOL_AVAILABLE_STYLE
                            if member.available
                            else _POOL_UNAVAILABLE_STYLE
                        )
                        style = f"dim {color}" if dimmed else color
                suffix = _member_routing_suffix(member)
                text.append(f"{marker} {target}{suffix}", style=style)
                _append_member_capacity(text, member, usage_by_name)
            else:
                style = (
                    "dim #FFD75F"
                    if suspended or not member.selected
                    else _WARNING_STYLE
                )
                text.append(f"! {member.value}", style=style)
            append_pool_weight(text, member.weight)
    elif view.effort:
        if text:
            text.append("\n")
        text.append(f"effort: {view.effort}", style="dim")
        if view.override is None and view.reference_effort is not None:
            reference = view.references or view.implicit_fallback
            if reference is not None:
                text.append(
                    f" (via @{reference}@{view.reference_effort})",
                    style="dim",
                )
        if default_effort is None:
            text.append(" · no default configured", style="dim")
        elif view.effort == default_effort:
            text.append(" · matches default", style="dim")
        else:
            text.append(
                f" · overrides default {default_effort}",
                style="dim",
            )
    return text


def _usage_provider_index(
    usage_providers: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Mapping[str, Any]]:
    """Index usage snapshots without touching selector state or the store lock."""
    if usage_providers is None:
        usage_providers, _eligible = cached_usage_peek()
    return providers_by_name(usage_providers)


def _append_member_capacity(
    text: Text,
    member: object,
    usage_by_name: Mapping[str, Mapping[str, Any]],
) -> None:
    """Append one member's capacity hint; never combines pool percentages."""
    provider = getattr(member, "provider", None)
    target = str(getattr(member, "target", "") or "")
    if not isinstance(provider, str) or not target:
        return
    hint = member_capacity_hint(
        usage_by_name.get(provider),
        model_id_from_target(target),
    )
    if hint is None:
        return
    text.append(
        f"  {hint.marker} {hint.label}",
        style=capacity_hint_style(hint.kind),
    )


def _member_routing_suffix(member: object) -> str:
    """Return the user-facing routing suffix for a selector member."""
    provenance = getattr(member, "provenance", ())
    if "priority" in provenance:
        return " priority"
    if "priority_backup" in provenance:
        return " backup"
    return ""


def _member_sparing_style(member: object, *, suspended: bool) -> str:
    """Return the correct style for sparing selector members."""
    provenance = getattr(member, "provenance", ())
    if "priority_backup" in provenance:
        style = _POOL_BACKUP_STYLE
    else:
        style = _POOL_SOFT_STYLE
    return f"dim {style}" if suspended else style


def _description_text_for_bucket(bucket: BucketView) -> Text:
    """Return the two-line description and effective-model mix for *bucket*."""
    if bucket.custom_builtin_shadow_names:
        return _custom_builtin_shadow_description(bucket.custom_builtin_shadow_names)
    text = Text()
    if bucket.description:
        text.append(bucket.description, style=_DESCRIPTION_STYLE)
    else:
        text.append(
            "no description - set "
            f"llm_provider.model_aliases.buckets.{bucket.name}.description",
            style=_DESCRIPTION_MISSING_STYLE,
        )
    text.append("\n")
    text.append(
        " · ".join(f"{model} ×{count}" for model, count in bucket.model_counts),
        style="dim",
    )
    return text


def description_text_for_row(
    row: ModelsPanelDisplayRow | None,
    default_effort: str | None = None,
    *,
    now: float = 0.0,
) -> Text:
    """Dispatch Models-panel description rendering by row type."""
    if isinstance(row, LaunchModelSettingRow):
        return _description_text_for_launch_setting(row)
    if isinstance(row, DefaultEffortSettingRow):
        return _description_text_for_default_effort(row, now=now)
    if isinstance(row, RunnerLimitSettingRow):
        return _description_text_for_runner_limit(row, now=now)
    if isinstance(row, BigEpicPhaseThresholdSettingRow):
        return _description_text_for_threshold(row)
    if isinstance(row, BucketView):
        return _description_text_for_bucket(row)
    return description_text_for_view(row, default_effort)
