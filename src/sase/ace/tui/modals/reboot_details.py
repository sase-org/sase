"""Live, turn-addressed details for the most recent local restart."""

from __future__ import annotations

from itertools import groupby
from typing import Any

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from sase.core.time import format_local
from sase.reboot.status import AgentStatus
from sase.reboot.summary import RestartSummary, group_of

from .._app_watchers_footprint import note_picker_command
from ..keymaps.display import footer_key_display
from ..keymaps.key_validation import is_unbound_key
from ..widgets.reboot_line import restart_headline
from .base import OptionListNavigationMixin

_GROUP_LABELS = {
    "needs_you": "Needs you",
    "paused": "Paused",
    "starting": "Starting",
    "back": "Back",
    "stopped": "Stays stopped",
    "unchanged": "Unchanged",
}


def _entry(agent: AgentStatus, restart_id: str | None, bulk_key: str) -> Text:
    entry = Text.assemble((agent.name, "bold"), "  ", agent.text)
    if agent.restart_id != restart_id:
        entry.append(f"\n  Carried from {agent.restart_id}.", style="dim")
    if agent.note:
        entry.append(f"\n  {agent.note}")
    for warning in agent.warnings:
        entry.append(f"\n  {warning}", style="yellow")
    if agent.action == "resume" and not agent.continues_in_bulk:
        entry.append(f"\n  {bulk_key} leaves this one to you.", style="yellow")
    if agent.expires_at is not None:
        deadline = format_local(agent.expires_at, "%Y-%m-%d %H:%M:%S %Z")
        entry.append(f"\n  Workspace hold expires {deadline}.")
    if agent.warning_error:
        entry.append(
            f"\n  Expiry warning failed — {agent.warning_error}", style="yellow"
        )
    if agent.command:
        entry.append(f"\n  {agent.command}", style="bold")
    return entry


class RebootDetailsModal(
    OptionListNavigationMixin, ModalScreen[tuple[str, AgentStatus] | None]
):
    _option_list_id = "reboot-rows"
    BINDINGS = [*OptionListNavigationMixin.NAVIGATION_BINDINGS]
    DEFAULT_CSS = """
    RebootDetailsModal { align: center middle; }
    RebootDetailsModal > Vertical {
        width: 94%;
        max-width: 106;
        height: 85%;
        max-height: 38;
        border: double $primary;
        background: $surface;
        padding: 0 1;
    }
    RebootDetailsModal #reboot-headline {
        height: auto;
        max-height: 5;
        padding: 0 1;
        color: $text;
    }
    RebootDetailsModal #reboot-rows {
        height: 1fr;
        margin: 1 0;
        border: none;
        background: $surface;
        scrollbar-gutter: stable;
    }
    RebootDetailsModal #reboot-rows > .option-list--option-disabled {
        color: $accent;
        text-style: bold;
    }
    RebootDetailsModal #reboot-help {
        height: 1;
        color: $text-muted;
        text-align: center;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Loading restart details…", id="reboot-headline")
            yield OptionList(id=self._option_list_id)
            yield Static(id="reboot-help")

    def on_mount(self) -> None:
        self.query_one(Vertical).border_title = "⏻ Reboot details"
        self.query_one(OptionList).focus()
        app: Any = self.app
        self._show_help(0)
        if app._reboot_summary is not None:
            self.show_summary(app._reboot_summary)
        app._schedule_reboot_refresh()

    def _bulk_key(self) -> str:
        app: Any = self.app
        return str(app._keymap_registry.app.continue_paused_agents)

    def _show_help(self, continuable: int) -> None:
        keys = ["j/k Move", "Enter Go to agent", "Esc Close"]
        if continuable and not is_unbound_key(self._bulk_key()):
            keys.insert(
                2, f"{footer_key_display(self._bulk_key())} Bring back {continuable}"
            )
        self.query_one("#reboot-help", Static).update(Text("     ".join(keys)))

    def on_key(self, event: events.Key) -> None:
        """The same configured key as on the Agents tab, which is below."""
        if event.key in self._bulk_key().split(","):
            event.stop()
            app: Any = self.app
            note_picker_command(app, "app.continue_paused_agents")
            app.action_continue_paused_agents()

    def show_summary(self, summary: RestartSummary) -> None:
        self._show_help(summary.continuable)
        bulk_key = "Bring back"
        if not is_unbound_key(self._bulk_key()):
            bulk_key = footer_key_display(self._bulk_key())
        headline = Text(restart_headline(summary), style="bold")
        if summary.note:
            headline.append(f"\n{summary.note}", style="not bold")
        if summary.looking:
            headline.append(" · still looking")
        elif summary.restart_id and not summary.rows:
            headline.append(" · No affected agents.")
        self.query_one("#reboot-headline", Static).update(headline)
        options = self.query_one(OptionList)
        selected = options.highlighted_option
        turn = selected.id if selected is not None else None
        entries: list[Option] = []
        self._agents = dict(summary.rows)
        for group, rows in groupby(summary.rows, key=lambda row: group_of(row[1])):
            entries.append(Option(Text(_GROUP_LABELS[group]), disabled=True))
            entries.extend(
                Option(_entry(agent, summary.restart_id, bulk_key), id=key)
                for key, agent in rows
            )
        with options.prevent(OptionList.OptionHighlighted):
            options.clear_options().add_options(entries)
            if turn is not None and turn in self._agents:
                options.highlighted = options.get_option_index(turn)
            else:
                options.action_first()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        key = event.option.id
        if key is not None and key in self._agents:
            self.dismiss((key, self._agents[key]))
