"""Typed access to the permanent escalation policy configuration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import logging
from typing import Any

from sase.config.core import load_merged_config

logger = logging.getLogger(__name__)

DEFAULT_ESCALATION_LADDER = (
    "@xsmall",
    "@small",
    "@medium",
    "@large",
    "@xlarge",
)
DEFAULT_ESCALATION_TOP_MODELS = (
    "claude/claude-fable-*",
    "agy/gemini-4-carbon-high",
)
DEFAULT_ESCALATION_STRAND_CAUSES = ("kept", "unclosed")


@dataclass(frozen=True, slots=True)
class EscalationFloorsConfig:
    """Per-trigger floors. A ``None`` floor disables that trigger."""

    question: str | None = "@xlarge"
    tale_plan: str | None = "@large"
    epic_plan: str | None = "@large"
    legend_plan: str | None = "@xlarge"
    strand: str | None = "@xlarge"

    def as_wire(self) -> dict[str, str | None]:
        """Serialize floors for the capability-rung wire policy."""
        return {
            "question": self.question,
            "tale_plan": self.tale_plan,
            "epic_plan": self.epic_plan,
            "legend_plan": self.legend_plan,
            "strand": self.strand,
        }


@dataclass(frozen=True, slots=True)
class EscalationConfig:
    """Validated ``escalation`` policy section."""

    floors: EscalationFloorsConfig = EscalationFloorsConfig()
    ladder: tuple[str, ...] = DEFAULT_ESCALATION_LADDER
    top_models: tuple[str, ...] = DEFAULT_ESCALATION_TOP_MODELS
    respect_pinned_models: bool = True
    strand_causes: tuple[str, ...] = DEFAULT_ESCALATION_STRAND_CAUSES
    strand_chop_enabled: bool = True
    max_incidents_per_session: int = 1


def _rung(raw: object, default: str | None, path: str) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str) and raw.strip():
        value = raw.strip()
        return value if value.startswith("@") else f"@{value}"
    logger.warning("Ignoring invalid %s; using %r", path, default)
    return default


def _string_tuple(
    raw: object,
    default: tuple[str, ...],
    path: str,
    *,
    allow_empty: bool = False,
) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(
        isinstance(item, str) and item.strip() for item in raw
    ):
        if raw is not None:
            logger.warning("Ignoring invalid %s; using its default", path)
        return default
    values = tuple(dict.fromkeys(item.strip() for item in raw))
    if not values and not allow_empty:
        logger.warning("Ignoring empty %s; using its default", path)
        return default
    return values


def get_escalation_config() -> EscalationConfig:
    """Return the effective escalation config, falling back on malformed data."""
    try:
        merged = load_merged_config()
    except Exception:  # noqa: BLE001 - config failure must not break a gate path.
        logger.warning("Failed to load escalation config; using defaults")
        return EscalationConfig()

    raw = merged.get("escalation") if isinstance(merged, Mapping) else None
    if raw is None:
        section: Mapping[str, Any] = {}
    elif isinstance(raw, Mapping):
        section = raw
    else:
        logger.warning("Ignoring invalid escalation config section")
        section = {}

    raw_floors = section.get("floors")
    floors = raw_floors if isinstance(raw_floors, Mapping) else {}
    defaults = EscalationFloorsConfig()
    parsed_floors = EscalationFloorsConfig(
        question=_rung(
            floors.get("question", defaults.question),
            defaults.question,
            "escalation.floors.question",
        ),
        tale_plan=_rung(
            floors.get("tale_plan", defaults.tale_plan),
            defaults.tale_plan,
            "escalation.floors.tale_plan",
        ),
        epic_plan=_rung(
            floors.get("epic_plan", defaults.epic_plan),
            defaults.epic_plan,
            "escalation.floors.epic_plan",
        ),
        legend_plan=_rung(
            floors.get("legend_plan", defaults.legend_plan),
            defaults.legend_plan,
            "escalation.floors.legend_plan",
        ),
        strand=_rung(
            floors.get("strand", defaults.strand),
            defaults.strand,
            "escalation.floors.strand",
        ),
    )

    ladder_raw = section.get("ladder")
    ladder = _string_tuple(
        ladder_raw,
        DEFAULT_ESCALATION_LADDER,
        "escalation.ladder",
    )
    ladder = tuple(value if value.startswith("@") else f"@{value}" for value in ladder)
    top_models = _string_tuple(
        section.get("top_models"),
        DEFAULT_ESCALATION_TOP_MODELS,
        "escalation.top_models",
        allow_empty=True,
    )
    strand_causes = _string_tuple(
        section.get("strand_causes"),
        DEFAULT_ESCALATION_STRAND_CAUSES,
        "escalation.strand_causes",
        allow_empty=True,
    )

    respect_pinned_models = section.get("respect_pinned_models", True)
    if type(respect_pinned_models) is not bool:
        logger.warning("Ignoring invalid escalation.respect_pinned_models")
        respect_pinned_models = True
    strand_chop_enabled = section.get("strand_chop_enabled", True)
    if type(strand_chop_enabled) is not bool:
        logger.warning("Ignoring invalid escalation.strand_chop_enabled")
        strand_chop_enabled = True
    max_incidents = section.get("max_incidents_per_session", 1)
    if type(max_incidents) is not int or max_incidents < 1:
        logger.warning("Ignoring invalid escalation.max_incidents_per_session")
        max_incidents = 1

    return EscalationConfig(
        floors=parsed_floors,
        ladder=ladder,
        top_models=top_models,
        respect_pinned_models=respect_pinned_models,
        strand_causes=strand_causes,
        strand_chop_enabled=strand_chop_enabled,
        max_incidents_per_session=max_incidents,
    )


__all__ = [
    "DEFAULT_ESCALATION_LADDER",
    "DEFAULT_ESCALATION_STRAND_CAUSES",
    "DEFAULT_ESCALATION_TOP_MODELS",
    "EscalationConfig",
    "EscalationFloorsConfig",
    "get_escalation_config",
]
