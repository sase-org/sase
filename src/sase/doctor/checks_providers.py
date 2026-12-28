"""LLM provider check registry and shared helpers for ``sase doctor``."""

from __future__ import annotations

import shutil
import time
from collections.abc import Mapping, Sequence
from typing import Any, TYPE_CHECKING

from sase.agent_clis.detect import detect_agent_cli_statuses, resolve_executable
from sase.agent_clis.models import AgentCliStatus, InstallMethod
from sase.diagnostics import CheckSpec, DiagnosticCheck
from sase.install_remedy import reinstall_remedy
from sase.llm_provider import registry as llm_registry
from sase.llm_provider.config import get_llm_provider_config
from sase.llm_provider.temporary_override import get_active_temporary_override
from sase.llm_provider.usage.config import get_usage_metrics_settings
from sase.llm_provider.usage.presentation import duration_label
from sase.llm_provider.usage.refresh import eligible_usage_providers
from sase.llm_provider.usage.store import (
    ProviderUsageStateError,
    load_provider_usage,
    provider_usage_state_path,
)

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext


_PROVIDER_SETUP_FALLBACKS: dict[str, dict[str, str]] = {
    "claude": {
        "tool": "Claude Code",
        "install": "npm install -g @anthropic-ai/claude-code",
        "auth": "run `claude` and complete the login flow",
    },
    "codex": {
        "tool": "Codex CLI",
        "install": "npm install -g @openai/codex",
        "auth": "run `codex login`",
    },
    "fakey": {
        "tool": "Fakey",
        "install": "bundled with SASE — nothing to install",
        "auth": "no authentication required",
    },
    "grok": {
        "tool": "Grok Build",
        "install": "npm install -g @xai-official/grok",
        "auth": (
            "run `grok login` (or `grok login --device-code` on a headless "
            "host), or set XAI_API_KEY"
        ),
    },
    "muse": {
        "tool": "Muse Code",
        "install": "run `sase agent-cli install muse`",
        "auth": "run `muse login`, or set META_API_KEY",
    },
    "opencode": {
        "tool": "OpenCode",
        "install": "install from https://opencode.ai/docs",
        "auth": "run `opencode auth login`",
    },
    "qwen": {
        "tool": "Qwen Code",
        "install": "npm install -g @qwen-code/qwen-code",
        "auth": "run `qwen` and complete the login flow",
    },
    "agy": {
        "tool": "Antigravity CLI",
        "install": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
        "auth": "run `agy` and complete the login/trust onboarding",
    },
}

_AUTH_NOT_VERIFIED = (
    "auth: not verified (doctor is read-only and does not call provider APIs)"
)
_AUTH_EVIDENCE_ONLY = "auth: offline evidence only; token validity was not verified"
_RERUN_LLM_DEFAULT = "Rerun `sase doctor -C llm.default -v` before `sase run`."
_RERUN_LLM_AUTH = "Rerun `sase doctor -C llm.auth -v` before `sase run`."


def provider_check_specs(context: DoctorContext) -> tuple[CheckSpec, ...]:
    """Return default LLM provider check specs."""
    from sase.doctor.checks_providers_pacing import check_llm_pacing

    return (
        CheckSpec(
            id="llm.registry",
            group="llm",
            title="LLM provider registry",
            runner=_check_llm_registry,
        ),
        CheckSpec(
            id="llm.model_policy",
            group="llm",
            title="Shipped model policy",
            runner=_check_llm_shipped_model_policy,
        ),
        CheckSpec(
            id="llm.default",
            group="llm",
            title="Default LLM provider",
            runner=lambda: _check_llm_default(context),
        ),
        CheckSpec(
            id="llm.auth",
            group="llm",
            title="Default LLM provider auth",
            runner=lambda: _check_llm_auth(context),
        ),
        CheckSpec(
            id="llm.cli_shadow",
            group="llm",
            title="Agent CLI install shadows",
            runner=lambda: _check_llm_cli_shadow(context),
        ),
        CheckSpec(
            id="llm.model_advisory",
            group="llm",
            title="Model advisories",
            runner=_check_llm_model_advisory,
        ),
        CheckSpec(
            id="llm.usage",
            group="llm",
            title="Subscription usage cache",
            runner=lambda: _check_llm_usage(context),
        ),
        CheckSpec(
            id="llm.pacing",
            group="llm",
            title="Weekly usage pacing",
            runner=check_llm_pacing,
        ),
    )


def _check_llm_registry() -> DiagnosticCheck:
    from sase.doctor.checks_providers_registry import check_llm_registry

    return check_llm_registry()


def _check_llm_shipped_model_policy() -> DiagnosticCheck:
    from sase.doctor.checks_providers_registry import (
        check_llm_shipped_model_policy,
    )

    return check_llm_shipped_model_policy()


def _check_llm_default(context: DoctorContext) -> DiagnosticCheck:
    from sase.doctor.checks_providers_default import check_llm_default

    return check_llm_default(context)


def _check_llm_auth(context: DoctorContext) -> DiagnosticCheck:
    from sase.doctor.checks_providers_auth import check_llm_auth

    return check_llm_auth(context)


def _check_llm_cli_shadow(context: DoctorContext) -> DiagnosticCheck:
    """WARN when PATH/NVM_BIN hide a second agent CLI at a different version."""
    try:
        payload = llm_registry.get_llm_metadata_payload()
        providers = providers_from_payload(payload)
    except Exception as exc:  # noqa: BLE001 - report registry failures.
        return DiagnosticCheck(
            id="llm.cli_shadow",
            group="llm",
            status="ERROR",
            title="Agent CLI install shadows",
            summary="agent CLI shadow detection could not inspect registry metadata",
            details=(f"{type(exc).__name__}: {exc}",),
            next_steps=(
                "Run `sase doctor -C llm.registry` and fix provider registry errors first.",
            ),
            data={"error": f"{type(exc).__name__}: {exc}"},
        )

    try:
        statuses = detect_agent_cli_statuses(providers, env=context.env)
    except Exception as exc:  # noqa: BLE001 - doctor should report, not crash.
        return DiagnosticCheck(
            id="llm.cli_shadow",
            group="llm",
            status="ERROR",
            title="Agent CLI install shadows",
            summary="agent CLI shadow detection failed",
            details=(f"{type(exc).__name__}: {exc}",),
            next_steps=("Run `sase agent-cli list` to inspect provider CLIs.",),
            data={"error": f"{type(exc).__name__}: {exc}"},
        )

    skewed = tuple(status for status in statuses if status.has_version_skew)
    details = _cli_shadow_details(skewed)
    data = {
        "providers": [
            {
                "name": status.name,
                "executable": status.executable,
                "installed_version": status.installed_version,
                "other_installs": [
                    {
                        "executable": item.executable,
                        "version": item.version,
                        "version_error": item.version_error,
                    }
                    for item in status.other_installs
                ],
                "version_skew": status.has_version_skew,
            }
            for status in statuses
            if status.other_installs
        ]
    }
    if skewed:
        return DiagnosticCheck(
            id="llm.cli_shadow",
            group="llm",
            status="WARN",
            title="Agent CLI install shadows",
            summary=(
                "agent CLI installs have version skew between PATH copies"
                if len(skewed) > 1
                else f"{skewed[0].name} has version-skewed shadowed installs"
            ),
            details=details,
            next_steps=(
                "Run `sase agent-cli list` to inspect extra installs.",
                "Remove the stale copy, or pin SASE_<PROVIDER>_PATH for the affected provider.",
            ),
            data=data,
        )
    return DiagnosticCheck(
        id="llm.cli_shadow",
        group="llm",
        status="OK",
        title="Agent CLI install shadows",
        summary="No shadowed agent CLI installs with version skew.",
        data=data,
    )


def _cli_shadow_details(statuses: Sequence[AgentCliStatus]) -> tuple[str, ...]:
    rows: list[str] = []
    for status in statuses:
        extras = ", ".join(
            f"{item.executable} ({item.version or item.version_error or 'unknown'})"
            for item in status.other_installs
            if item.version is not None and item.version != status.installed_version
        )
        env_var = llm_registry.provider_path_env_var(status.name)
        rows.append(
            f"{status.name}: {status.executable} {status.installed_version} "
            f"shadowed by {extras}; remove the stale copy, or pin {env_var}"
        )
    return tuple(rows)


def _check_llm_model_advisory() -> DiagnosticCheck:
    from sase.doctor.checks_providers_advisory import check_llm_model_advisory

    return check_llm_model_advisory()


def _check_llm_usage(context: DoctorContext) -> DiagnosticCheck:
    """Check cached subscription-usage state without provider calls."""
    settings = get_usage_metrics_settings()
    data: dict[str, Any] = {
        "critical_percent": settings.critical_percent,
        "enabled": settings.enabled,
        "provider_overrides": dict(settings.providers),
        "refresh_seconds": settings.refresh_seconds,
        "sase_home": str(context.sase_home),
        "warn_percent": settings.warn_percent,
    }
    try:
        data["state_path"] = str(provider_usage_state_path())
    except Exception as exc:  # noqa: BLE001 - stale bindings are reported below.
        data["state_path_error"] = str(exc)

    if not settings.enabled:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="SKIP",
            title="Subscription usage cache",
            summary="Subscription usage collection is disabled in llm_provider.usage_metrics.",
            next_steps=(
                "Set llm_provider.usage_metrics.enabled=true, then run "
                "`sase usage refresh`.",
            ),
            data=data,
        )

    details: list[str] = []
    try:
        data["eligible_providers"] = list(eligible_usage_providers())
    except Exception as exc:  # noqa: BLE001 - doctor should report, not crash.
        details.append(f"eligible provider scan failed: {exc}")

    try:
        read = load_provider_usage(
            cadence_seconds=settings.refresh_seconds,
            warn_percent=settings.warn_percent,
            critical_percent=settings.critical_percent,
        )
    except (ProviderUsageStateError, OSError, RuntimeError, AttributeError) as exc:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="ERROR",
            title="Subscription usage cache",
            summary="Subscription usage cache could not be read.",
            details=(*details, str(exc)),
            next_steps=(
                "Run `sase usage refresh`; if this is a stale binding, "
                f"{reinstall_remedy()}.",
            ),
            data=data,
        )

    snapshot = read.snapshot
    providers = [
        dict(item)
        for item in snapshot.get("providers", [])
        if isinstance(item, Mapping)
    ]
    data.update(
        {
            "collection_health": snapshot.get("collection_health"),
            "diagnostics": [
                {"provider": item.provider, "message": item.message}
                for item in read.diagnostics
            ],
            "provider_count": len(providers),
            "collector_health_counts": _usage_collector_health_counts(providers),
            "stale_provider_count": _usage_stale_provider_count(providers),
            "status_counts": _usage_status_counts(providers),
        }
    )
    details.extend(
        f"{item.provider or 'store'}: {item.message}" for item in read.diagnostics
    )
    clock = time.time()
    failing_collectors = _usage_collector_health_providers(
        providers, state="failing", now=clock
    )
    degraded_collectors = _usage_collector_health_providers(
        providers, state="degraded", now=clock
    )
    details.extend(degraded_collectors)
    problem_providers = _usage_problem_providers(providers)
    if not providers:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="WARN",
            title="Subscription usage cache",
            summary="No subscription usage observations are cached.",
            details=tuple(details),
            next_steps=("Run `sase usage refresh`.",),
            data=data,
        )
    if failing_collectors or problem_providers or read.diagnostics:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="WARN",
            title="Subscription usage cache",
            summary="Subscription usage cache has collection problems.",
            details=(*details, *failing_collectors, *problem_providers),
            next_steps=(
                "Run `sase usage refresh`; rerun provider login if a provider "
                "is unauthenticated.",
            ),
            data=data,
        )
    if data["stale_provider_count"]:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="WARN",
            title="Subscription usage cache",
            summary="Subscription usage observations are stale.",
            details=tuple(details),
            next_steps=("Run `sase usage refresh`.",),
            data=data,
        )
    return DiagnosticCheck(
        id="llm.usage",
        group="llm",
        status="OK",
        title="Subscription usage cache",
        summary="Subscription usage cache is readable.",
        details=tuple(details),
        data=data,
    )


def _usage_problem_providers(providers: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    problems: list[str] = []
    for provider in providers:
        status = str(provider.get("collection_status") or "")
        if status not in {"error", "unauthenticated"}:
            continue
        name = provider.get("provider") or "unknown"
        diagnostic = optional_str(provider.get("diagnostic"))
        suffix = f": {diagnostic}" if diagnostic else ""
        problems.append(f"{name}: {status}{suffix}")
    return tuple(problems)


def _usage_collector_health_providers(
    providers: Sequence[Mapping[str, Any]],
    *,
    state: str,
    now: float,
) -> tuple[str, ...]:
    details: list[str] = []
    for provider in providers:
        health = provider.get("collector_health")
        if not isinstance(health, Mapping):
            continue
        if str(health.get("state") or "") != state:
            continue
        name = provider.get("provider") or "unknown"
        failures = _failure_count(health)
        last_success = _relative_timestamp_label(health.get("last_success_at"), now)
        diagnostic = optional_str(provider.get("diagnostic"))
        suffix = f": {_bounded_diagnostic(diagnostic)}" if diagnostic else ""
        details.append(
            f"{name}: collector {state} ({failures} consecutive failures, "
            f"last success {last_success}){suffix}"
        )
    return tuple(details)


def _usage_stale_provider_count(providers: Sequence[Mapping[str, Any]]) -> int:
    count = 0
    for provider in providers:
        summary = provider.get("summary")
        if isinstance(summary, Mapping) and summary.get("freshness") == "stale":
            count += 1
            continue
        windows = provider.get("windows")
        if isinstance(windows, list) and any(
            isinstance(window, Mapping) and window.get("freshness") == "stale"
            for window in windows
        ):
            count += 1
    return count


def _usage_collector_health_counts(
    providers: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for provider in providers:
        health = provider.get("collector_health")
        state = (
            str(health.get("state") or "unknown")
            if isinstance(health, Mapping)
            else "unknown"
        )
        counts[state] = counts.get(state, 0) + 1
    return counts


def _usage_status_counts(providers: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for provider in providers:
        status = str(provider.get("collection_status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts


def _relative_timestamp_label(value: Any, now: float) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return "never"
    timestamp = float(value)
    return f"{duration_label(max(now - timestamp, 0.0))} ago"


def _failure_count(health: Mapping[str, Any]) -> int:
    value = health.get("consecutive_failures")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return max(int(value), 0)


def _bounded_diagnostic(value: str, limit: int = 160) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 3].rstrip() + "..."


def selection_context() -> dict[str, Any]:
    override = get_active_temporary_override()
    if override is not None:
        return {
            "reason": "temporary_override",
            "provider": override.provider,
            "model": override.model,
            "source": override.source,
            "expires_at": override.expires_at,
        }

    config = get_llm_provider_config()
    provider = config.get("provider") if isinstance(config, dict) else None
    if provider:
        return {"reason": "config", "provider": str(provider)}
    return {"reason": "autodetect"}


def providers_from_payload(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    providers = payload.get("providers")
    if not isinstance(providers, dict):
        return {}
    return {
        str(name): dict(metadata)
        for name, metadata in providers.items()
        if isinstance(metadata, dict)
    }


def metadata_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else []


def provider_readiness_rows(
    providers: dict[str, dict[str, Any]], env: dict[str, str]
) -> list[dict[str, Any]]:
    return [
        provider_readiness(provider_name, providers[provider_name], env)
        for provider_name in sorted(providers)
    ]


def provider_readiness(
    provider_name: str,
    metadata: dict[str, Any],
    env: dict[str, str],
) -> dict[str, Any]:
    cli_name = optional_str(metadata.get("autodetect_cli_name"))
    env_var = _provider_path_env(provider_name)
    configured_command = optional_str(env.get(env_var))
    command = configured_command or cli_name
    executable = _resolve_executable(command) if command else None
    return {
        "provider": provider_name,
        "cli_name": cli_name,
        "path_env": env_var,
        "configured_command": configured_command,
        "command": command,
        "executable": executable,
        "ready": executable is not None if command else False,
        "setup_hint": setup_hint(provider_name, metadata),
    }


def format_readiness_details(readiness: list[dict[str, Any]]) -> tuple[str, ...]:
    if not readiness:
        return ()
    return tuple(
        _format_readiness_detail(row)
        for row in readiness
        if row.get("command") is not None
    )


def _format_readiness_detail(row: dict[str, Any]) -> str:
    executable = row.get("executable") or "missing"
    return f"{row['provider']}: command {row['command']!r}, executable: {executable}"


def format_selection(selection: dict[str, Any]) -> str:
    reason = selection["reason"]
    if reason == "config":
        return f"config (`llm_provider.provider={selection['provider']}`)"
    if reason == "temporary_override":
        source = selection.get("source") or "unknown"
        model = selection.get("model") or "-"
        return f"temporary override ({selection['provider']}/{model}, source={source})"
    return "autodetect"


def setup_hint(
    provider_name: str,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, str] | None:
    """Build doctor setup guidance from provider install metadata.

    The local fallback keeps auth wording and supports older third-party
    providers that do not yet publish enriched install metadata.
    """
    fallback = _PROVIDER_SETUP_FALLBACKS.get(provider_name)
    raw_install = metadata.get("install") if metadata is not None else None
    install = raw_install if isinstance(raw_install, Mapping) else {}
    tool = optional_str(install.get("display_name"))
    manager = optional_str(install.get("manager"))
    package = optional_str(install.get("package"))
    docs_url = optional_str(install.get("docs_url"))
    if not any((tool, manager, package, docs_url)):
        return dict(fallback) if fallback is not None else None

    if manager == "npm" and package:
        install_text = f"npm install -g {package}"
    elif manager == "bundled":
        install_text = "bundled with SASE — nothing to install"
    elif manager == InstallMethod.SCRIPT:
        install_text = f"run `sase agent-cli install {provider_name}`"
    elif docs_url:
        install_text = f"install from {docs_url}"
    elif fallback is not None:
        install_text = fallback["install"]
    else:
        install_text = f"install the {provider_name} CLI"
    hint = {
        "tool": tool or (fallback or {}).get("tool", provider_name),
        "install": install_text,
        "auth": (fallback or {}).get(
            "auth", f"follow the {provider_name} authentication flow"
        ),
    }
    if docs_url:
        hint["docs_url"] = docs_url
    return hint


def setup_hints_for(providers: dict[str, dict[str, Any]]) -> dict[str, dict[str, str]]:
    return {
        name: hint
        for name in sorted(providers)
        if (hint := setup_hint(name, providers[name])) is not None
    }


def format_setup_hint(
    provider_name: str,
    metadata: Mapping[str, Any] | None = None,
) -> str:
    hint = setup_hint(provider_name, metadata)
    if hint is None:
        return f"Install and authenticate the {provider_name} CLI."
    return _format_setup_hint_dict(hint)


def first_provider_setup_step(readiness: list[dict[str, Any]]) -> str:
    for row in readiness:
        hint = row.get("setup_hint")
        if isinstance(hint, dict):
            return _format_setup_hint_dict(hint)
    return "Install and authenticate at least one SASE LLM provider CLI."


def _format_setup_hint_dict(hint: Mapping[str, str]) -> str:
    text = f"{hint['tool']} setup: {hint['install']}; {hint['auth']}."
    docs_url = hint.get("docs_url")
    return f"{text} Docs: {docs_url}" if docs_url else text


def optional_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _provider_path_env(provider_name: str) -> str:
    # Single canonical derivation lives in the registry so the doctor and the
    # metadata cache policy can never drift on the SASE_<PROVIDER>_PATH name.
    return llm_registry.provider_path_env_var(provider_name)


def _resolve_executable(command: str | None) -> str | None:
    return resolve_executable(command, which_fn=shutil.which)


_selection_context = selection_context
_providers_from_payload = providers_from_payload
_metadata_list = metadata_list
_provider_readiness_rows = provider_readiness_rows
_provider_readiness = provider_readiness
_format_readiness_details = format_readiness_details
_format_selection = format_selection
_setup_hint = setup_hint
_setup_hints_for = setup_hints_for
_format_setup_hint = format_setup_hint
_first_provider_setup_step = first_provider_setup_step
_optional_str = optional_str


__all__ = [
    "provider_check_specs",
]
