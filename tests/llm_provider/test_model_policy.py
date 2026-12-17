"""Executable policy for the bundled size-alias values.

The shipped catalog stays data-driven through ``models.yml``: these tests
assert the validator's contract (membership, effort support and descent,
redundancy, diagnostics) with synthetic manifests, plus one test that the
shipped bundle itself is valid. Behavioral product claims (Muse
contributor inclusion, Antigravity placement) stay in their dedicated
test modules, not in the generic validator rules.
"""

from __future__ import annotations

import yaml  # type: ignore[import-untyped]

from sase.llm_provider import model_manifest, model_policy
from sase.llm_provider.model_policy import (
    PolicyViolation,
    format_policy_violations,
    validate_manifest_policy,
)


def _parse(data: dict) -> model_manifest.ModelManifest:
    return model_manifest._parse_model_manifest(
        yaml.safe_dump(data, sort_keys=False),
        source="test policy manifest",
    )


def _base_manifest(
    aliases: dict[str, str] | None = None,
    providers: dict | None = None,
) -> model_manifest.ModelManifest:
    default_providers = {
        "claude": {
            "models": ["c-large", "c-small"],
            "tiers": {"large": "c-large", "small": "c-small"},
        },
        "codex": {
            "models": ["x-big", "x-small"],
            "tiers": {"large": "x-big", "small": "x-small"},
        },
        "grok": {
            "models": ["g-7", "g-6"],
            "tiers": {"large": "g-7", "small": "g-6"},
        },
    }
    default_aliases = {
        "xlarge": {
            "target": "claude/c-large@xhigh || codex/x-big@xhigh",
            "description": "xlarge.",
        },
        "large": {
            "target": "claude/c-large@high | codex/x-big@xhigh",
            "description": "large.",
        },
        "medium": {
            "target": "claude/c-small@xhigh | codex/x-small@xhigh",
            "description": "medium.",
        },
        "small": {
            "target": "claude/c-small@high | codex/x-small@high",
            "description": "small.",
        },
        "xsmall": {
            "target": "claude/c-small@medium | codex/x-small@medium",
            "description": "xsmall.",
        },
    }
    if aliases is not None:
        for name, target in aliases.items():
            default_aliases[name] = {"target": target, "description": f"{name}."}
    return _parse(
        {
            "schema_version": 1,
            "providers": providers or default_providers,
            "aliases": default_aliases,
        }
    )


def _messages(violations: tuple[PolicyViolation, ...]) -> str:
    return format_policy_violations(violations)


def test_shipped_policy_is_valid(real_model_alias_defaults: None) -> None:
    manifest = model_manifest.get_model_manifest()
    assert validate_manifest_policy(manifest) == ()


def test_shipped_grok_predecessor_continues_descent(
    real_model_alias_defaults: None,
) -> None:
    manifest = model_manifest.get_model_manifest()
    assert manifest.providers["grok"].supersedes.get("grok-4.7") == "grok-4.6"
    assert validate_manifest_policy(manifest) == ()


def test_typo_names_member_and_suggests_correction() -> None:
    manifest = _base_manifest({"medium": "claude/c-larg@xhigh | codex/x-small@xhigh"})
    violations = validate_manifest_policy(manifest)
    assert any(
        violation.alias == "medium"
        and "c-larg" in violation.member
        and "c-large" in violation.message
        for violation in violations
    )
    assert "Fix:" in _messages(violations)


def test_unsupported_effort_names_supported_levels() -> None:
    manifest = _base_manifest({"medium": "claude/c-small@xhigh | codex/x-small@max"})
    violations = validate_manifest_policy(manifest)
    assert any(
        "codex/x-small@max" in violation.member
        and "unsupported effort" in violation.message
        and "minimal, low, medium, high, xhigh" in violation.message
        for violation in violations
    )


def _agy_gemini_providers() -> dict:
    return {
        "agy": {
            "models": [
                "gemini-4-neon-xhigh",
                "gemini-4-neon-high",
                "gemini-4-neon-medium",
                "gemini-4-neon-low",
                "gemini-4-hydrogen-xhigh",
                "gemini-4-hydrogen-high",
                "gemini-4-hydrogen-medium",
                "gemini-4-hydrogen-low",
                "flash-high",
            ],
            "tiers": {
                "large": "gemini-4-hydrogen-high",
                "small": "gemini-4-hydrogen-low",
            },
        },
        "claude": {
            "models": ["c-large", "c-small"],
            "tiers": {"large": "c-large", "small": "c-small"},
        },
        "codex": {
            "models": ["x-big", "x-small"],
            "tiers": {"large": "x-big", "small": "x-small"},
        },
    }


def test_agy_effort_suffix_is_rejected() -> None:
    providers = {
        "agy": {
            "models": ["flash-high"],
            "tiers": {"large": "flash-high", "small": "flash-high"},
        },
        "claude": {
            "models": ["c-small"],
            "tiers": {"large": "c-small", "small": "c-small"},
        },
    }
    aliases = {
        "xlarge": "claude/c-small@xhigh || agy/flash-high",
        "large": "claude/c-small@high | agy/flash-high",
        "medium": "claude/c-small@medium | agy/flash-high",
        "small": "claude/c-small@low | agy/flash-high",
        "xsmall": "claude/c-small@low | agy/flash-high@high",
    }
    manifest = _base_manifest(dict(aliases), providers=providers)
    violations = validate_manifest_policy(manifest)
    assert any(
        "agy/flash-high@high" in violation.member
        and "no reasoning-effort mechanism" in violation.message
        and "remove the '@high' suffix" in violation.suggestion
        for violation in violations
    )


def test_gemini_family_wrong_start_suggests_xhigh_variant() -> None:
    manifest = _base_manifest(
        {
            "xlarge": "claude/c-large@xhigh | agy/gemini-4-neon-high",
        },
        providers=_agy_gemini_providers(),
    )
    violations = validate_manifest_policy(manifest)
    assert any(
        "gemini-4-neon-high" in violation.member
        and "starts at '@high'" in violation.message
        and "agy/gemini-4-neon-xhigh" in violation.suggestion
        and "@xhigh" not in violation.suggestion.replace("agy/gemini-4-neon-xhigh", "")
        for violation in violations
    )


def test_gemini_family_repeat_rung_is_rejected() -> None:
    manifest = _base_manifest(
        {
            "xlarge": (
                "(claude/c-large@xhigh | agy/gemini-4-neon-xhigh) || codex/x-big@xhigh"
            ),
            "large": (
                "claude/c-large@high | agy/gemini-4-neon-xhigh | codex/x-big@xhigh"
            ),
        },
        providers=_agy_gemini_providers(),
    )
    violations = validate_manifest_policy(manifest)
    assert any(
        "gemini-4-neon-xhigh" in violation.member
        and violation.alias == "large"
        and "'@high'" in violation.message
        and "agy/gemini-4-neon-high" in violation.suggestion
        for violation in violations
    )


def test_gemini_family_skip_suggests_the_missing_variant() -> None:
    manifest = _base_manifest(
        {
            "xlarge": (
                "(claude/c-large@xhigh | agy/gemini-4-neon-xhigh) || codex/x-big@xhigh"
            ),
            "large": (
                "claude/c-large@high | agy/gemini-4-neon-medium | codex/x-big@xhigh"
            ),
        },
        providers=_agy_gemini_providers(),
    )
    violations = validate_manifest_policy(manifest)
    assert any(
        "gemini-4-neon-medium" in violation.member
        and "'@high'" in violation.message
        and "agy/gemini-4-neon-high" in violation.suggestion
        for violation in violations
    )


def test_gemini_family_exhausted_suggests_a_different_model() -> None:
    manifest = _base_manifest(
        {
            "xlarge": "claude/c-large@xhigh | agy/gemini-4-neon-xhigh",
            "large": "claude/c-large@high | agy/gemini-4-neon-high",
            "medium": "claude/c-small@xhigh | agy/gemini-4-neon-medium",
            "small": "claude/c-small@high | agy/gemini-4-neon-low",
            "xsmall": "claude/c-small@medium | agy/gemini-4-neon-low",
        },
        providers=_agy_gemini_providers(),
    )
    violations = validate_manifest_policy(manifest)
    assert any(
        "gemini-4-neon-low" in violation.member
        and violation.alias == "xsmall"
        and "below" in violation.message
        and "swap in a different model" in violation.suggestion
        for violation in violations
    )


def test_explicit_agy_suffix_on_gemini_slug_never_suggests_at_effort() -> None:
    manifest = _base_manifest(
        {
            "xlarge": (
                "(claude/c-large@xhigh | agy/gemini-4-neon-xhigh@xhigh) || "
                "codex/x-big@xhigh"
            ),
        },
        providers=_agy_gemini_providers(),
    )
    violations = validate_manifest_policy(manifest)
    assert any(
        "agy/gemini-4-neon-xhigh@xhigh" in violation.member
        and "no reasoning-effort mechanism" in violation.message
        and "remove the '@xhigh' suffix" in violation.suggestion
        and "add" not in violation.suggestion
        for violation in violations
    )


def test_independent_gemini_families_may_each_start_at_xhigh() -> None:
    manifest = _base_manifest(
        {
            "xlarge": (
                "(claude/c-large@xhigh | agy/gemini-4-neon-xhigh) || codex/x-big@xhigh"
            ),
            "large": (
                "claude/c-large@high | agy/gemini-4-neon-high | codex/x-big@xhigh"
            ),
            "medium": (
                "claude/c-small@xhigh | agy/gemini-4-hydrogen-xhigh | "
                "codex/x-small@xhigh"
            ),
            "small": (
                "claude/c-small@high | agy/gemini-4-hydrogen-high | codex/x-small@high"
            ),
            "xsmall": (
                "claude/c-small@medium | agy/gemini-4-hydrogen-medium | "
                "codex/x-small@medium"
            ),
        },
        providers=_agy_gemini_providers(),
    )
    assert validate_manifest_policy(manifest) == ()


def test_unqualified_agy_slug_does_not_consume_a_rung() -> None:
    manifest = _base_manifest(
        {
            "xlarge": "claude/c-large@xhigh || agy/flash-high",
            "large": "claude/c-large@high | agy/flash-high",
            "medium": "claude/c-small@xhigh | agy/flash-high",
            "small": "claude/c-small@high | agy/flash-high",
            "xsmall": "claude/c-small@medium | agy/flash-high",
        },
        providers=_agy_gemini_providers(),
    )
    assert validate_manifest_policy(manifest) == ()


def test_ordered_fallback_gemini_does_not_consume_a_rung() -> None:
    manifest = _base_manifest(
        {
            "xlarge": "claude/c-large@xhigh || agy/gemini-4-neon-xhigh",
            "large": "agy/gemini-4-neon-xhigh | claude/c-large@high",
            "medium": "claude/c-small@xhigh | agy/gemini-4-hydrogen-xhigh",
            "small": "claude/c-small@high | agy/gemini-4-hydrogen-high",
            "xsmall": "claude/c-small@medium | agy/gemini-4-hydrogen-medium",
        },
        providers=_agy_gemini_providers(),
    )
    assert validate_manifest_policy(manifest) == ()


def test_last_resort_gemini_does_not_consume_a_rung() -> None:
    manifest = _base_manifest(
        {
            "xlarge": (
                "(claude/c-large@xhigh | agy/gemini-4-neon-xhigh) || "
                "agy/gemini-4-hydrogen-xhigh"
            ),
            "large": "claude/c-large@high | agy/gemini-4-neon-high",
            "medium": "claude/c-small@xhigh | agy/gemini-4-hydrogen-xhigh",
            "small": "claude/c-small@high | agy/gemini-4-hydrogen-high",
            "xsmall": "claude/c-small@medium | agy/gemini-4-hydrogen-medium",
        },
        providers=_agy_gemini_providers(),
    )
    assert validate_manifest_policy(manifest) == ()


def test_wrong_rung_suggests_expected_effort() -> None:
    manifest = _base_manifest({"small": "claude/c-small@xhigh | codex/x-small@high"})
    violations = validate_manifest_policy(manifest)
    assert any(
        violation.alias == "small"
        and "c-small@xhigh" in violation.member
        and "'@high'" in violation.message
        for violation in violations
    )


def test_supersedes_predecessor_continues_descent() -> None:
    providers = {
        "grok": {
            "models": ["g-7", "g-6"],
            "supersedes": {"g-7": "g-6"},
            "tiers": {"large": "g-7", "small": "g-6"},
        },
        "claude": {
            "models": ["c-large", "c-small"],
            "tiers": {"large": "c-large", "small": "c-small"},
        },
    }
    manifest = _base_manifest(
        {
            "xlarge": "claude/c-large@xhigh || grok/g-7@xhigh",
            "large": "grok/g-7@xhigh | claude/c-large@high",
            "medium": "grok/g-6@high | claude/c-small@xhigh",
            "small": "grok/g-6@medium | claude/c-small@high",
            "xsmall": "grok/g-6@low | claude/c-small@medium",
        },
        providers=providers,
    )
    assert validate_manifest_policy(manifest) == ()


def test_supersedes_restart_is_rejected() -> None:
    providers = {
        "grok": {
            "models": ["g-7", "g-6"],
            "supersedes": {"g-7": "g-6"},
            "tiers": {"large": "g-7", "small": "g-6"},
        },
        "claude": {
            "models": ["c-large", "c-small"],
            "tiers": {"large": "c-large", "small": "c-small"},
        },
    }
    manifest = _base_manifest(
        {
            "xlarge": "claude/c-large@xhigh || grok/g-7@xhigh",
            "large": "grok/g-7@xhigh | claude/c-large@high",
            "medium": "grok/g-6@xhigh | claude/c-small@xhigh",
            "small": "grok/g-6@medium | claude/c-small@high",
            "xsmall": "grok/g-6@low | claude/c-small@medium",
        },
        providers=providers,
    )
    violations = validate_manifest_policy(manifest)
    assert any(
        "grok/g-6@xhigh" in violation.member and "'@high'" in violation.message
        for violation in violations
    )


def test_broken_supersedes_link_fails_at_load() -> None:
    data = {
        "schema_version": 1,
        "providers": {
            "claude": {
                "models": ["c-large"],
                "supersedes": {"c-large": "missing-model"},
                "tiers": {"large": "c-large", "small": "c-large"},
            },
            "codex": {
                "models": ["x-big"],
                "tiers": {"large": "x-big", "small": "x-big"},
            },
        },
        "aliases": {
            name: {"target": "claude/c-large", "description": f"{name}."}
            for name in ("xsmall", "small", "medium", "large", "xlarge")
        },
    }
    try:
        _parse(data)
    except RuntimeError as exc:
        assert "installation defect" in str(exc)
    else:  # pragma: no cover - loader must reject unknown supersedes
        raise AssertionError("broken supersedes link loaded without error")


def test_single_provider_alias_is_rejected() -> None:
    manifest = _base_manifest({"large": "claude/c-large@high"})
    violations = validate_manifest_policy(manifest)
    assert any(
        violation.alias == "large"
        and "at least two providers" in violation.message
        and "'|' pool" in violation.suggestion
        for violation in violations
    )


def test_non_primary_fallback_members_do_not_consume_rungs() -> None:
    manifest = _base_manifest(
        {
            "xlarge": "claude/c-large@xhigh || codex/x-big@xhigh",
            "large": "codex/x-big@xhigh | claude/c-large@high",
            "medium": "claude/c-small@xhigh | codex/x-small@xhigh",
            "small": "claude/c-small@high | codex/x-small@high",
            "xsmall": "claude/c-small@medium | codex/x-small@medium",
        }
    )
    # codex/x-big appears as a non-primary @xhigh in @xlarge, then again
    # as a primary @xhigh in @large: no rung consumed, no violation.
    assert validate_manifest_policy(manifest) == ()


def test_descent_below_supported_range_is_rejected_not_clamped() -> None:
    manifest = _base_manifest(
        {
            "xlarge": "grok/g-7@xhigh || claude/c-large@xhigh",
            "large": "grok/g-7@high | claude/c-large@high",
            "medium": "grok/g-7@medium | claude/c-small@xhigh",
            "small": "grok/g-7@low | claude/c-small@high",
            "xsmall": "grok/g-7@low | claude/c-small@medium",
        }
    )
    violations = validate_manifest_policy(manifest)
    assert any(
        "grok/g-7" in violation.member
        and ("below" in violation.message or "swap in" in violation.suggestion)
        for violation in violations
    )


def test_supported_efforts_match_provider_cli_mechanics() -> None:
    """The validator's support map must track each provider's CLI args.

    Capability lists live in provider Python code, never in YAML; this
    test fails when a provider gains or loses a level without updating
    ``model_policy._PROVIDER_SUPPORTED_EFFORTS`` alongside it. Muse and
    OpenCode adapter support is intentionally broader than per-model CLI
    acceptance, which the validator states instead of over-claiming.
    """
    from sase.llm_provider import agy, claude, opencode, qwen
    from sase.llm_provider import _grok_invocation
    from sase.llm_provider._codex_instructions import (
        EFFORT_CLI_ARGS as codex_effort_args,
    )
    from sase.llm_provider import muse_provider

    expected = {
        "agy": (),
        "claude": tuple(sorted(claude._EFFORT_CLI_ARGS, key=_rung_index)),
        "codex": tuple(sorted(codex_effort_args, key=_rung_index)),
        "grok": tuple(sorted(_grok_invocation._EFFORT_CLI_ARGS, key=_rung_index)),
        "muse": tuple(sorted(muse_provider.MUSE_EFFORT_CLI_ARGS, key=_rung_index)),
        "opencode": tuple(sorted(opencode._EFFORT_CLI_ARGS, key=_rung_index)),
        "qwen": (),
    }
    assert agy.AgyProvider is not None
    assert qwen.QwenProvider is not None
    assert model_policy._PROVIDER_SUPPORTED_EFFORTS == expected


def _rung_index(level: str) -> int:
    from sase.macro.effort import EFFORT_LEVELS_ORDERED

    return EFFORT_LEVELS_ORDERED.index(level)
