"""Weekly reserve notifications for completed usage refresh batches."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sase.core.time import get_timezone
from sase.llm_provider.usage.config import get_usage_pacing_settings
from sase.llm_provider.usage.pacing import UsagePacingInspection, inspect_usage_pacing
from sase.llm_provider.usage.store import load_provider_usage
from sase.notifications.models import Notification, normalize_notification_tags
from sase.notifications.store import append_notification, notifications_file_path

log = logging.getLogger(__name__)


def notify_pacing_reserves(recorded: Sequence[Mapping[str, Any]]) -> None:
    """Only readings accepted in this batch can trigger a reserve notice."""
    from sase.llm_provider.registry import registered_provider_names

    known = registered_provider_names()
    settings = get_usage_pacing_settings(known)
    if not settings.enabled:
        return

    inspection = inspect_usage_pacing(
        load_provider_usage().snapshot, known_providers=known, settings=settings
    )
    pools = inspection.size_providers
    top = pools["large"] | pools["xlarge"]
    # A partial probe can leave an older weekly window in the merged snapshot.
    # Compare reset instants at second precision: serializing the store can
    # change a fractional epoch by a fraction of a microsecond.
    updated = {
        (item["provider"], window["key"], round(window["resets_at"]))
        for item in recorded
        for window in item["windows"]
        if window.get("resets_at") is not None
    }
    for row in inspection.preview["providers"]:
        provider = row["provider"]
        reading = row["reading"]
        reset = reading["resets_at"]
        left = reading["left_percent"]
        # The core's weekly reading remains available even when a low session
        # or outright exhaustion takes precedence in its display state.
        if (
            provider not in top
            or reset is None
            or (provider, reading["window_key"], round(reset)) not in updated
            or left is None
            or left > settings.reserve_percent
        ):
            continue
        try:
            _notify_once(inspection, provider, round(reset), settings.reserve_percent)
        except Exception:
            log.warning(
                "could not send %s usage reserve notice", provider, exc_info=True
            )


def _large_destination(inspection: UsagePacingInspection) -> str:
    decision = inspection.preview["sizes"]["large"]
    if decision["controls"]:
        # The preview deliberately ignores personal choices. Honor them here,
        # without consuming a rotation slot or pruning temporary overrides.
        from sase.llm_provider.model_alias_resolution import (
            resolve_model_alias_with_effort,
        )

        resolved = resolve_model_alias_with_effort(
            "@large",
            inspection.launch,
            routing_context=inspection.context,
            temporary_overrides=inspection.temporary,
        )
        if resolved.valid:
            return f"@large currently routes to {resolved.target}."
    elif pick := decision["pick"]:
        entry = pick["entry"]
        return f"@large now routes to {entry['provider']}/{entry['model']}."
    return "No paced pick is available for @large. Normal routing applies."


def _notify_once(
    inspection: UsagePacingInspection, provider: str, reset: int, reserve: float
) -> None:
    # Dismissed rows can be archived before a weekly reset. Claim the window
    # atomically across refresh processes and retain the claim until reset.
    directory = notifications_file_path().parent / "usage_pacing"
    directory.mkdir(parents=True, exist_ok=True)
    key = f"usage-pacing:{provider}:{reset}"
    notification_id = str(uuid5(NAMESPACE_URL, key))
    marker = directory / f"{reset}_{notification_id}.sent"
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        return
    try:
        tz = get_timezone()
        until = datetime.fromtimestamp(reset, tz).strftime("%a %b %d at %H:%M %Z")
        append_notification(
            Notification(
                id=notification_id,
                timestamp=datetime.now(tz).isoformat(),
                sender="llm.pacing",
                notes=[
                    f"{provider} reached its {reserve:g}% weekly reserve. It resets {until}.",
                    _large_destination(inspection),
                ],
                action="OpenLaunchControl",
                action_data={"provider": provider},
                tags=normalize_notification_tags(["llm", "usage-pacing", provider]),
                dedup_key=key,
            )
        )
    except Exception:
        marker.unlink(missing_ok=True)
        raise

    now = inspection.preview["generated_at"]
    for previous in directory.glob("*_*.sent"):
        with suppress(ValueError, OSError):
            if int(previous.name.partition("_")[0]) + 1 < now:
                previous.unlink(missing_ok=True)
