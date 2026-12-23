"""Which allowance windows a Usage report lists, and which one it opens.

The Overview, the Drilldown, the Markdown report, and the Admin Center all ask
here, so the same query always shows the same windows.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from sase.stats.registry import UsageGroupBy
from sase.stats.render.usage_charts import usage_left_text

# Below this much left, a window is named even when the grouping leaves it out.
_LOW_LEFT = 20.0


def usage_provider_windows(provider: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return every window of one provider, in the core's order."""
    windows = provider.get("windows") or ()
    return [window for window in windows if isinstance(window, Mapping)]


def usage_group_windows(
    provider: Mapping[str, Any], group: UsageGroupBy
) -> list[Mapping[str, Any]]:
    """Return the windows that *group* lists for one provider.

    Sessions are all listed. Weekly lists one allowance per provider, and
    ``usage_low_window_notes`` names the others that run low. A provider without
    a window in the group is listed by its headline window, never left out.
    """
    windows = usage_provider_windows(provider)
    if group == "all":
        return windows
    matches = [window for window in windows if _window_group(window) == group]
    if matches:
        return matches if group == "session" else matches[:1]
    headline = _headline_window(provider, windows)
    return windows[:1] if headline is None else [headline]


def usage_low_window_notes(
    provider: Mapping[str, Any],
    listed: Mapping[str, Any],
    group: UsageGroupBy,
    *,
    unicode: bool = True,
) -> tuple[str, ...]:
    """Name each low window that the weekly grouping would otherwise hide."""
    if group != "weekly":
        return ()
    notes: list[str] = []
    for window in usage_provider_windows(provider):
        if window is listed:
            continue
        low = _low_left(window)
        left = _number(_mapping(window.get("current")).get("remaining_percent"))
        was_low = low is not None and low < _LOW_LEFT
        is_low = left is not None and left < _LOW_LEFT
        if not was_low and not is_low:
            continue
        unknown = "—" if unicode else "-"
        note = f"{window.get('label') or window.get('key') or unknown}: "
        note += unknown if left is None else usage_left_text(100.0 - left)
        # A window that has recovered since is listed only for its past low.
        if low is not None and was_low and not is_low:
            note += f" (low {usage_left_text(100.0 - low)})"
        notes.append(note)
    return tuple(notes)


def usage_focused_window(
    provider: Mapping[str, Any],
    *,
    selected: str | None = None,
    requested: Sequence[str] = (),
) -> Mapping[str, Any] | None:
    """Return the window a Drilldown opens on.

    An explicit choice wins: *selected* in the app, then *requested* by the
    query. Otherwise it is the window with the lowest reading in range, and on
    a tie, or without any reading, the headline window.
    """
    windows = usage_provider_windows(provider)
    for keys in ((selected,) if selected else (), requested):
        for window in windows:
            if window.get("key") in keys:
                return window
    headline = _headline_window(provider, windows)

    def rank(window: Mapping[str, Any]) -> tuple[bool, float, bool]:
        low = _low_left(window)
        return low is None, low or 0.0, window is not headline

    return min(windows, key=rank, default=None)


def _headline_window(
    provider: Mapping[str, Any], windows: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    key = provider.get("headline_window_key")
    if not key:
        return None
    return next((window for window in windows if window.get("key") == key), None)


def _window_group(window: Mapping[str, Any]) -> UsageGroupBy:
    key = str(window.get("key", "")).lower()
    label = str(window.get("label", "")).lower()
    period = str(window.get("period_kind", "")).lower()
    if (
        window.get("weekly_all")
        or period == "weekly"
        or "week" in key
        or "week" in label
    ):
        return "weekly"
    if period in {"session", "five_hour", "5h"} or "5h" in key or "session" in key:
        return "session"
    return "all"


def _low_left(window: Mapping[str, Any]) -> float | None:
    """Return the least that was left at any reading in range."""
    return _number(_mapping(window.get("range_stats")).get("low_remaining_percent"))


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


__all__ = [
    "usage_focused_window",
    "usage_group_windows",
    "usage_low_window_notes",
    "usage_provider_windows",
]
