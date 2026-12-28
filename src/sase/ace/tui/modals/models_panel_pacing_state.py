"""Capture pacing alongside the worker's Launch Control routing snapshot."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from sase.llm_provider import (
    AliasView,
    ProviderRoutingContext,
    TemporaryLLMOverride,
    TemporaryProviderDisable,
    TemporaryProviderPriority,
)
from sase.llm_provider.load_balancing import (
    concatenated_selector_members,
    parse_model_alias_selector,
)
from sase.llm_provider.model_alias_policy import BUILTIN_MODEL_ALIAS_NAMES
from sase.llm_provider.model_alias_resolution import (
    normalize_model_alias_reference,
    provider_for_resolved_target,
)
from sase.llm_provider.model_alias_resolution_resolve import (
    resolve_configured_alias_members,
)
from sase.llm_provider.provider_disable import clear_matching_provider_disable
from sase.llm_provider.provider_priority import clear_provider_priority
from sase.llm_provider.temporary_override_state import remove_matching_alias_overrides
from sase.llm_provider.usage.config import get_usage_pacing_settings

from .models_panel_rows import BigEpicPhaseThresholdSettingRow, LaunchModelSettingRow


@dataclass(frozen=True)
class _PacingHandOver:
    """The exact records offered in a single confirmation."""

    overrides: tuple[tuple[str, TemporaryLLMOverride], ...] = ()
    disables: tuple[TemporaryProviderDisable, ...] = ()
    priority: TemporaryProviderPriority | None = None

    @property
    def available(self) -> bool:
        return bool(self.overrides or self.disables or self.priority)

    def labels(self) -> list[str]:
        labels = [override_label(key) for key, _ in self.overrides]
        labels.extend(f"{record.provider} soft disable" for record in self.disables)
        if self.priority:
            labels.append(f"{self.priority.provider} priority")
        return labels


def override_label(key: str) -> str:
    if key.startswith("setting:"):
        return key.removeprefix("setting:").replace("_", " ")
    return f"@{key}"


@dataclass(frozen=True)
class PacingSnapshot:
    enabled: bool = False
    reserve: float = 5
    prefer: tuple[tuple[str, ...], ...] = ()
    providers: tuple[dict[str, Any], ...] = ()
    large_providers: frozenset[str] = frozenset()
    hand_over: _PacingHandOver = _PacingHandOver()
    notice: str = ""


def _uses_size_pool(expression: str, context: ProviderRoutingContext) -> bool:
    """Follow the written target, even when a temporary choice hides its trail."""
    selector = parse_model_alias_selector(expression)
    targets = concatenated_selector_members(selector) if selector else (expression,)
    for target in targets:
        alias, _ = normalize_model_alias_reference(target)
        if not alias:
            continue
        members = resolve_configured_alias_members(alias, routing_context=context)
        if len(members) > 1 and any(
            size in members[0].alias_trail for size in BUILTIN_MODEL_ALIAS_NAMES
        ):
            return True
    return False


def _hand_over(
    context: ProviderRoutingContext,
    views: tuple[AliasView, ...],
    launch_rows: tuple[LaunchModelSettingRow | BigEpicPhaseThresholdSettingRow, ...],
) -> _PacingHandOver:
    overrides = [
        (view.name, view.override)
        for view in views
        if view.kind == "role"
        and view.name in BUILTIN_MODEL_ALIAS_NAMES
        and view.override is not None
        and view.is_overridden
        and _uses_size_pool(f"@{view.name}", context)
    ]
    overrides.extend(
        (row.override_key, row.snapshot.override)
        for row in launch_rows
        if isinstance(row, LaunchModelSettingRow)
        and row.snapshot.override is not None
        and row.is_overridden
        and _uses_size_pool(row.raw_value, context)
    )
    # Only positive manual provenance qualifies. A new automatic source must
    # never be swept up just because it also uses soft mode.
    disables = tuple(
        record
        for record in context.provider_disables.values()
        if record.is_soft and record.source in {"ace", "manual", "cli"}
    )
    return _PacingHandOver(tuple(overrides), disables, context.priority)


def load_pacing_snapshot(
    context: ProviderRoutingContext,
    views: tuple[AliasView, ...],
    launch_rows: tuple[LaunchModelSettingRow | BigEpicPhaseThresholdSettingRow, ...],
) -> PacingSnapshot:
    """Never let a pacing diagnostic prevent ordinary panel use."""
    try:
        settings = get_usage_pacing_settings()

        def providers(size: str) -> tuple[str, ...]:
            return tuple(
                dict.fromkeys(
                    provider
                    for member in resolve_configured_alias_members(
                        size, routing_context=context
                    )
                    if (provider := provider_for_resolved_target(member.target))
                )
            )

        prefer = settings.prefer or tuple((p,) for p in providers("xlarge"))
        snapshot = PacingSnapshot(settings.enabled, settings.reserve_percent, prefer)
        if not settings.enabled:
            return snapshot

        # A priority suppresses routing for every size. Show allowance facts
        # anyway, without attributing any of these preview picks to live rows.
        preview = replace(context, priority=None) if context.priority else context
        projection = preview.usage_pacing
        notice = ""
        if projection is None:
            notice = "Pacing unavailable · normal routing applies"
        elif all(d["reason"] == "no_readings" for d in projection["sizes"].values()):
            notice = "No usable weekly readings · normal routing applies"
        return replace(
            snapshot,
            providers=tuple(projection["providers"]) if projection else (),
            large_providers=frozenset(providers("large")),
            hand_over=_hand_over(context, views, launch_rows),
            notice=notice,
        )
    except Exception as exc:
        return PacingSnapshot(notice=f"Pacing unavailable · {exc}")


def apply_hand_over(expected: _PacingHandOver) -> None:
    """Recheck the list before writing, then compare each store under its lock."""
    from .models_panel_provider_state import load_provider_routing_snapshot

    current = load_provider_routing_snapshot().pacing.hand_over
    if not expected.available or current != expected:
        raise ValueError("Routing changed. Review Hand over again.")
    if expected.overrides and not remove_matching_alias_overrides(
        dict(expected.overrides)
    ):
        raise ValueError("Model overrides changed. Review Hand over again.")
    for record in expected.disables:
        if not clear_matching_provider_disable(record):
            raise ValueError(f"The {record.provider} disable changed and was kept.")
    if expected.priority:
        result = clear_provider_priority(expected=expected.priority)
        if result.status != "changed":
            raise ValueError("Provider priority changed. Review Hand over again.")
