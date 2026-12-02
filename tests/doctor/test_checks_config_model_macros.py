"""Tests for doctor model macro config checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.doctor.checks_config_macros import check_config_model_macros
from sase.doctor.runner import DoctorContext
from sase.macro.models import InputArg, InputChoice, InputType, Macro


def _doctor_context(tmp_path: Path) -> DoctorContext:
    return DoctorContext(cwd=tmp_path, project=None, sase_home=tmp_path)


def _patch_model_macro_env(
    monkeypatch: pytest.MonkeyPatch,
    macros: dict[str, Macro],
    config: dict[str, object],
) -> None:
    """Inject the macro registry and llm_provider config the guard reads.

    The guard expands each preset (``loader.get_all_macros``), expands any
    nested ``#`` references during that expansion (``processor.get_all_macros``),
    and resolves the final token against ``llm_provider`` config.
    """
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda *_a, **_k: macros)
    monkeypatch.setattr("sase.macro.processor.get_all_macros", lambda *_a, **_k: macros)
    monkeypatch.setattr(
        "sase.llm_provider.config.get_llm_provider_config", lambda: config
    )
    monkeypatch.setattr(
        "sase.llm_provider._registry_resolution.get_llm_provider_config", lambda: config
    )


def test_model_macros_warns_when_prefixed_alias_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A migrated ``%model:@#agy_flash`` preset warns if the alias is missing."""
    macros = {
        "agy_flash": Macro(name="agy_flash", content="agy_flash"),
        "m_agy_flash": Macro(name="m_agy_flash", content="%model:@#agy_flash"),
    }
    _patch_model_macro_env(
        monkeypatch, macros, {"provider": "codex", "model_aliases": {}}
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "WARN"
    assert any(
        row["macro"] == "m_agy_flash"
        and "'@agy_flash' is not a known model alias" in row["message"]
        for row in check.data["problems"]
    )
    assert "'@agy_flash' is not a known model alias" in check.details[0]


def test_model_macros_ok_when_alias_routes_to_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the alias restored, the same preset routes cleanly with no warning."""
    macros = {
        "agy_flash": Macro(name="agy_flash", content="agy_flash"),
        "m_agy_flash": Macro(name="m_agy_flash", content="%model:@#agy_flash"),
    }
    _patch_model_macro_env(
        monkeypatch,
        macros,
        {
            "provider": "codex",
            "model_aliases": {
                "custom": {
                    "agy_flash": {
                        "model": "agy/gemini-3.5-flash-high",
                        "description": "Antigravity flash preset.",
                    }
                }
            },
        },
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "OK"
    assert not check.data["problems"]
    assert check.data["scanned"] == 1


def test_model_macros_flags_bare_alias_with_migration_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A legacy bare alias preset is surfaced instead of silently skipped."""
    macros = {
        "agy_flash": Macro(name="agy_flash", content="agy_flash"),
        "m_agy_flash": Macro(name="m_agy_flash", content="%model:#agy_flash"),
    }
    _patch_model_macro_env(
        monkeypatch,
        macros,
        {
            "provider": "codex",
            "model_aliases": {
                "custom": {
                    "agy_flash": {
                        "model": "agy/gemini-3.5-flash-high",
                        "description": "Antigravity flash preset.",
                    }
                }
            },
        },
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "WARN"
    assert any(
        row["macro"] == "m_agy_flash" and "did you mean @agy_flash" in row["message"]
        for row in check.data["problems"]
    )
    assert "did you mean @agy_flash" in check.details[0]


def test_model_macros_warns_for_unregistered_provider_model_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit ``provider/model`` preset warns for an unregistered provider.

    ``%model:jetski/jetski-default`` names a provider plugin that is not
    installed, so at launch it would silently fall back to the default provider.
    A registered prefix stays OK even when the model id is unknown.
    """
    macros = {
        "m_jet": Macro(name="m_jet", content="%model:jetski/jetski-default"),
        "m_codex": Macro(name="m_codex", content="%model:codex/new-model"),
    }
    _patch_model_macro_env(
        monkeypatch, macros, {"provider": "codex", "model_aliases": {}}
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "WARN"
    assert any(
        row["macro"] == "m_jet"
        and "jetski/jetski-default" in row["message"]
        and "does not resolve to a provider" in row["message"]
        and "fall back to the default provider" in row["message"]
        for row in check.data["problems"]
    )
    assert not any(row["macro"] == "m_codex" for row in check.data["problems"])


def test_model_macros_skips_multi_segment_agent_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Macro swarms are not model presets, even with per-agent models."""
    macros = {
        "m_codex": Macro(name="m_codex", content="%model:codex/gpt-5.6-sol"),
        "research_swarm": Macro(
            name="research_swarm",
            content=(
                "%id:research.cdx %model:codex/gpt-5.6-sol\n"
                "---\n"
                "%id:research.cld %model:claude/opus"
            ),
        ),
    }
    _patch_model_macro_env(
        monkeypatch, macros, {"provider": "codex", "model_aliases": {}}
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "OK"
    assert not check.data["problems"]
    assert check.data["scanned"] == 1


def test_model_macros_flags_retired_worker_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A preset still emitting ``%model:@worker`` is surfaced as a broken preset.

    The worker lane was retired in epic sase-5d phase 4, so ``@worker`` is no
    longer a known alias and the directive parser rejects it outright. The
    doctor still flags the stale preset (WARN) with the parser's message instead
    of silently routing it to the default provider.
    """
    macros = {
        "m_worker": Macro(name="m_worker", content="%model:@worker"),
    }
    _patch_model_macro_env(
        monkeypatch, macros, {"provider": "codex", "model_aliases": {}}
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "WARN"
    assert any(
        row["macro"] == "m_worker"
        and "@worker" in row["message"]
        and "not a known model alias" in row["message"]
        for row in check.data["problems"]
    )


def test_model_macros_validate_alias_override_kwargs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    macros = {
        "m_bad_override": Macro(
            name="m_bad_override",
            content="%model(opus, unknown=sonnet)",
        ),
    }
    _patch_model_macro_env(
        monkeypatch,
        macros,
        {"provider": "codex", "model_aliases": {}},
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "WARN"
    assert "Unknown model alias 'unknown'" in check.details[0]


def test_model_macros_warn_for_unroutable_alias_override_value(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    macros = {
        "m_bad_target": Macro(
            name="m_bad_target",
            content="%model(opus, medium=not-a-model)",
        ),
    }
    _patch_model_macro_env(
        monkeypatch,
        macros,
        {"provider": "codex", "model_aliases": {}},
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "WARN"
    assert "%model(medium=not-a-model)" in check.details[0]


def _enum_audio_macro() -> Macro:
    """An inline ENUM-input macro, so no plugin discovery is needed."""
    return Macro(
        name="audio",
        content="transcript {{ edition }}",
        inputs=[
            InputArg(
                name="edition",
                type=InputType.ENUM,
                choices=(InputChoice(value="brief"), InputChoice(value="full")),
            )
        ],
    )


def test_model_macros_skips_parameterized_nested_enum_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unbound ``{{ }}`` placeholder skips instead of killing the check.

    Regression test for sase-1na: expanding ``#audio(edition={{ audio_edition
    }})`` with the default error path printed and ``sys.exit(1)``-ed, and
    ``SystemExit`` escaped the old ``except Exception`` guard, leaving no JSON.
    """
    macros = {
        "audio": _enum_audio_macro(),
        "research_swarm": Macro(
            name="research_swarm",
            content="#audio(edition={{ audio_edition }})",
        ),
    }
    _patch_model_macro_env(
        monkeypatch, macros, {"provider": "codex", "model_aliases": {}}
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "OK"
    assert not check.data["problems"]
    assert check.data["scanned"] == 0
    assert check.data["skipped_parameterized"] == 1
    assert any("1 parameterized macro(s) skipped" in detail for detail in check.details)


def test_model_macros_warns_for_concrete_preset_that_cannot_expand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concrete preset whose expansion fails still warns."""
    macros = {
        "audio": _enum_audio_macro(),
        "m_surplus": Macro(
            name="m_surplus",
            content="%model:codex/gpt-5 #audio(brief, extra)",
        ),
    }
    _patch_model_macro_env(
        monkeypatch, macros, {"provider": "codex", "model_aliases": {}}
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "WARN"
    assert any(
        row["macro"] == "m_surplus" and "cannot expand" in row["message"]
        for row in check.data["problems"]
    )


def test_model_macros_warns_for_nested_bad_enum_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concrete nested reference with a bad enum value gives a WARN row."""
    macros = {
        "audio": _enum_audio_macro(),
        "m_broken": Macro(
            name="m_broken",
            content="%model:codex/gpt-5 #audio(edition=turbo)",
        ),
    }
    _patch_model_macro_env(
        monkeypatch, macros, {"provider": "codex", "model_aliases": {}}
    )

    check = check_config_model_macros(_doctor_context(tmp_path))

    assert check.status == "WARN"
    assert any(
        row["macro"] == "m_broken"
        and "cannot expand" in row["message"]
        and "turbo" in row["message"]
        for row in check.data["problems"]
    )
