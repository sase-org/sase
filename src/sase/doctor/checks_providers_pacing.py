"""Read-only diagnostics for weekly usage pacing."""

from __future__ import annotations

from sase.diagnostics import DiagnosticCheck
from sase.llm_provider.model_launch_settings import launch_model_setting_override_keys
from sase.llm_provider.usage.config import (
    get_usage_metrics_settings,
    get_usage_pacing_settings,
)
from sase.llm_provider.usage.pacing import UsagePacingInspection, inspect_usage_pacing
from sase.llm_provider.usage.store import load_provider_usage

_TITLE = "Weekly usage pacing"


def check_llm_pacing() -> DiagnosticCheck:
    """Validate settings even when disabled, then inspect the cached readings."""
    from sase.llm_provider.registry import registered_provider_names

    known = registered_provider_names()
    try:
        settings = get_usage_pacing_settings(known)
    except ValueError as exc:
        return DiagnosticCheck(
            id="llm.pacing",
            group="llm",
            title=_TITLE,
            status="ERROR",
            summary=f"Invalid pacing settings. {exc}",
            next_steps=("Correct llm_provider.pacing and rerun `sase usage pace`.",),
        )
    if not settings.enabled:
        return DiagnosticCheck(
            id="llm.pacing",
            group="llm",
            title=_TITLE,
            status="SKIP",
            summary="Weekly usage pacing is disabled.",
            data={"enabled": False},
        )

    metrics = get_usage_metrics_settings()
    try:
        inspection = inspect_usage_pacing(
            load_provider_usage().snapshot, known_providers=known, settings=settings
        )
    except Exception as exc:
        return DiagnosticCheck(
            id="llm.pacing",
            group="llm",
            title=_TITLE,
            status="ERROR",
            summary="Could not inspect weekly usage pacing.",
            details=(str(exc),),
            next_steps=("Check `sase doctor -C llm.usage -v` and `sase usage pace`.",),
        )

    preview = inspection.preview
    preferred = {
        name for group in settings.prefer for name in group
    } or inspection.size_providers["xlarge"]
    missing = [
        row["provider"]
        for row in preview["providers"]
        if row["provider"] in preferred and row["reading"]["room"] is None
    ]
    disabled = sorted(name for name in preferred if not metrics.provider_enabled(name))
    blocked = _blocked_routes(inspection)
    priority = preview["provider_priority"]

    problems: list[str] = []
    details: list[str] = []
    steps: list[str] = []
    if priority:
        problems.append(
            f"Provider priority for {priority} blocks pacing for every size."
        )
    if blocked:
        problems.append(f"Overrides or pins block pacing for {', '.join(blocked)}.")
    for name, controls in blocked.items():
        labels = ", ".join(control.replace("_", " ") for control in controls)
        details.append(f"{name} ({labels})")
    if priority or blocked:
        steps.append("Review provider priority, overrides and pins in Launch Control.")
    if not metrics.enabled:
        problems.append("Usage collection is off in llm_provider.usage_metrics.")
        steps.append("Set llm_provider.usage_metrics.enabled to true.")
    elif disabled:
        problems.append(f"Usage collection is off for {', '.join(disabled)}.")
        steps.append(
            "Check llm_provider.usage_metrics.providers for disabled providers."
        )
    if missing:
        problems.append(f"No usable weekly reading for {', '.join(missing)}.")
    if disabled or missing or not metrics.enabled:
        steps.append("Run `sase usage refresh`, then check `sase usage pace`.")

    return DiagnosticCheck(
        id="llm.pacing",
        group="llm",
        title=_TITLE,
        status="WARN" if problems else "OK",
        summary=" ".join(problems) if problems else "Weekly usage pacing is ready.",
        details=tuple(details),
        next_steps=tuple(steps),
        data={
            "enabled": True,
            "provider_priority": priority,
            "blocked_routes": blocked,
            "collection_enabled": metrics.enabled,
            "disabled_providers": disabled,
            "preferred_providers": sorted(preferred),
            "missing_readings": missing,
        },
    )


def _blocked_routes(inspection: UsagePacingInspection) -> dict[str, list[str]]:
    """List affected sizes and launch settings, excluding unrelated custom aliases."""
    blocked = {}
    for size, decision in inspection.preview["sizes"].items():
        controls = [c for c in decision["controls"] if c != "provider_priority"]
        if controls:
            blocked[f"@{size}"] = controls
    for key in sorted(launch_model_setting_override_keys()):
        controls = []
        if key in inspection.launch:
            controls.append("launch_override")
        if key in inspection.temporary:
            controls.append("temporary_override")
        if controls:
            blocked[key.removeprefix("setting:")] = controls
    return blocked
