"""Tests for the provider-neutral ``llm_model_advisories`` hook.

Covers registry normalization (including malformed third-party input), the
Muse Contributor advisory itself, the guard keeping advisory models out of the
tier mapping, and the three surfaces that render an advisory.
"""

from __future__ import annotations

from typing import Any

import pytest

from sase.llm_provider._registry_metadata import provider_metadata
from sase.llm_provider.agy import AgyProvider
from sase.llm_provider.model_label import model_value_text
from sase.llm_provider.model_manifest import provider_tier_model
from sase.llm_provider.muse import MuseProvider
from sase.llm_provider.registry import model_advisory_for, model_advisory_map

_CONTRIBUTORS = (
    "muse-wonder-1.0-contributor",
    "muse-wonder-full-1.0-contributor",
    "muse-spark-1.3-contributor",
    "muse-spark-1.2-contributor",
)
_UNFLAGGED_SIBLING_CONTRIBUTORS = tuple(
    contributor
    for contributor in _CONTRIBUTORS
    if contributor != "muse-wonder-full-1.0-contributor"
)
_ARGON_SLUGS = (
    "gemini-4-argon-high",
    "gemini-4-argon-medium",
    "gemini-4-argon-low",
)
_NEON_SLUGS = (
    "gemini-4-neon-xhigh",
    "gemini-4-neon-high",
    "gemini-4-neon-medium",
    "gemini-4-neon-low",
)
_CARBON_SLUGS = (
    "gemini-4-carbon-high",
    "gemini-4-carbon-medium",
    "gemini-4-carbon-low",
)
_HYDROGEN_SLUGS = (
    "gemini-4-hydrogen-xhigh",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-low",
)
_FLASH38_SLUGS = (
    "gemini-3.8-flash-high",
    "gemini-3.8-flash-medium",
    "gemini-3.8-flash-low",
)
_FLASH_LEGACY_SLUGS = (
    "gemini-3.7-flash-high",
    "gemini-3.7-flash-medium",
    "gemini-3.7-flash-low",
)


class _Plugin:
    """Minimal stand-in for a provider plugin instance."""

    def __init__(self, advisories: Any) -> None:
        self._advisories = advisories

    def llm_provider_name(self) -> str:
        return "fake"

    def llm_model_advisories(self) -> Any:
        return self._advisories


def _advisories_for(value: Any) -> dict[str, dict[str, str]]:
    return provider_metadata("fake", _Plugin(value))["model_advisories"]


# --- Normalization ---------------------------------------------------------


def test_advisory_is_normalized_from_the_hook() -> None:
    advisories = _advisories_for(
        {"m1": {"severity": "warn", "label": "short", "detail": "a sentence"}}
    )

    assert advisories == {
        "m1": {"severity": "warn", "label": "short", "detail": "a sentence"}
    }


def test_provider_without_the_hook_stays_valid() -> None:
    class _Bare:
        def llm_provider_name(self) -> str:
            return "bare"

    metadata = provider_metadata("bare", _Bare())

    assert metadata["model_advisories"] == {}
    assert metadata["provider_name"] == "bare"


def test_raising_hook_degrades_to_no_advisories() -> None:
    class _Boom:
        def llm_model_advisories(self) -> dict[str, dict[str, str]]:
            raise RuntimeError("third-party plugin exploded")

    assert provider_metadata("boom", _Boom())["model_advisories"] == {}


@pytest.mark.parametrize(
    "value",
    [
        None,
        "not-a-dict",
        [("m1", {"label": "x"})],
        {"m1": "not-a-dict"},
        {"m1": {"detail": "no label means nothing to render"}},
        {"m1": {"label": "   "}},
        {"  ": {"label": "blank model id"}},
    ],
)
def test_malformed_advisories_are_dropped_not_raised(value: Any) -> None:
    assert _advisories_for(value) == {}


def test_unknown_severity_degrades_to_info() -> None:
    advisories = _advisories_for({"m1": {"severity": "catastrophe", "label": "x"}})

    assert advisories["m1"]["severity"] == "info"
    assert advisories["m1"]["detail"] == ""


def test_one_bad_entry_does_not_drop_its_siblings() -> None:
    advisories = _advisories_for({"good": {"label": "kept"}, "bad": 7})

    assert set(advisories) == {"good"}


# --- Muse's Contributor advisory ------------------------------------------


@pytest.mark.parametrize("contributor", _CONTRIBUTORS)
def test_muse_flags_the_contributor_model(contributor: str) -> None:
    advisories = MuseProvider().llm_model_advisories()

    assert set(advisories) == set(_CONTRIBUTORS) | {"muse-wonder-full-1.0"}
    assert advisories[contributor]["severity"] == "warn"
    assert advisories[contributor]["label"] == "trains on your data"
    assert contributor.removesuffix("-contributor") in advisories[contributor]["detail"]


@pytest.mark.parametrize("contributor", _CONTRIBUTORS)
def test_registry_publishes_the_contributor_advisory(contributor: str) -> None:
    assert model_advisory_map()[contributor]["label"] == "trains on your data"
    assert model_advisory_for(contributor) is not None
    assert model_advisory_for(None) is None


def test_tier_mapping_never_routes_to_an_advisory_model() -> None:
    """SASE must not opt a user into training terms on their behalf.

    ``small`` phases route directly to the ``@small`` built-in alias, so a
    future cost optimization pointing a tier at the Contributor model would
    silently ship proprietary source into Meta's training corpus.
    """
    advisory_models = set(MuseProvider().llm_model_advisories())

    assert advisory_models
    assert not advisory_models & {
        provider_tier_model("muse", tier) for tier in ("large", "small")
    }


# --- Antigravity Argon advisory -------------------------------------------


@pytest.mark.parametrize("slug", _ARGON_SLUGS)
def test_agy_flags_argon_as_enterprise_only(slug: str) -> None:
    advisories = model_advisory_map()

    assert advisories[slug]["severity"] == "info"
    assert advisories[slug]["label"] == "needs Gemini Enterprise"
    assert "Gemini Enterprise" in advisories[slug]["detail"]


@pytest.mark.parametrize("slug", _NEON_SLUGS)
def test_agy_flags_neon_as_pro_gated(slug: str) -> None:
    advisories = model_advisory_map()

    assert advisories[slug]["severity"] == "info"
    assert advisories[slug]["label"] == "needs Google AI Pro or Ultra"
    assert "Google AI Pro" in advisories[slug]["detail"]


@pytest.mark.parametrize("slug", _CARBON_SLUGS)
def test_agy_flags_carbon_as_pro_gated(slug: str) -> None:
    advisories = model_advisory_map()

    assert advisories[slug]["severity"] == "info"
    assert advisories[slug]["label"] == "needs Google AI Pro or Ultra"
    assert "Google AI Pro" in advisories[slug]["detail"]
    assert "no `-xhigh` variant" in advisories[slug]["detail"]


@pytest.mark.parametrize("slug", _HYDROGEN_SLUGS)
def test_agy_hydrogen_models_carry_no_advisory(slug: str) -> None:
    assert model_advisory_for(slug) is None


@pytest.mark.parametrize("slug", _FLASH38_SLUGS)
def test_agy_flags_flash38_as_enterprise_only(slug: str) -> None:
    advisories = model_advisory_map()

    assert advisories[slug]["severity"] == "info"
    assert advisories[slug]["label"] == "needs Gemini Enterprise"
    assert "Gemini Enterprise" in advisories[slug]["detail"]


@pytest.mark.parametrize("slug", _FLASH_LEGACY_SLUGS)
def test_agy_legacy_flash_models_carry_no_advisory(slug: str) -> None:
    assert model_advisory_for(slug) is None


def test_agy_tier_mapping_never_routes_to_an_advisory_model() -> None:
    """Agy tiers must work for every account, including non-Ultra plans."""
    advisory_models = set(AgyProvider().llm_model_advisories())

    assert advisory_models
    assert not advisory_models & {
        provider_tier_model("agy", tier) for tier in ("large", "small")
    }


# --- Render sites ----------------------------------------------------------


@pytest.mark.parametrize("contributor", _CONTRIBUTORS)
def test_model_picker_row_carries_the_advisory(contributor: str) -> None:
    from sase.ace.tui.modals.model_picker_rows import build_model_rows

    rows = {row.model_id: row for row in build_model_rows() if row.is_model}

    flagged = rows[contributor]
    assert flagged.advisory_label == "trains on your data"
    assert flagged.advisory_severity == "warn"
    assert "⚠ trains on your data" in flagged.label
    assert flagged.description is not None and "train" in flagged.description
    # The detail is searchable, so filtering on the terms finds the row.
    assert any("trains on your data" in term for term in flagged.search_terms)


@pytest.mark.parametrize("contributor", _CONTRIBUTORS)
def test_model_picker_option_renders_the_advisory(contributor: str) -> None:
    from sase.ace.tui.modals.model_picker_options import build_model_options

    options = {
        option.id: str(option.prompt) for option in build_model_options() if option
    }

    assert "⚠ trains on your data" in options[contributor]


@pytest.mark.parametrize("contributor", _CONTRIBUTORS)
def test_model_completion_detail_carries_the_advisory(contributor: str) -> None:
    from sase.macro.model_completion import build_model_completion_catalog

    entries = {
        entry.value: entry
        for entry in build_model_completion_catalog(use_cache=False)
        if entry.kind == "model"
    }

    flagged = entries[contributor]
    assert flagged.advisory_label == "trains on your data"
    assert flagged.advisory_severity == "warn"
    assert "⚠ trains on your data" in flagged.description


@pytest.mark.parametrize("contributor", _CONTRIBUTORS)
def test_model_completion_payload_exposes_the_advisory(contributor: str) -> None:
    from sase.macro.model_completion import model_completion_catalog_payload

    entries = {
        entry["value"]: entry
        for entry in model_completion_catalog_payload()["entries"]  # type: ignore[index]
    }

    assert entries[contributor]["advisory_label"] == "trains on your data"


def test_model_completion_and_lsp_catalog_include_spark_13_metadata() -> None:
    """The payload materializes the catalog consumed by the macro LSP."""
    from sase.macro.model_completion import model_completion_catalog_payload

    entries = {
        entry["value"]: entry
        for entry in model_completion_catalog_payload()["entries"]  # type: ignore[index]
    }

    assert entries["muse-spark-1.3"]["aliases"] == ["spark13"]
    assert entries["muse-spark-1.3"]["advisory_label"] == ""
    assert entries["muse-spark-1.3-contributor"]["aliases"] == ["spark13c"]
    assert (
        entries["muse-spark-1.3-contributor"]["advisory_label"] == "trains on your data"
    )


@pytest.mark.parametrize("contributor", _CONTRIBUTORS)
def test_model_label_marks_an_active_advisory_model(contributor: str) -> None:
    flagged = model_value_text(contributor, "muse", "high")

    assert flagged is not None
    assert flagged.plain == f"MUSE({contributor}) ⚠ @ high"


@pytest.mark.parametrize("contributor", _UNFLAGGED_SIBLING_CONTRIBUTORS)
def test_standard_sibling_has_no_advisory(contributor: str) -> None:
    standard = contributor.removesuffix("-contributor")
    assert model_advisory_for(standard) is None
