"""Shared constants for the notification modal."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from rich.cells import cell_len


# Action badge mapping
ACTION_BADGES: dict[str | None, str] = {
    "JumpToPatch": "[CS]",
    "JumpToMentorReview": "[mentor]",
    "Tmux": "[tmux]",
    "HITL": "[HITL]",
    "LaunchApproval": "[launch]",
    "TaskTriage": "[task]",
    "BeadSnooze": "[snooze]",
    "PlanApproval": "[plan]",
    "EpicApproval": "[epic]",
    "UserQuestion": "[question]",
    "CustomGate": "[custom]",
    "GateExecutionFailed": "[gate failed]",
    "ViewErrorReport": "[error]",
    "ViewReport": "[report]",
    "OpenLaunchControl": "[models]",
    "OpenToolRun": "[tool-run]",
    "ExpireWaiters": "[expire]",
}

# Gate actions intentionally have explicit defaults. A notification-provided
# icon always wins, while non-gate actions use the same table for a coherent
# inbox rather than falling back to text-only rows.
ACTION_ICONS: dict[str | None, str] = {
    None: "🔔",
    "JumpToAgent": "🤖",
    "JumpToPatch": "📋",
    "JumpToMentorReview": "👀",
    "Tmux": "🖥️",
    "HITL": "✋",
    "LaunchApproval": "🚀",
    "TaskTriage": "✦",
    "BeadSnooze": "◈",
    "PlanApproval": "📝",
    "EpicApproval": "🗺️",
    "UserQuestion": "❓",
    "CustomGate": "✨",
    "GateExecutionFailed": "!",
    "ViewErrorReport": "🚨",
    "ViewReport": "📊",
    "OpenLaunchControl": "🎛️",
    "OpenToolRun": "⚒",
    "ExpireWaiters": "⌛",
}


def notification_icon(action: str | None, icon: str | None) -> str:
    """Return a notification's authored icon or its per-action default."""
    return icon or ACTION_ICONS.get(action, ACTION_ICONS[None])


def _is_legend_epic_approval(
    action: str | None,
    action_data: Mapping[str, str],
) -> bool:
    return (
        action == "EpicApproval"
        and str(action_data.get("plan_tier") or "").strip().lower() == "legend"
    )


def notification_icon_for_action_data(
    action: str | None,
    icon: str | None,
    action_data: Mapping[str, str],
) -> str:
    """Use the prune/legend affordance when action_data identifies it."""
    if action == "ViewReport" and action_data.get("run_prune_review"):
        return "🧹"
    if _is_legend_epic_approval(action, action_data):
        return "📜"
    return notification_icon(action, icon)


def notification_action_badge(
    action: str | None,
    action_data: Mapping[str, str],
) -> str:
    """Return a context-specific row badge when action_data refines the action."""
    if action == "ViewReport" and action_data.get("run_prune_review"):
        return "[prune]"
    if _is_legend_epic_approval(action, action_data):
        return "[legend]"
    return ACTION_BADGES.get(action, "")


def notification_has_prune_review(
    action: str | None,
    action_data: Mapping[str, str],
) -> bool:
    """Return whether this report row carries the prune-review affordance."""
    return action == "ViewReport" and bool(action_data.get("run_prune_review"))


HEADER_ID_PREFIX = "hdr:"

# Positional tab shortcuts in display order: 1–9, then 0 for the tenth.
# Tabs after the tenth stay unnumbered. Bindings and the tag strip both
# consume this sequence so the rendered digits cannot drift from the keys.
NOTIFICATION_TAB_SHORTCUTS: tuple[str, ...] = (
    "1",
    "2",
    "3",
    "4",
    "5",
    "6",
    "7",
    "8",
    "9",
    "0",
)
NOTIFICATION_TAB_HINT_TEXT = "1-0/[]: tab"


def notification_tab_shortcut(index: int) -> str | None:
    """Return the positional shortcut for tab ``index``, or ``None`` past the tenth."""
    if 0 <= index < len(NOTIFICATION_TAB_SHORTCUTS):
        return NOTIFICATION_TAB_SHORTCUTS[index]
    return None


# The footer hint line is a single-row centered label, so it cannot wrap or
# reflow: anything wider than the modal's content width is clipped. Each hint
# variant is therefore modeled as an ordered list of fragments with a
# priority, and the footer renders the widest tier that fits the measured
# width. ``q: close`` and ``+: +1`` carry the highest priorities and survive
# every tier; low-frequency file-navigation entries shed first.
@dataclass(frozen=True)
class _NotificationHintFragment:
    """One ``key: label`` footer fragment with its shed priority."""

    key: str
    label: str
    priority: int

    @property
    def text(self) -> str:
        """Return the rendered ``key: label`` fragment."""
        return f"{self.key}: {self.label}"


# Priority ladder shared by every variant: file navigation sheds first,
# per-row state actions next, and navigation aids survive the longest after
# the always-kept close and +1 entries.
_HINT_PRIORITY_FILE_NAV = 10
_HINT_PRIORITY_ROW_STATE = 30
_HINT_PRIORITY_SCROLL = 50
_HINT_PRIORITY_TOP_BOT = 55
_HINT_PRIORITY_READ_TAB = 60
_HINT_PRIORITY_TAG_TABS = 65
# Dismissed-view navigation and restore share the tag-tabs rung: the 120-column
# modal has only 8 cells of headroom in its default compact tier, so a lower
# rung would hide both keys at the standard width, while the compact tier can
# no longer fit once they are added. At this rung every variant selects the
# micro tier at 120 columns (84 cells), keeping both keys visible.
_HINT_PRIORITY_DISMISSED_VIEW = 65
_HINT_PRIORITY_SECTIONS = 70
_HINT_PRIORITY_ENTER = 80
_HINT_PRIORITY_PLUS_ONE = 90
_HINT_PRIORITY_CLOSE = 100

DEFAULT_HINT_FRAGMENTS: tuple[_NotificationHintFragment, ...] = (
    _NotificationHintFragment("Enter", "select", _HINT_PRIORITY_ENTER),
    _NotificationHintFragment("d", "debug", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("m", "mark", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("x", "dismiss", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("M", "mute", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("s", "snooze", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("T", "dismissed", _HINT_PRIORITY_DISMISSED_VIEW),
    _NotificationHintFragment("u", "undismiss", _HINT_PRIORITY_DISMISSED_VIEW),
    _NotificationHintFragment("e", "edit", _HINT_PRIORITY_FILE_NAV),
    _NotificationHintFragment("V", "view", _HINT_PRIORITY_FILE_NAV),
    _NotificationHintFragment("Y", "copy path", _HINT_PRIORITY_FILE_NAV),
    _NotificationHintFragment("C-n/C-p", "next/prev file", _HINT_PRIORITY_FILE_NAV),
    _NotificationHintFragment("C-d/C-u", "scroll", _HINT_PRIORITY_SCROLL),
    _NotificationHintFragment("g/G", "top/bot", _HINT_PRIORITY_TOP_BOT),
    _NotificationHintFragment("R", "read tab", _HINT_PRIORITY_READ_TAB),
    _NotificationHintFragment("S", "sections", _HINT_PRIORITY_SECTIONS),
    _NotificationHintFragment("1-0/[]", "tab", _HINT_PRIORITY_TAG_TABS),
    _NotificationHintFragment("+", "+1", _HINT_PRIORITY_PLUS_ONE),
    _NotificationHintFragment("q", "close", _HINT_PRIORITY_CLOSE),
)
QUESTION_HINT_FRAGMENTS: tuple[_NotificationHintFragment, ...] = (
    _NotificationHintFragment("Enter", "answer", _HINT_PRIORITY_ENTER),
    _NotificationHintFragment("d", "debug", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("C-d/C-u", "scroll", _HINT_PRIORITY_SCROLL),
    _NotificationHintFragment("g/G", "top/bot", _HINT_PRIORITY_TOP_BOT),
    _NotificationHintFragment("m", "mark", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("x", "dismiss", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("M", "mute", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("s", "snooze", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("T", "dismissed", _HINT_PRIORITY_DISMISSED_VIEW),
    _NotificationHintFragment("u", "undismiss", _HINT_PRIORITY_DISMISSED_VIEW),
    _NotificationHintFragment("S", "sections", _HINT_PRIORITY_SECTIONS),
    _NotificationHintFragment("1-0/[]", "tab", _HINT_PRIORITY_TAG_TABS),
    _NotificationHintFragment("+", "+1", _HINT_PRIORITY_PLUS_ONE),
    _NotificationHintFragment("q", "close", _HINT_PRIORITY_CLOSE),
)
GATE_HINT_FRAGMENTS: tuple[_NotificationHintFragment, ...] = (
    _NotificationHintFragment("Enter", "review", _HINT_PRIORITY_ENTER),
    _NotificationHintFragment("d", "debug", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("C-n/C-p", "file", _HINT_PRIORITY_FILE_NAV),
    _NotificationHintFragment("C-d/C-u", "scroll", _HINT_PRIORITY_SCROLL),
    _NotificationHintFragment("g/G", "top/bot", _HINT_PRIORITY_TOP_BOT),
    _NotificationHintFragment("m", "mark", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("x", "dismiss", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("M", "mute", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("s", "snooze", _HINT_PRIORITY_ROW_STATE),
    _NotificationHintFragment("T", "dismissed", _HINT_PRIORITY_DISMISSED_VIEW),
    _NotificationHintFragment("u", "undismiss", _HINT_PRIORITY_DISMISSED_VIEW),
    _NotificationHintFragment("S", "sections", _HINT_PRIORITY_SECTIONS),
    _NotificationHintFragment("1-0/[]", "tab", _HINT_PRIORITY_TAG_TABS),
    _NotificationHintFragment("+", "+1", _HINT_PRIORITY_PLUS_ONE),
    _NotificationHintFragment("q", "close", _HINT_PRIORITY_CLOSE),
)
PRUNE_HINT_FRAGMENTS = tuple(
    _NotificationHintFragment("Enter", "prune", fragment.priority)
    if fragment.key == "Enter"
    else fragment
    for fragment in DEFAULT_HINT_FRAGMENTS
)
EXPIRE_HINT_FRAGMENTS = tuple(
    _NotificationHintFragment("Enter", "expire", fragment.priority)
    if fragment.key == "Enter"
    else fragment
    for fragment in DEFAULT_HINT_FRAGMENTS
)

_HINT_VARIANT_FRAGMENTS: dict[str, tuple[_NotificationHintFragment, ...]] = {
    "default": DEFAULT_HINT_FRAGMENTS,
    "question": QUESTION_HINT_FRAGMENTS,
    "gate": GATE_HINT_FRAGMENTS,
    "prune": PRUNE_HINT_FRAGMENTS,
    "expire": EXPIRE_HINT_FRAGMENTS,
}

_HINT_FRAGMENT_SEPARATOR = "  "


def _join_hint_fragments(
    fragments: tuple[_NotificationHintFragment, ...],
) -> str:
    """Return the rendered footer line for ``fragments`` in display order."""
    return _HINT_FRAGMENT_SEPARATOR.join(fragment.text for fragment in fragments)


DEFAULT_HINT_TEXT = _join_hint_fragments(DEFAULT_HINT_FRAGMENTS)
QUESTION_HINT_TEXT = _join_hint_fragments(QUESTION_HINT_FRAGMENTS)
GATE_HINT_TEXT = _join_hint_fragments(GATE_HINT_FRAGMENTS)

# Tier ladder: each tier keeps the fragments at or above a priority floor.
# Micro (84/84/84 cells) is the tier a 120-column modal renders: the
# container is 95% of 120 (114 cells) minus the thick border and padding.
NOTIFICATION_HINT_TIERS: tuple[str, ...] = ("full", "compact", "micro", "minimal")
_NOTIFICATION_HINT_TIER_FLOORS: dict[str, int] = {
    "full": _HINT_PRIORITY_FILE_NAV,
    "compact": _HINT_PRIORITY_SCROLL,
    "micro": _HINT_PRIORITY_TAG_TABS,
    "minimal": _HINT_PRIORITY_PLUS_ONE,
}

# Modal content width at 120 columns: 95%-wide container (114 cells) minus
# the thick border (2) and horizontal padding (4). Micro peaks at 84
# cells, so every variant fits here with headroom for border rounding.
NOTIFICATION_HINT_FALLBACK_WIDTH = 108


def _notification_hint_fragments(
    variant: str,
) -> tuple[_NotificationHintFragment, ...]:
    """Return the full fragment list for one hint ``variant``."""
    return _HINT_VARIANT_FRAGMENTS[variant]


def _notification_hint_tier(variant: str, width: int) -> str:
    """Return the widest tier of ``variant`` that fits ``width`` cells.

    An unknown (not yet laid out) width keeps the full render, matching the
    tag strip's pre-mount default; the footer re-renders on resize. The
    minimal tier always wins below every width so close and +1 stay visible.
    """
    fragments = _notification_hint_fragments(variant)
    if width <= 0:
        return "full"
    for tier in NOTIFICATION_HINT_TIERS:
        floor = _NOTIFICATION_HINT_TIER_FLOORS[tier]
        text = _join_hint_fragments(tuple(f for f in fragments if f.priority >= floor))
        if cell_len(text) <= width or tier == "minimal":
            return tier
    raise AssertionError("notification hint fit ladder must select a tier")


def notification_hint_text(variant: str, width: int) -> str:
    """Return the tier-selected footer line for ``variant`` at ``width``."""
    fragments = _notification_hint_fragments(variant)
    floor = _NOTIFICATION_HINT_TIER_FLOORS[_notification_hint_tier(variant, width)]
    return _join_hint_fragments(tuple(f for f in fragments if f.priority >= floor))
