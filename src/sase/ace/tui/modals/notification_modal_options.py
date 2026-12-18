"""Option rendering and jump-mode behavior for the notification modal."""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual import events
from textual.widgets import Label
from textual.widgets.option_list import Option

from sase.ace.tui.actions.navigation.jump_hints import normalize_jump_key
from sase.bead.plus_one_presentation import PLUS_ONE_RICH_STYLE, plus_one_badge
from sase.notification_gates import PRIVILEGED_GATE_ACTIONS
from sase.notification_gates.presentation import gate_chip_from_action_data
from sase.plan_tier_presentation import plan_tier_presentation
from sase.notifications import (
    Notification,
    format_relative_time,
    format_relative_until,
)
from sase.notifications.sort import activity_sort_key
from sase.project_display_names import (
    humanize_cl_names_in_text,
    humanize_vcs_refs_in_text,
)

from .notification_modal_constants import (
    HEADER_ID_PREFIX,
    NOTIFICATION_HINT_FALLBACK_WIDTH,
    notification_action_badge,
    notification_has_prune_review,
    notification_hint_text,
    notification_icon_for_action_data,
)

from .notification_section_render import (
    render_notification_section_header,
    render_notification_section_spacer,
)
from .notification_sections import group_notifications
from .notification_modal_tags import (
    notification_display_tags,
    notification_matches_tag_tab,
    shorten_notification_tag,
)
from .pane_entry_jump import KeyedPaneEntryJumpMixin

_GATE_HINT_ACTIONS = PRIVILEGED_GATE_ACTIONS - {"UserQuestion"}
_REDUNDANT_AGENT_SENDERS = frozenset({"user-agent", "user-workflow"})


class NotificationOptionMixin(KeyedPaneEntryJumpMixin[int]):
    """Build notification row options and handle row jump mode.

    Rows are keyed by their index into the modal's unsorted notification list,
    which is what every other selection path here speaks, so the shared jump
    machinery sees those indexes through the keyed adapter.
    """

    @staticmethod
    def _show_sender_label(notification: Notification) -> bool:
        """Return whether the sender prefix adds useful row context."""
        return not (
            notification.action == "JumpToAgent"
            and notification.sender in _REDUNDANT_AGENT_SENDERS
        )

    def _create_styled_label(
        self: Any,
        notification: Notification,
        *,
        hint_char: str | None = None,
        is_marked: bool = False,
    ) -> Text:
        """Create styled text for a notification option."""
        text = Text()

        if is_marked:
            text.append("▶ ", style="bold #FFFF00")

        if hint_char is not None:
            text.append("[", style="dim")
            text.append(hint_char, style="bold #FFFF00")
            text.append("] ", style="dim")

        if notification.muted:
            text.append("~ ", style="dim")
        elif not notification.read:
            text.append("* ", style="bold #FFD700")
        else:
            text.append("  ", style="")

        text.append(
            f"{notification_icon_for_action_data(notification.action, notification.icon, notification.action_data)} "
        )

        chip = gate_chip_from_action_data(notification.action_data)
        if chip is not None:
            chip_style = f"bold {chip.color}" if chip.color is not None else "bold"
            text.append(f"{chip.glyph} ", style=chip_style)

        body_style = "dim" if notification.muted else ""
        bold_style = "dim" if notification.muted else "bold"

        if self._show_sender_label(notification):
            text.append(f"[{notification.sender}]", style=bold_style)
            text.append(" ", style="")

        if notification.notes:
            note = _humanize_notification_text(notification.notes[0])
            if len(note) > 50:
                note = note[:47] + "..."
            suffix = _plan_decisions_inbox_suffix(notification.notes)
            if suffix:
                note = f"{note}{suffix}"
            if notification.muted:
                text.append(note, style=body_style)
            else:
                try:
                    from sase.project_tag_style import append_tagified_text

                    append_tagified_text(text, note, body_style)
                except Exception:
                    text.append(note, style=body_style)
        else:
            text.append("(no message)", style="dim italic")

        if badge := plus_one_badge(notification.plus_one_count):
            text.append(f"  [{badge}]", style=PLUS_ONE_RICH_STYLE)

        text.append(f"  {format_relative_time(notification.timestamp)}", style="dim")

        badge = notification_action_badge(
            notification.action,
            notification.action_data,
        )
        if badge:
            if notification.muted:
                badge_style = "dim"
            elif badge == "[legend]":
                badge_style = plan_tier_presentation("legend").rich_style
            else:
                badge_style = "bold #00D7FF"
            text.append(f"  {badge}", style=badge_style)

        if notification.files:
            count = len(notification.files)
            text.append(
                f"  {count} file{'s' if count != 1 else ''}",
                style="dim",
            )

        if notification.snooze_until:
            text.append(
                f"  ⏰ {format_relative_until(notification.snooze_until)}",
                style="dim",
            )

        tags = notification_display_tags(notification)
        if tags:
            visible_tags = tags[:3]
            for tag in visible_tags:
                text.append(
                    f"  #{shorten_notification_tag(tag, max_width=14)}",
                    style="dim #87D7FF",
                )
            remaining = len(tags) - len(visible_tags)
            if remaining > 0:
                text.append(f"  +{remaining}", style="dim #87D7FF")

        return text

    def _create_notification_options(
        self: Any, *, jump_hints: dict[int, str] | None = None
    ) -> list[Option]:
        """Create an option list for the active tab.

        Rows are ordered by ``resurfaced_at ?? timestamp`` so a resurfaced
        snooze is recent activity rather than staying buried at its original
        creation time.
        """
        rows = self._active_tab_rows()
        strategy = self._active_section_strategy()
        if strategy is None:
            return self._create_flat_notification_options(
                rows,
                jump_hints=jump_hints,
            )

        options: list[Option] = []
        config_key = self._active_tab_config_key()
        for group_index, (section, section_rows) in enumerate(
            group_notifications(rows, strategy)
        ):
            if group_index > 0:
                options.append(
                    Option(
                        render_notification_section_spacer(),
                        id=f"{HEADER_ID_PREFIX}gap:{config_key}:{section.key}",
                        disabled=True,
                    )
                )
            options.append(
                Option(
                    render_notification_section_header(section, len(section_rows)),
                    id=f"{HEADER_ID_PREFIX}sec:{config_key}:{section.key}",
                    disabled=True,
                )
            )
            options.extend(
                self._create_flat_notification_options(
                    section_rows,
                    jump_hints=jump_hints,
                )
            )
        return options

    def _active_tab_rows(self: Any) -> list[tuple[int, Notification]]:
        """Return activity-sorted notification rows for the active tab."""
        active_tag: str | None = getattr(self, "_active_notification_tag", None)
        tab_keys: dict[str, str | None] = getattr(self, "_notification_tab_keys", {})
        rows: list[tuple[int, Notification]] = []
        for i, n in enumerate(self._notifications):
            if n.id in tab_keys:
                if tab_keys[n.id] != active_tag:
                    continue
            elif not notification_matches_tag_tab(n, active_tag):
                continue
            rows.append((i, n))
        rows.sort(key=lambda pair: activity_sort_key(pair[1]), reverse=True)
        return rows

    def _create_flat_notification_options(
        self: Any,
        rows: list[tuple[int, Notification]],
        *,
        jump_hints: dict[int, str] | None = None,
    ) -> list[Option]:
        """Create selectable notification row options from pre-sorted rows."""
        options: list[Option] = []
        marked_ids: set[str] = getattr(self, "_marked_notification_ids", set())
        for idx, n in rows:
            options.append(
                Option(
                    self._create_styled_label(
                        n,
                        hint_char=None if jump_hints is None else jump_hints.get(idx),
                        is_marked=n.id in marked_ids,
                    ),
                    id=str(idx),
                )
            )
        return options

    def _create_sectioned_options(
        self: Any, *, jump_hints: dict[int, str] | None = None
    ) -> list[Option]:
        """Compatibility wrapper for the former sectioned option builder."""
        return self._create_notification_options(jump_hints=jump_hints)

    def _visual_notification_index_order(self: Any) -> list[int]:
        """Return notification indexes in the order displayed to the user."""
        indexes: list[int] = []
        for option in self._create_notification_options():
            option_id = option.id
            if option.disabled or option_id is None:
                continue
            indexes.append(int(option_id))
        return indexes

    # -- jump host hooks ----------------------------------------------------

    def _jump_target_keys(self: Any) -> list[int]:
        """Return selectable notification indexes in visual order."""
        return self._visual_notification_index_order()

    def _jump_current_key(self: Any) -> int | None:
        return self._get_selected_index()

    def _jump_select_key(self: Any, key: int) -> None:
        # ``_rebuild_list`` without ``show_jump_hints`` drops the hint markers
        # and refreshes the footer on its way to moving the highlight.
        self._rebuild_list(highlight_index=key)

    def _jump_repaint(self: Any) -> None:
        highlight_index = self._get_selected_index()
        self._update_hint_footer()
        self._rebuild_list(
            highlight_index=highlight_index,
            show_jump_hints=self.jump_mode_active,
        )

    def _update_hint_footer(self: Any) -> None:
        """Update the modal help line for normal or jump mode."""
        try:
            footer = self.query_one("#notification-hints", Label)
        except Exception:
            return

        if self.jump_mode_active:
            action = "back" if self.jump_back_stack else "first"
            show_transient = getattr(footer, "show_transient", None)
            if callable(show_transient):
                show_transient(f"JUMP ' {action}  <esc> cancel")
            else:
                footer.update(f"JUMP ' {action}  <esc> cancel")
            return

        notification = self._get_highlighted_notification()
        if notification is not None and notification_has_prune_review(
            notification.action,
            notification.action_data,
        ):
            variant = "prune"
        elif notification is not None and notification.action == "ExpireWaiters":
            variant = "expire"
        elif notification is not None and notification.action == "UserQuestion":
            variant = "question"
        elif notification is not None and notification.action in _GATE_HINT_ACTIONS:
            variant = "gate"
        else:
            variant = "default"
        set_variant = getattr(footer, "set_variant", None)
        if callable(set_variant):
            set_variant(variant)
        else:
            footer.update(
                notification_hint_text(variant, NOTIFICATION_HINT_FALLBACK_WIDTH)
            )

    def on_key(self: Any, event: events.Key) -> None:
        """Intercept case-sensitive keys before modal bindings run."""
        if self.jump_mode_active:
            key = normalize_jump_key(event.key, event.character)
            if self.handle_jump_key(key):
                event.prevent_default()
                event.stop()
            return

        if event.key in {"plus"} or event.character == "+":
            self.action_cycle_plus_ones()
            event.prevent_default()
            event.stop()
            return

        if event.key in {"G", "shift+g"} or event.character == "G":
            self.action_scroll_file_bottom()
            event.prevent_default()
            event.stop()


def _humanize_notification_text(text: str) -> str:
    return humanize_cl_names_in_text(humanize_vcs_refs_in_text(text))


def _plan_decisions_inbox_suffix(notes: list[str]) -> str:
    """Return the `` · ◉N[ 🧠]`` suffix for a plan gate second note."""
    import re

    if len(notes) < 2:
        return ""
    second = str(notes[1])
    match = re.search(r"(\d+)\s+decisions?", second)
    if not match:
        return ""
    try:
        total = int(match.group(1))
    except ValueError:
        return ""
    if total <= 0:
        return ""
    mem_match = re.search(r"🧠\s*(\d+)", second)
    memos = 0
    if mem_match:
        try:
            memos = int(mem_match.group(1))
        except ValueError:
            memos = 0
    suffix = f" · ◉{total}"
    if memos > 0:
        suffix += " 🧠"
    return suffix
